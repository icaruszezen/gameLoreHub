"""Image validation, SHA-256 hashing, EXIF normalization, and WebP thumbnail generation."""

from __future__ import annotations

import base64
import hashlib
import io
import logging
import math
import os
import uuid
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps, ImageStat, UnidentifiedImageError

from app.errors import BadRequestError

logger = logging.getLogger("gamelorehub.image_processing")

# Guard against decompression bombs while comfortably allowing high-res 8K+ game artwork.
MAX_IMAGE_PIXELS = 120_000_000
DEFAULT_VLM_MAX_EDGE = 1024
DEFAULT_VLM_JPEG_QUALITY = 88
# Multimodal Embedding/Rerank preprocessing: <=1024px edge AND <=1,000,000 total pixels
# (strictly under Qwen3-VL-Reranker-8B's 1,003,520 px hard limit even for 1:1 square artwork).
DEFAULT_MULTIMODAL_MAX_EDGE = 1024
DEFAULT_MULTIMODAL_MAX_PIXELS = 1_000_000
DEFAULT_MULTIMODAL_JPEG_QUALITY = 85
# Mid-gray matte preserves contrast for both bright (e.g. white-haired) and dark silhouettes.
_VLM_ALPHA_MATTE_RGBA = (128, 128, 128, 255)

SUPPORTED_FORMATS: dict[str, tuple[str, str]] = {
    "PNG": ("png", "image/png"),
    "JPEG": ("jpg", "image/jpeg"),
    "WEBP": ("webp", "image/webp"),
    "GIF": ("gif", "image/gif"),
    "BMP": ("bmp", "image/bmp"),
    "TIFF": ("tiff", "image/tiff"),
}

SUPPORTED_FORMAT_NAMES = ", ".join(SUPPORTED_FORMATS.keys())


@dataclass(frozen=True, slots=True)
class ProcessedImage:
    """Validated image metadata, lossless raw bytes hash, and encoded WebP thumbnail."""

    sha256: str
    file_size: int
    ext: str
    mime_type: str
    width: int
    height: int
    thumb_bytes: bytes


def _select_best_animated_frame(decoded: Image.Image) -> None:
    """Seek an animated image (e.g. cutscene GIF) to its most informative keyframe.

    Avoids blank white/black fade-in frames at index 0 by sampling up to 5 evenly-spaced
    frames and picking the frame with highest grayscale luminance standard deviation.
    Frame 0 is kept when it already has >= 90% of the peak contrast score.
    """
    if not getattr(decoded, "is_animated", False):
        return
    n_frames = int(getattr(decoded, "n_frames", 1) or 1)
    if n_frames <= 1:
        decoded.seek(0)
        return

    raw_indices = [
        0,
        n_frames // 4,
        n_frames // 2,
        (3 * n_frames) // 4,
        n_frames - 1,
    ]
    sample_indices = list(dict.fromkeys(max(0, min(n_frames - 1, idx)) for idx in raw_indices))

    scores: list[tuple[int, float]] = []
    for idx in sample_indices:
        try:
            decoded.seek(idx)
            preview = decoded.convert("L")
            if max(preview.size) > 256:
                preview.thumbnail((256, 256), Image.Resampling.BILINEAR)
            stddev = float(ImageStat.Stat(preview).stddev[0])
            scores.append((idx, stddev))
        except Exception:
            continue

    if not scores:
        decoded.seek(0)
        return

    best_idx, best_std = max(scores, key=lambda pair: pair[1])
    frame0_std = next((std for idx, std in scores if idx == 0), 0.0)
    chosen_idx = 0 if (best_std <= 0.0 or frame0_std >= best_std * 0.90) else best_idx
    decoded.seek(chosen_idx)


def multimodal_cache_filename(asset_id: str) -> str:
    """Return the per-game mmCache/ filename storing a preprocessed multimodal JPEG."""
    return f"{asset_id}.jpg"
def _has_alpha_channel(image: Image.Image) -> bool:
    if image.mode in ("RGBA", "LA", "PA", "RGBa"):
        return True
    if image.mode == "P" and "transparency" in image.info:
        return True
    return False


def _prepare_for_webp(image: Image.Image) -> Image.Image:
    """Convert any Pillow image mode (including 16-bit, CMYK, palette) cleanly to RGB or RGBA."""
    if _has_alpha_channel(image):
        return image.convert("RGBA")

    if image.mode in ("I;16", "I;16B", "I;16L", "I;16N"):
        # Downscale 16-bit grayscale to 8-bit before converting to RGB so values don't clip.
        scaled = image.point(lambda px: px >> 8).convert("L")
        return scaled.convert("RGB")

    if image.mode == "F":
        return image.convert("L").convert("RGB")

    if image.mode == "RGB":
        return image.copy()

    return image.convert("RGB")


