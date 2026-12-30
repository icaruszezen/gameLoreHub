"""Image validation, SHA-256 hashing, EXIF normalization, and WebP thumbnail generation."""

from __future__ import annotations

import hashlib
import io
import os
import uuid
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

from app.errors import BadRequestError

# Guard against decompression bombs while comfortably allowing high-res 8K+ game artwork.
MAX_IMAGE_PIXELS = 120_000_000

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
                if getattr(decoded, "is_animated", False):
                    decoded.seek(0)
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