def process_image_bytes(raw_bytes: bytes, *, thumb_max_edge: int = 400) -> ProcessedImage:
    """Validate raw image bytes via Pillow header inspection and build an adaptive WebP thumb."""
    if not raw_bytes:
        raise BadRequestError("上传的图片文件为空", code="EMPTY_FILE")

    sha256 = hashlib.sha256(raw_bytes).hexdigest()
    previous_max = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    try:
        # First pass: inspect format & verify file integrity.
        try:
            with Image.open(io.BytesIO(raw_bytes)) as probe:
                detected_format = (probe.format or "").upper()
                if detected_format not in SUPPORTED_FORMATS:
                    fmt_label = detected_format or "未知"
                    raise BadRequestError(
                        f"不支持的图片格式（{fmt_label}），仅支持 {SUPPORTED_FORMAT_NAMES}",
                        code="UNSUPPORTED_IMAGE_FORMAT",
                        details={"detectedFormat": detected_format or None},
                    )
                probe.verify()
        except BadRequestError:
            raise
        except Image.DecompressionBombError as exc:
            raise BadRequestError(
                "图片像素尺寸过大，超出安全解析上限",
                code="IMAGE_TOO_LARGE",
            ) from exc
        except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
            raise BadRequestError(
                "无法解析图片文件，文件可能已损坏或并非有效图片",
                code="INVALID_IMAGE",
            ) from exc

        ext, mime_type = SUPPORTED_FORMATS[detected_format]

        # Second pass: decode pixels, apply EXIF orientation, and generate WebP thumbnail.
        try:
            with Image.open(io.BytesIO(raw_bytes)) as decoded:
                _select_best_animated_frame(decoded)
                decoded.load()
                oriented = ImageOps.exif_transpose(decoded)
                width, height = oriented.size
                if width <= 0 or height <= 0:
                    raise BadRequestError("图片尺寸无效", code="INVALID_IMAGE")

                thumb = _prepare_for_webp(oriented)
                thumb.thumbnail((thumb_max_edge, thumb_max_edge), Image.Resampling.LANCZOS)

                out = io.BytesIO()
                thumb.save(out, format="WEBP", quality=82, method=4)
                thumb_bytes = out.getvalue()
        except BadRequestError:
            raise
        except Image.DecompressionBombError as exc:
            raise BadRequestError(
                "图片像素尺寸过大，超出安全解析上限",
                code="IMAGE_TOO_LARGE",
            ) from exc
        except (OSError, ValueError) as exc:
            raise BadRequestError(
                f"图片解码或缩略图生成失败：{exc}",
                code="INVALID_IMAGE",
            ) from exc
    finally:
        Image.MAX_IMAGE_PIXELS = previous_max

    return ProcessedImage(
        sha256=sha256,
        file_size=len(raw_bytes),
        ext=ext,
        mime_type=mime_type,
        width=width,
        height=height,
        thumb_bytes=thumb_bytes,
    )


def _prepare_for_vlm_rgb(image: Image.Image) -> Image.Image:
    """Flatten alpha onto a neutral mid-gray background and convert any mode safely to RGB."""
    if _has_alpha_channel(image):
        rgba = image.convert("RGBA")
        background = Image.new("RGBA", rgba.size, _VLM_ALPHA_MATTE_RGBA)
        composited = Image.alpha_composite(background, rgba)
        return composited.convert("RGB")

    if image.mode in ("I;16", "I;16B", "I;16L", "I;16N"):
        scaled = image.point(lambda px: px >> 8).convert("L")
        return scaled.convert("RGB")

    if image.mode == "F":
        return image.convert("L").convert("RGB")

    if image.mode == "RGB":
        return image.copy()

    return image.convert("RGB")


def prepare_image_for_vlm(
    image_path: Path,
    *,
    max_edge: int = DEFAULT_VLM_MAX_EDGE,
    jpeg_quality: int = DEFAULT_VLM_JPEG_QUALITY,
) -> bytes:
    """Read an on-disk asset and encode an in-memory <=1024px RGB JPEG suitable for VLM APIs."""
    if not image_path.is_file():
        raise BadRequestError(
            "原始图片文件不存在，无法执行 VLM 视觉打标",
            code="ASSET_FILE_NOT_FOUND",
            details={"path": image_path.name},
        )

    previous_max = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    try:
        try:
            with Image.open(image_path) as decoded:
                _select_best_animated_frame(decoded)
                decoded.load()
                oriented = ImageOps.exif_transpose(decoded)
                width, height = oriented.size
                if width <= 0 or height <= 0:
                    raise BadRequestError("图片尺寸无效", code="INVALID_IMAGE")

                rgb = _prepare_for_vlm_rgb(oriented)
                if max(width, height) > max_edge:
                    rgb.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)

                out = io.BytesIO()
                rgb.save(out, format="JPEG", quality=jpeg_quality, optimize=True)
                return out.getvalue()
        except BadRequestError:
            raise
        except Image.DecompressionBombError as exc:
            raise BadRequestError(
                "图片像素尺寸过大，超出安全解析上限",
                code="IMAGE_TOO_LARGE",
            ) from exc
        except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
            raise BadRequestError(
                f"无法读取或预处理图片用于 VLM 识别：{exc}",
                code="INVALID_IMAGE",
            ) from exc
    finally:
        Image.MAX_IMAGE_PIXELS = previous_max


def prepare_image_for_multimodal(
    image_path: Path,
    *,
    max_edge: int = DEFAULT_MULTIMODAL_MAX_EDGE,
    max_pixels: int = DEFAULT_MULTIMODAL_MAX_PIXELS,
    jpeg_quality: int = DEFAULT_MULTIMODAL_JPEG_QUALITY,
) -> bytes:
    """Read an asset and encode a <=max_edge & <=max_pixels RGB JPEG for multimodal APIs."""
    if not image_path.is_file():
        raise BadRequestError(
            "原始图片文件不存在，无法执行多模态图像编码",
            code="ASSET_FILE_NOT_FOUND",
            details={"path": image_path.name},
        )

    previous_max = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    try:
        try:
            with Image.open(image_path) as decoded:
                _select_best_animated_frame(decoded)
                decoded.load()
                oriented = ImageOps.exif_transpose(decoded)
                width, height = oriented.size
                if width <= 0 or height <= 0:
                    raise BadRequestError("图片尺寸无效", code="INVALID_IMAGE")

                rgb = _prepare_for_vlm_rgb(oriented)
                if max(rgb.size) > max_edge:
                    rgb.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)

                cur_w, cur_h = rgb.size
                if max_pixels > 0 and cur_w * cur_h > max_pixels:
                    scale = math.sqrt(max_pixels / float(cur_w * cur_h))
                    next_w = max(1, int(cur_w * scale))
                    next_h = max(1, int(cur_h * scale))
                    while next_w * next_h > max_pixels and (next_w > 1 or next_h > 1):
                        if next_w >= next_h and next_w > 1:
                            next_w -= 1
                        elif next_h > 1:
                            next_h -= 1
                    rgb = rgb.resize((next_w, next_h), Image.Resampling.LANCZOS)

                out = io.BytesIO()
                rgb.save(out, format="JPEG", quality=jpeg_quality, optimize=True)
                return out.getvalue()
        except BadRequestError:
            raise
        except Image.DecompressionBombError as exc:
            raise BadRequestError(
                "图片像素尺寸过大，超出安全解析上限",
                code="IMAGE_TOO_LARGE",
            ) from exc
        except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
            raise BadRequestError(
                f"无法读取或预处理图片用于多模态检索：{exc}",
                code="INVALID_IMAGE",
            ) from exc
    finally:
        Image.MAX_IMAGE_PIXELS = previous_max


def get_or_create_multimodal_jpeg(
    image_path: Path,
    cache_path: Path,
    *,
    max_edge: int = DEFAULT_MULTIMODAL_MAX_EDGE,
    max_pixels: int = DEFAULT_MULTIMODAL_MAX_PIXELS,
    jpeg_quality: int = DEFAULT_MULTIMODAL_JPEG_QUALITY,
) -> bytes:
    """Return cached <=1024px & <=1MP RGB JPEG bytes for multimodal Embedding/Rerank."""
    try:
        if cache_path.is_file() and image_path.is_file():
            cache_stat = cache_path.stat()
            src_stat = image_path.stat()
            if cache_stat.st_size > 0 and cache_stat.st_mtime_ns >= src_stat.st_mtime_ns:
                return cache_path.read_bytes()
    except OSError:
        pass

    jpeg_bytes = prepare_image_for_multimodal(
        image_path,
        max_edge=max_edge,
        max_pixels=max_pixels,
        jpeg_quality=jpeg_quality,
    )
    try:
        write_bytes_atomic(cache_path, jpeg_bytes)
    except OSError as exc:
        logger.debug("Ignoring mmCache write error for %s: %s", cache_path.name, exc)
    return jpeg_bytes


def encode_image_data_uri(image_bytes: bytes, *, mime_type: str = "image/jpeg") -> str:
    """Encode raw image bytes as a base64 data URI for OpenAI-compatible vision payloads."""
    encoded = base64.b64encode(image_bytes).decode("ascii")
    return f"data:{mime_type};base64,{encoded}"


def write_bytes_atomic(target_path: Path, data: bytes) -> None:
    """Write bytes to a sibling temporary file and atomically rename into place."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.parent / f".{target_path.name}.{uuid.uuid4().hex}.tmp"
    try:
        with open(tmp_path, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target_path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
