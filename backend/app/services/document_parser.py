"""Multi-format game lore document parsers (MD / TXT / PDF / DOCX / JSON).

Each parser extracts structured sections with hierarchical ``heading_path`` values
plus a normalized readable Markdown/text representation suitable for original-text
preview and downstream heading-aware chunking.
"""

from __future__ import annotations

import contextlib
import io
import json
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import docx
import pymupdf
import pymupdf4llm
import yaml
from docx.document import Document as DocxDocument
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph

from app.errors import AppError
from app.services.reference_protocol import is_gamelore_uri

DocumentFormat = Literal["md", "txt", "pdf", "docx", "json"]

DOCUMENT_FORMATS: tuple[DocumentFormat, ...] = ("md", "txt", "pdf", "docx", "json")

EXTENSION_TO_FORMAT: dict[str, DocumentFormat] = {
    ".md": "md",
    ".markdown": "md",
    ".txt": "txt",
    ".pdf": "pdf",
    ".docx": "docx",
    ".json": "json",
}

FORMAT_TO_STORAGE_EXT: dict[DocumentFormat, str] = {
    "md": "md",
    "txt": "txt",
    "pdf": "pdf",
    "docx": "docx",
    "json": "json",
}

FORMAT_TO_MEDIA_TYPE: dict[DocumentFormat, str] = {
    "md": "text/markdown; charset=utf-8",
    "txt": "text/plain; charset=utf-8",
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "json": "application/json; charset=utf-8",
}

SUPPORTED_DOCUMENT_EXTENSIONS_LABEL = "MD、TXT、PDF、DOCX、JSON"


def extracted_cache_filename(doc_id: str) -> str:
    """Return the sidecar filename inside rawDocs/ storing cached extracted Markdown text."""
    return f"{doc_id}.extracted.md"

_TEXT_ENCODINGS: tuple[str, ...] = ("utf-8-sig", "utf-8", "gb18030", "gbk", "utf-16", "big5")

# Markdown heading, frontmatter, thematic-break, link & fence patterns
_ATX_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})(?:\s+(.*?))?\s*#*\s*$")
_SETEXT_H1_RE = re.compile(r"^\s{0,3}=+\s*$")
_SETEXT_H2_RE = re.compile(r"^\s{0,3}-+\s*$")
_THEMATIC_BREAK_RE = re.compile(
    r"^\s{0,3}(?:(?:-[ \t]*){3,}|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,})$"
)
_FRONTMATTER_OPEN_RE = re.compile(r"^---[ \t]*$")
_FRONTMATTER_CLOSE_RE = re.compile(r"^(?:---|\.\.\.)[ \t]*$")
_FENCE_OPEN_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
_ORDERED_LIST_RE = re.compile(r"^\s*\d+[.)]\s+")
_KEY_VALUE_LINE_RE = re.compile(r"^[^:：\n]{1,32}[:：]\s*\S")
_SETEXT_DISALLOWED_ENDINGS = (
    "。",
    "！",
    "？",
    "；",
    "，",
    "、",
    ".",
    "!",
    "?",
    ";",
    ",",
    "”",
    "’",
    "」",
    "』",
    '"',
    "'",
)
_INLINE_CODE_SPLIT_RE = re.compile(r"(`+[^`\n]*?`+)")
_MD_IMAGE_RE = re.compile(
    r"!\[([^\]]*)\]\(\s*(?:<([^>\n]+)>|([^\s)\n]+))(?:\s+(?:\"[^\"]*\"|'[^']*'))?\s*\)"
)
_MD_LINK_RE = re.compile(
    r"(?<!!)\[([^\]]+)\]\(\s*(?:<([^>\n]+)>|([^\s)\n]+))(?:\s+(?:\"[^\"]*\"|'[^']*'))?\s*\)"
)
_WIKI_EMBED_RE = re.compile(r"!\[\[([^\]\n]+)\]\]")
_WIKI_LINK_RE = re.compile(r"(?<!!)\[\[([^\]\n]+)\]\]")
# Standalone wiki/docs navigation footer lines left after stripping relative links
# (e.g. "← 上一篇：静候光临 | 返回进程Ⅳ·旧话导读 | 下一篇：着新墨 →").
_NAV_FOOTER_LINE_RE = re.compile(
    r"^\s*(?:"
    r"[←◀<]+\s*上一[篇节章回幕话][：:].*"
    r"|.*\|\s*下一[篇节章回幕话][：:].*[→▶>]+\s*"
    r"|返回[^|\n]{1,40}(?:导读|目录|总览|索引)\s*(?:\|\s*下一[篇节章回幕话][：:].*)?"
    r")\s*$"
)
_FILENAME_ONLY_ALT_RE = re.compile(
    r"^(?:Pasted image\s+[\w\- .]+|[\w\-./]+)\.(?:png|jpe?g|webp|gif|bmp|svg|tiff?|avif|ico)$",
    re.IGNORECASE,
)
_MEDIA_EXT_RE = re.compile(
    r"\.(?:png|jpe?g|webp|gif|bmp|svg|tiff?|avif|ico|mp4|webm|mp3|wav|ogg|pdf)$",
    re.IGNORECASE,
)
_PRESERVED_URL_PREFIXES = (
    "http://",
    "https://",
    "mailto:",
    "tel:",
    "/api/v1/",
    "data:image/",
)

# Conservative plain-text Chinese / English chapter & section heading heuristics
_TXT_LEVEL1_RE = re.compile(
    r"^(?:"
    r"第[零一二三四五六七八九十百千万两0-9]+[部卷篇](?:\s*[：:.\-—·\s].*)?"
    r"|(?:卷|篇)[零一二三四五六七八九十百千万0-9]+(?:\s*[：:.\-—·\s].*)?"
    r"|(?:Part|Volume|Book)\s+[0-9IVXivx]+(?:\s*[:：.\-—].*)?"
    r")$",
    re.IGNORECASE,
)
_TXT_LEVEL2_RE = re.compile(
    r"^(?:"
    r"第[零一二三四五六七八九十百千万两0-9]+[章回幕](?:\s*[：:.\-—·\s].*)?"
    r"|(?:序章|终章|尾声|楔子|番外)(?:\s*[：:.\-—·\s].*)?"
    r"|(?:Chapter|Act|Prologue|Epilogue)\b(?:\s+[0-9IVXivx]+)?(?:\s*[:：.\-—].*)?"
    r")$",
    re.IGNORECASE,
)
_TXT_LEVEL3_RE = re.compile(
    r"^(?:"
    r"第[零一二三四五六七八九十百千万两0-9]+[节话折](?:\s*[：:.\-—·\s].*)?"
    r"|(?:Section|Scene)\s+[0-9IVXivx]+(?:\s*[:：.\-—].*)?"
    r"|【[^【】\n]{1,40}】"
    r")$",
    re.IGNORECASE,
)
_TXT_DISALLOWED_HEADING_ENDINGS = ("。", "！", "？", "，", "；", "、", ",", ";", ".", "!", "?")

# DOCX heading style matching (English + localized Chinese Word templates)
_DOCX_HEADING_RE = re.compile(r"^(?:heading|标题)\s*(\d+)$", re.IGNORECASE)

# JSON auto-detection priority lists
_JSON_WRAPPER_KEYS: tuple[str, ...] = (
    "items",
    "data",
    "entries",
    "records",
    "list",
    "dialogues",
    "dialogs",
    "documents",
    "chapters",
    "quests",
    "rows",
    "lore",
    "scripts",
)
_JSON_TITLE_KEYS: tuple[str, ...] = (
    "title",
    "name",
    "heading",
    "subject",
    "label",
    "quest_name",
    "questName",
    "chapter_title",
    "chapterTitle",
    "scene_name",
    "sceneName",
    "entry_title",
    "entryTitle",
    "id",
)
_JSON_HEADING_KEYS: tuple[str, ...] = (
    "headingPath",
    "heading_path",
    "chapter",
    "section",
    "arc",
    "category",
    "group",
    "scene",
    "act",
    "location",
    "book",
    "volume",
)
_JSON_CONTENT_KEYS: tuple[str, ...] = (
    "content",
    "text",
    "body",
    "description",
    "desc",
    "dialogue",
    "dialog",
    "lines",
    "lore",
    "story",
    "script",
    "summary",
    "detail",
    "details",
    "value",
    "message",
)
_JSON_META_HINT_KEYS: tuple[str, ...] = (
    "speaker",
    "character",
    "role",
    "faction",
    "stage",
    "tags",
)

_PDF_READABLE_CHAR_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]")


class DocumentParseError(AppError):
    """Structured domain error raised when a document cannot be parsed or yields no text."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "DOCUMENT_PARSE_ERROR",
        status_code: int = 400,
        details: Any = None,
    ) -> None:
        super().__init__(
            code=code,
            message=message,
            status_code=status_code,
            details=details,
        )


@dataclass(frozen=True, slots=True)
class JsonFieldMapping:
    """Optional field mapping configuration for importing structured JSON documents."""

    items_path: str | None = None
    title_field: str | None = None
    content_field: str | None = None
    heading_field: str | None = None
    extra_fields: tuple[str, ...] = ()

    @property
    def is_explicit(self) -> bool:
        return any(
            (
                self.items_path,
                self.title_field,
                self.content_field,
                self.heading_field,
                bool(self.extra_fields),
            )
        )


@dataclass(frozen=True, slots=True)
class ParsedSection:
    """Single logical section preserving its hierarchical heading path."""

    heading_path: str
    text: str
    mergeable: bool = True


@dataclass(frozen=True, slots=True)
class ParsedDocument:
    """Result of parsing a raw document prior to chunking."""

    source_format: DocumentFormat
    sections: list[ParsedSection]
    normalized_text: str
    item_count: int | None = None
    frontmatter: dict[str, Any] = field(default_factory=dict)
    warnings: tuple[str, ...] = field(default_factory=tuple)


def detect_document_format(filename: str | None) -> DocumentFormat:
    """Detect one of the 5 supported document formats from filename extension."""
    if not filename:
        raise DocumentParseError(
            f"无法识别文件格式，仅支持 {SUPPORTED_DOCUMENT_EXTENSIONS_LABEL}",
            code="UNSUPPORTED_DOCUMENT_FORMAT",
        )
    ext = Path(filename).suffix.lower()
    fmt = EXTENSION_TO_FORMAT.get(ext)
    if fmt is None:
        shown = ext or "无扩展名"
        raise DocumentParseError(
            f"不支持的文档格式（{shown}），仅支持 {SUPPORTED_DOCUMENT_EXTENSIONS_LABEL}",
            code="UNSUPPORTED_DOCUMENT_FORMAT",
            details={"extension": ext or None},
        )
    return fmt


def _normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\ufeff", "")


def _clean_heading_text(raw: str) -> str:
    cleaned = re.sub(r"\s+", " ", raw).strip()
    # Strip basic Markdown inline wrappers commonly emitted by PDF converters (e.g. **Title**).
    while len(cleaned) >= 4 and (
        (cleaned.startswith("**") and cleaned.endswith("**"))
        or (cleaned.startswith("__") and cleaned.endswith("__"))
    ):
        cleaned = cleaned[2:-2].strip()
    cleaned = cleaned.strip("#").strip()
    return cleaned[:160]


def _format_heading_path(stack: list[tuple[int, str]]) -> str:
    parts = [title for _lvl, title in stack if title]
    return " / ".join(parts)


def _push_heading(stack: list[tuple[int, str]], level: int, raw_title: str) -> None:
    title = _clean_heading_text(raw_title)
    if not title:
        return
    while stack and stack[-1][0] >= level:
        stack.pop()
    stack.append((level, title))


def decode_text_bytes(raw_bytes: bytes, *, format_label: str = "文本") -> str:
    """Decode text bytes using UTF-8 / GB18030 / UTF-16 fallbacks, rejecting binary data."""
    if not raw_bytes:
        raise DocumentParseError(f"{format_label}文件为空", code="EMPTY_DOCUMENT")

    # Detect UTF-16 BOM upfront before checking for NUL bytes.
    if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return _normalize_newlines(raw_bytes.decode("utf-16"))
        except UnicodeDecodeError as exc:
            raise DocumentParseError(
                f"{format_label}文件 UTF-16 编码损坏，无法解码",
                code="TEXT_DECODE_ERROR",
            ) from exc

    if b"\x00" in raw_bytes[:8192]:
        raise DocumentParseError(
            f"{format_label}文件包含二进制控制字符，无法作为纯文本解析",
            code="BINARY_CONTENT_IN_TEXT",
        )

    for encoding in _TEXT_ENCODINGS:
        if encoding == "utf-16":
            continue
        try:
            return _normalize_newlines(raw_bytes.decode(encoding))
        except UnicodeDecodeError:
            continue

    raise DocumentParseError(
        f"{format_label}文件编码不受支持，请转换为 UTF-8 后重试",
        code="TEXT_DECODE_ERROR",
    )


def _finalize_section_text(lines: list[str]) -> str:
    joined = "\n".join(lines).strip()
    # Collapse excessive blank lines while preserving paragraph boundaries.
    return re.sub(r"\n{3,}", "\n\n", joined)


def _extract_yaml_frontmatter(lines: list[str]) -> tuple[dict[str, Any], list[str]]:
    """Strip leading YAML frontmatter (`--- ... ---`) and return `(metadata, body_lines)`."""
    if len(lines) < 2 or not _FRONTMATTER_OPEN_RE.match(lines[0]):
        return {}, lines

    close_idx: int | None = None
    for idx in range(1, min(len(lines), 400)):
        if _FRONTMATTER_CLOSE_RE.match(lines[idx]):
            close_idx = idx
            break

    if close_idx is None:
        return {}, lines

    raw_yaml = "\n".join(lines[1:close_idx])
    if not raw_yaml.strip():
        return {}, lines[close_idx + 1 :]

    try:
        loaded = yaml.safe_load(raw_yaml)
    except yaml.YAMLError:
        # Fallback: accept simple YAML key: value blocks even with unquoted colons.
        non_empty = [
            ln for ln in lines[1:close_idx] if ln.strip() and not ln.lstrip().startswith("#")
        ]
        if not non_empty or not any(":" in ln for ln in non_empty):
            return {}, lines
        fallback_meta: dict[str, Any] = {}
        for ln in non_empty:
            if not ln[0].isspace() and ":" in ln:
                k, v = ln.split(":", 1)
                key = k.strip()
                if key:
                    fallback_meta[key] = v.strip().strip("'\"")
        if not fallback_meta:
            return {}, lines
        return fallback_meta, lines[close_idx + 1 :]

    if isinstance(loaded, dict):
        cleaned_meta = {str(k).strip(): v for k, v in loaded.items() if str(k).strip()}
        return cleaned_meta, lines[close_idx + 1 :]

    # Not a YAML mapping (e.g. prose between two horizontal rules): keep document untouched.
    return {}, lines


def _is_preserved_markdown_url(target: str) -> bool:
    cleaned = target.strip()
    if not cleaned:
        return False
    lowered = cleaned.lower()
    if is_gamelore_uri(cleaned):
        return True
    return lowered.startswith(_PRESERVED_URL_PREFIXES)


def _clean_markdown_inline_links(line: str) -> str:
    """Clean relative dead links/images and wikilinks on a non-code line, preserving live URIs."""
    if (
        "](" not in line
        and "[[" not in line
    ):
        return line

    def _replace_images(match: re.Match[str]) -> str:
        alt = (match.group(1) or "").strip()
        target = (match.group(2) or match.group(3) or "").strip()
        if _is_preserved_markdown_url(target):
            return match.group(0)
        if not alt or _FILENAME_ONLY_ALT_RE.fullmatch(alt):
            return ""
        return alt

    def _replace_links(match: re.Match[str]) -> str:
        label = match.group(1)
        target = (match.group(2) or match.group(3) or "").strip()
        if _is_preserved_markdown_url(target):
            return match.group(0)
        return label

    def _replace_wiki_embed(match: re.Match[str]) -> str:
        inner = match.group(1).strip()
        target = inner.split("|", 1)[0].split("#", 1)[0].strip()
        if not target or _MEDIA_EXT_RE.search(target):
            return ""
        parts = inner.split("|", 1)
        return (parts[1].strip() if len(parts) == 2 and parts[1].strip() else target)

    def _replace_wiki_link(match: re.Match[str]) -> str:
        inner = match.group(1).strip()
        if "|" in inner:
            target_part, alias_part = inner.split("|", 1)
            alias = alias_part.strip()
            if alias:
                return alias
            inner = target_part.strip()
        if "#" in inner:
            page_part, anchor_part = inner.split("#", 1)
            return page_part.strip() or anchor_part.strip()
        return inner.rsplit("/", 1)[-1].strip() or inner

    # Preserve inline code spans (`...`) verbatim while cleaning surrounding prose.
    segments = _INLINE_CODE_SPLIT_RE.split(line)
    for i in range(0, len(segments), 2):
        seg = segments[i]
        if "](" in seg:
            seg = _MD_IMAGE_RE.sub(_replace_images, seg)
            seg = _MD_LINK_RE.sub(_replace_links, seg)
        if "[[" in seg:
            seg = _WIKI_EMBED_RE.sub(_replace_wiki_embed, seg)
            seg = _WIKI_LINK_RE.sub(_replace_wiki_link, seg)
        segments[i] = seg
    cleaned = "".join(segments)
    # Remove empty list bullet artifacts left after stripping standalone dead image lines.
    if re.fullmatch(r"\s*[-*+]\s*", cleaned):
        return ""
    return cleaned


def _document_uses_atx_headings(lines: list[str]) -> bool:
    """Return True if the Markdown body contains any ATX headings outside fenced code blocks."""
    in_fence = False
    fence_char = ""
    fence_len = 0
    for line in lines:
        if in_fence:
            stripped = line.strip()
            if (
                stripped
                and all(ch == fence_char for ch in stripped)
                and len(stripped) >= fence_len
            ):
                in_fence = False
            continue
        fm = _FENCE_OPEN_RE.match(line)
        if fm:
            token = fm.group(1)
            in_fence = True
            fence_char = token[0]
            fence_len = len(token)
            continue
        am = _ATX_HEADING_RE.match(line)
        if am and (am.group(2) or "").strip():
            return True
    return False


def _is_likely_setext_heading(
    line: str,
    next_line: str,
    *,
    is_h2: bool,
    prev_line_nonempty: bool,
    doc_has_atx: bool,
) -> bool:
    """Conservatively distinguish true Setext headings from prose followed by `---` dividers."""
    if is_h2 and prev_line_nonempty:
        return False

    stripped = line.strip()
    if not stripped:
        return False
    max_len = 60 if is_h2 else 80
    if len(stripped) > max_len:
        return False
    if stripped.startswith(("-", "*", "+", ">", "|", "#", "!", "[", "<")):
        return False
    if _ORDERED_LIST_RE.match(stripped):
        return False
    if stripped.endswith(_SETEXT_DISALLOWED_ENDINGS):
        return False
    if _KEY_VALUE_LINE_RE.match(stripped):
        return False
    if "](" in stripped or "[[" in stripped:
        return False

    # In Markdown documents that already use ATX headings (`#`/`##`), exact `---` is almost
    # always a horizontal thematic break rather than a Setext H2 underline.
    if is_h2 and next_line.strip() == "---" and doc_has_atx:
        return False

    return True


def parse_markdown_text(
    text: str,
    *,
    source_format: DocumentFormat = "md",
) -> ParsedDocument:
    """Parse Markdown into heading-scoped sections, handling frontmatter, dividers & dead links."""
    normalized = _normalize_newlines(text)
    if not normalized.strip():
        raise DocumentParseError("文档内容为空，未提取到有效文本", code="EMPTY_DOCUMENT")

    raw_lines = normalized.split("\n")
    frontmatter, lines = _extract_yaml_frontmatter(raw_lines)
    doc_has_atx = _document_uses_atx_headings(lines)

    sections: list[ParsedSection] = []
    heading_stack: list[tuple[int, str]] = []
    buffer: list[str] = []
    cleaned_body_lines: list[str] = []

    in_fence = False
    fence_char = ""
    fence_len = 0

    def _flush() -> None:
        body = _finalize_section_text(buffer)
        buffer.clear()
        if body:
            sections.append(
                ParsedSection(
                    heading_path=_format_heading_path(heading_stack),
                    text=body,
                )
            )

    idx = 0
    total_lines = len(lines)
    while idx < total_lines:
        line = lines[idx]

        # Track fenced code blocks so '#' lines & links inside code blocks remain untouched.
        if in_fence:
            buffer.append(line)
            cleaned_body_lines.append(line)
            stripped = line.strip()
            if (
                stripped
                and all(ch == fence_char for ch in stripped)
                and len(stripped) >= fence_len
            ):
                in_fence = False
                fence_char = ""
                fence_len = 0
            idx += 1
            continue

        fence_match = _FENCE_OPEN_RE.match(line)
        if fence_match:
            token = fence_match.group(1)
            in_fence = True
            fence_char = token[0]
            fence_len = len(token)
            buffer.append(line)
            cleaned_body_lines.append(line)
            idx += 1
            continue

        # ATX headings: # .. ######
        atx_match = _ATX_HEADING_RE.match(line)
        if atx_match and (atx_match.group(2) or "").strip():
            _flush()
            level = len(atx_match.group(1))
            clean_title = _clean_markdown_inline_links(atx_match.group(2))
            _push_heading(heading_stack, level, clean_title)
            cleaned_body_lines.append(f"{'#' * level} {_clean_heading_text(clean_title)}")
            idx += 1
            continue

        # Setext headings: Title\n=== or Title\n--- (guarded against thematic-break misjudgment)
        if idx + 1 < total_lines and line.strip():
            next_line = lines[idx + 1]
            prev_nonempty = bool(buffer and buffer[-1].strip())
            if _SETEXT_H1_RE.match(next_line) and _is_likely_setext_heading(
                line,
                next_line,
                is_h2=False,
                prev_line_nonempty=prev_nonempty,
                doc_has_atx=doc_has_atx,
            ):
                _flush()
                clean_title = _clean_markdown_inline_links(line)
                _push_heading(heading_stack, 1, clean_title)
                cleaned_body_lines.append(f"# {_clean_heading_text(clean_title)}")
                idx += 2
                continue
            if _SETEXT_H2_RE.match(next_line) and _is_likely_setext_heading(
                line,
                next_line,
                is_h2=True,
                prev_line_nonempty=prev_nonempty,
                doc_has_atx=doc_has_atx,
            ):
                _flush()
                clean_title = _clean_markdown_inline_links(line)
                _push_heading(heading_stack, 2, clean_title)
                cleaned_body_lines.append(f"## {_clean_heading_text(clean_title)}")
                idx += 2
                continue

        # Standalone thematic breaks (--- / *** / ___) act as paragraph separators.
        if _THEMATIC_BREAK_RE.match(line):
            buffer.append("")
            cleaned_body_lines.append("")
            idx += 1
            continue

        cleaned_line = _clean_markdown_inline_links(line)
        if _NAV_FOOTER_LINE_RE.match(cleaned_line):
            idx += 1
            continue
        buffer.append(cleaned_line)
        cleaned_body_lines.append(cleaned_line)
        idx += 1

    _flush()

    if not sections:
        # Document consisted solely of headings without body lines: preserve heading text cleanly.
        fallback = _finalize_section_text(
            [
                _clean_heading_text(_clean_markdown_inline_links(m.group(2) or ""))
                for ln in lines
                if (m := _ATX_HEADING_RE.match(ln)) and (m.group(2) or "").strip()
            ]
        )
        if not fallback:
            raise DocumentParseError("文档内容为空，未提取到有效文本", code="EMPTY_DOCUMENT")
        sections.append(ParsedSection(heading_path="", text=fallback))

    clean_normalized = re.sub(r"\n{3,}", "\n\n", "\n".join(cleaned_body_lines)).strip()
    return ParsedDocument(
        source_format=source_format,
        sections=sections,
        normalized_text=clean_normalized,
        frontmatter=frontmatter,
    )


def _detect_txt_heading(line: str, *, prev_blank: bool, next_blank: bool) -> tuple[int, str] | None:
    """Conservatively recognize chapter/section headings in plain TXT game scripts."""
    stripped = line.strip()
    if not stripped or len(stripped) > 64:
        return None

    # Allow explicit Markdown headings inside .txt files.
    atx_match = _ATX_HEADING_RE.match(line)
    if atx_match and (atx_match.group(2) or "").strip():
        return len(atx_match.group(1)), atx_match.group(2).strip()

    if stripped.endswith(_TXT_DISALLOWED_HEADING_ENDINGS):
        return None

    if _TXT_LEVEL1_RE.match(stripped):
        return 1, stripped
    if _TXT_LEVEL2_RE.match(stripped):
        return 2, stripped
    if _TXT_LEVEL3_RE.match(stripped):
        # Bracketed headings like 【背景设定】 are only headings when standing on their own line.
        if stripped.startswith("【") and not (prev_blank or next_blank):
            return None
        title = (
            stripped[1:-1].strip()
            if stripped.startswith("【") and stripped.endswith("】")
            else stripped
        )
        return 3, title

    return None


def parse_txt_text(text: str) -> ParsedDocument:
    """Parse plain TXT documents with gentle Chinese/English chapter heading detection."""
    normalized = _normalize_newlines(text)
    if not normalized.strip():
        raise DocumentParseError("TXT 文档内容为空，未提取到有效文本", code="EMPTY_DOCUMENT")

    lines = normalized.split("\n")
    sections: list[ParsedSection] = []
    heading_stack: list[tuple[int, str]] = []
    buffer: list[str] = []

    def _flush() -> None:
        body = _finalize_section_text(buffer)
        buffer.clear()
        if body:
            sections.append(
                ParsedSection(
                    heading_path=_format_heading_path(heading_stack),
                    text=body,
                )
            )

    total_lines = len(lines)
    for idx, line in enumerate(lines):
        prev_blank = idx == 0 or not lines[idx - 1].strip()
        next_blank = idx == total_lines - 1 or not lines[idx + 1].strip()
        heading = _detect_txt_heading(line, prev_blank=prev_blank, next_blank=next_blank)
        if heading is not None:
            _flush()
            level, title = heading
            _push_heading(heading_stack, level, title)
            continue
        buffer.append(line)

    _flush()

    if not sections:
        cleaned = re.sub(r"\n{3,}", "\n\n", normalized).strip()
        sections.append(ParsedSection(heading_path="", text=cleaned))

    clean_normalized = re.sub(r"\n{3,}", "\n\n", normalized).strip()
    return ParsedDocument(
        source_format="txt",
        sections=sections,
        normalized_text=clean_normalized,
    )


def parse_pdf_file(file_path: Path) -> ParsedDocument:
    """Extract Markdown via pymupdf4llm, rejecting encrypted or scan-only PDFs."""
    try:
        pdf_doc = pymupdf.open(str(file_path))
    except Exception as exc:
        raise DocumentParseError(
            f"PDF 文件已损坏或格式无效：{exc}",
            code="PDF_CORRUPTED",
        ) from exc

    try:
        if pdf_doc.is_encrypted:
            # Some PDFs carry empty-password copy restrictions; try empty auth before rejecting.
            if not pdf_doc.authenticate(""):
                raise DocumentParseError(
                    "PDF 已加密并设置了打开密码，无法解析，请先解密后再导入",
                    code="PDF_ENCRYPTED",
                )

        if pdf_doc.page_count <= 0:
            raise DocumentParseError("PDF 不包含任何页面", code="EMPTY_DOCUMENT")

        # Suppress optional RapidOCR info prints emitted to stdout by pymupdf4llm.
        capture = io.StringIO()
        try:
            with contextlib.redirect_stdout(capture):
                raw_md = pymupdf4llm.to_markdown(pdf_doc, use_ocr=False, show_progress=False)
        except TypeError:
            with contextlib.redirect_stdout(capture):
                raw_md = pymupdf4llm.to_markdown(pdf_doc, use_ocr=False)
        except Exception as exc:
            raise DocumentParseError(
                f"PDF 文本提取失败：{exc}",
                code="PDF_PARSE_ERROR",
            ) from exc
    finally:
        pdf_doc.close()

    if not isinstance(raw_md, str):
        raw_md = str(raw_md or "")

    # Strip horizontal page-divider noise emitted by pymupdf4llm if nothing real accompanies it.
    cleaned_md = _normalize_newlines(raw_md).strip()
    if not cleaned_md or not _PDF_READABLE_CHAR_RE.search(cleaned_md):
        raise DocumentParseError(
            "PDF 未提取到可读文本，可能为纯图片扫描件或仅包含矢量图形",
            code="PDF_NO_TEXT",
        )

    return parse_markdown_text(cleaned_md, source_format="pdf")


def _detect_docx_heading_level(paragraph: Paragraph) -> int | None:
    """Detect heading level (1..6) from Word style name or paragraph outlineLvl XML."""
    style_name = (paragraph.style.name or "").strip() if paragraph.style is not None else ""
    lowered = style_name.lower()
    if lowered in ("title", "文档标题"):
        return 1
    if lowered in ("subtitle", "副标题"):
        return 2
    match = _DOCX_HEADING_RE.match(style_name)
    if match:
        level = int(match.group(1))
        return max(1, min(6, level))

    # Fallback: check <w:outlineLvl w:val="N"/> on paragraph properties or style properties.
    p_pr = paragraph._p.pPr
    if p_pr is not None:
        outline = p_pr.find("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}outlineLvl")
        if outline is not None:
            raw_val = outline.get("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}val")
            if raw_val is not None and raw_val.isdigit():
                lvl = int(raw_val) + 1
                if 1 <= lvl <= 6:
                    return lvl
    return None


def _table_to_markdown(table: Table) -> str:
    """Convert a python-docx Table into a clean Markdown table."""
    rows_out: list[list[str]] = []
    for row in table.rows:
        cells: list[str] = []
        last_tc: Any = None
        for cell in row.cells:
            # Skip duplicate references produced by horizontally merged cells.
            if cell._tc is last_tc:
                continue
            last_tc = cell._tc
            cell_text = " ".join(
                part.strip() for part in cell.text.splitlines() if part.strip()
            )
            cell_text = cell_text.replace("|", "\\|")
            cells.append(cell_text)
        if any(cells):
            rows_out.append(cells)

    if not rows_out:
        return ""

    col_count = max(len(r) for r in rows_out)
    padded = [r + [""] * (col_count - len(r)) for r in rows_out]

    header = padded[0]
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(["---"] * col_count) + " |",
    ]
    for data_row in padded[1:]:
        lines.append("| " + " | ".join(data_row) + " |")
    return "\n".join(lines)


def _iter_docx_blocks(document: DocxDocument) -> list[Paragraph | Table]:
    """Iterate top-level paragraphs and tables in exact document body order."""
    blocks: list[Paragraph | Table] = []
    body = document.element.body
    for child in body.iterchildren():
        if isinstance(child, CT_P):
            blocks.append(Paragraph(child, document))
        elif isinstance(child, CT_Tbl):
            blocks.append(Table(child, document))
    return blocks


def parse_docx_file(file_path: Path) -> ParsedDocument:
    """Parse a DOCX file preserving Heading hierarchy and Word tables in document order."""
    try:
        document = docx.Document(str(file_path))
    except (zipfile.BadZipFile, OSError, ValueError, KeyError) as exc:
        raise DocumentParseError(
            f"DOCX 文件已损坏或不是有效的 Word 文档：{exc}",
            code="DOCX_CORRUPTED",
        ) from exc
    except Exception as exc:
        raise DocumentParseError(
            f"DOCX 解析失败：{exc}",
            code="DOCX_PARSE_ERROR",
        ) from exc

    sections: list[ParsedSection] = []
    heading_stack: list[tuple[int, str]] = []
    buffer: list[str] = []
    md_parts: list[str] = []

    def _flush() -> None:
        body = _finalize_section_text(buffer)
        buffer.clear()
        if body:
            sections.append(
                ParsedSection(
                    heading_path=_format_heading_path(heading_stack),
                    text=body,
                )
            )

    for block in _iter_docx_blocks(document):
        if isinstance(block, Paragraph):
            text = _normalize_newlines(block.text).strip()
            if not text:
                continue
            heading_level = _detect_docx_heading_level(block)
            if heading_level is not None:
                _flush()
                _push_heading(heading_stack, heading_level, text)
                md_parts.append(f"{'#' * heading_level} {_clean_heading_text(text)}")
            else:
                buffer.append(text)
                md_parts.append(text)
        else:
            table_md = _table_to_markdown(block)
            if table_md:
                buffer.append(table_md)
                md_parts.append(table_md)

    _flush()

    if not sections:
        raise DocumentParseError("DOCX 文档未提取到有效文本内容", code="EMPTY_DOCUMENT")

    normalized_text = re.sub(r"\n{3,}", "\n\n", "\n\n".join(md_parts)).strip()
    return ParsedDocument(
        source_format="docx",
        sections=sections,
        normalized_text=normalized_text,
    )


def _resolve_dot_path(obj: Any, path: str) -> tuple[bool, Any]:
    """Traverse a dot-separated field path inside nested dicts (supports exact key fallback)."""
    cleaned = path.strip()
    if not cleaned:
        return False, None
    if isinstance(obj, dict) and cleaned in obj:
        return True, obj[cleaned]

    current: Any = obj
    for segment in cleaned.split("."):
        if isinstance(current, dict) and segment in current:
            current = current[segment]
        else:
            return False, None
    return True, current


def _stringify_json_value(value: Any) -> str:
    """Convert scalar, list, or nested dict values into clean human-readable lore text."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return _normalize_newlines(value).strip()
    if isinstance(value, list):
        rendered_items: list[str] = []
        for item in value:
            if isinstance(item, dict):
                # Recognize dialogue-style objects such as {"speaker": "A", "text": "..."}.
                speaker = _pick_first_scalar(item, ("speaker", "character", "name", "role"))
                line = _pick_first_scalar(item, ("text", "line", "content", "dialogue", "message"))
                if speaker and line:
                    rendered_items.append(f"{speaker}：{line}")
                else:
                    sub = _render_dict_as_lines(item, exclude_keys=set())
                    if sub:
                        rendered_items.append(sub)
            else:
                text = _stringify_json_value(item)
                if text:
                    rendered_items.append(text)
        return "\n".join(rendered_items).strip()
    if isinstance(value, dict):
        return _render_dict_as_lines(value, exclude_keys=set())
    return str(value).strip()


def _pick_first_scalar(obj: dict[str, Any], keys: tuple[str, ...]) -> str:
    lower_map = {k.lower(): k for k in obj}
    for candidate in keys:
        actual = candidate if candidate in obj else lower_map.get(candidate.lower())
        if actual is None:
            continue
        val = obj[actual]
        if isinstance(val, (str, int, float)) and str(val).strip():
            return _normalize_newlines(str(val)).strip()
    return ""


def _pick_first_field(obj: dict[str, Any], keys: tuple[str, ...]) -> tuple[str | None, Any]:
    lower_map = {k.lower(): k for k in obj}
    for candidate in keys:
        actual = candidate if candidate in obj else lower_map.get(candidate.lower())
        if actual is None:
            continue
        val = obj[actual]
        if val is not None and _stringify_json_value(val):
            return actual, val
    return None, None


def _render_dict_as_lines(obj: dict[str, Any], *, exclude_keys: set[str]) -> str:
    lines: list[str] = []
    for key, val in obj.items():
        if key in exclude_keys:
            continue
        rendered = _stringify_json_value(val)
        if not rendered:
            continue
        if "\n" in rendered:
            lines.append(f"{key}：\n{rendered}")
        else:
            lines.append(f"{key}：{rendered}")
    return "\n".join(lines).strip()


def _extract_json_records(data: Any, items_path: str | None) -> list[Any]:
    """Locate the target record list inside parsed JSON using explicit path or auto-detection."""
    if items_path:
        found, target = _resolve_dot_path(data, items_path)
        if not found:
            raise DocumentParseError(
                f"JSON 中未找到指定的数组路径「{items_path}」",
                code="JSON_MAPPING_ERROR",
                details={"itemsPath": items_path},
            )
        if isinstance(target, list):
            return target
        if isinstance(target, dict):
            return [target]
        raise DocumentParseError(
            f"JSON 路径「{items_path}」对应的值不是数组或对象",
            code="JSON_MAPPING_ERROR",
            details={"itemsPath": items_path},
        )

    if isinstance(data, list):
        return data

    if isinstance(data, dict):
        # 1. Check standard wrapper keys first.
        lower_map = {k.lower(): k for k in data}
        for key in _JSON_WRAPPER_KEYS:
            actual = key if key in data else lower_map.get(key.lower())
            if actual is not None and isinstance(data[actual], list):
                return data[actual]
        # 2. If there is exactly one list-of-dicts field, unwrap it automatically.
        dict_lists = [
            val
            for val in data.values()
            if isinstance(val, list) and val and all(isinstance(el, dict) for el in val[:5])
        ]
        if len(dict_lists) == 1:
            return dict_lists[0]
        # 3. Treat a single JSON object as a 1-entry document.
        return [data]

    raise DocumentParseError(
        "JSON 根节点必须为对象或对象数组，不支持纯标量 JSON",
        code="JSON_UNSUPPORTED_ROOT",
    )


def parse_json_bytes(
    raw_bytes: bytes,
    *,
    mapping: JsonFieldMapping | None = None,
) -> ParsedDocument:
    """Parse JSON array/object lore dumps with auto-detection or explicit field mapping."""
    text = decode_text_bytes(raw_bytes, format_label="JSON")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise DocumentParseError(
            f"JSON 格式非法（第 {exc.lineno} 行第 {exc.colno} 列）：{exc.msg}",
            code="INVALID_JSON",
        ) from exc

    active_mapping = mapping or JsonFieldMapping()
    records = _extract_json_records(data, active_mapping.items_path)
    if not records:
        raise DocumentParseError("JSON 数组中不包含任何条目", code="EMPTY_DOCUMENT")

    sections: list[ParsedSection] = []
    md_blocks: list[str] = []
    explicit_content_hits = 0

    for idx, record in enumerate(records, start=1):
        if isinstance(record, str):
            body = _normalize_newlines(record).strip()
            if not body:
                continue
            heading = f"条目 #{idx}"
            sections.append(ParsedSection(heading_path=heading, text=body, mergeable=False))
            md_blocks.append(f"## {heading}\n\n{body}")
            continue

        if not isinstance(record, dict):
            rendered = _stringify_json_value(record)
            if not rendered:
                continue
            heading = f"条目 #{idx}"
            sections.append(ParsedSection(heading_path=heading, text=rendered, mergeable=False))
            md_blocks.append(f"## {heading}\n\n{rendered}")
            continue

        used_top_keys: set[str] = set()

        # 1. Parent heading path (optional)
        parent_heading = ""
        if active_mapping.heading_field:
            found, val = _resolve_dot_path(record, active_mapping.heading_field)
            if found:
                parent_heading = _clean_heading_text(_stringify_json_value(val))
                used_top_keys.add(active_mapping.heading_field.split(".", 1)[0])
        else:
            hk, hv = _pick_first_field(record, _JSON_HEADING_KEYS)
            if hk is not None:
                parent_heading = _clean_heading_text(_stringify_json_value(hv))
                used_top_keys.add(hk)

        # 2. Entry title
        entry_title = ""
        if active_mapping.title_field:
            found, val = _resolve_dot_path(record, active_mapping.title_field)
            if found:
                entry_title = _clean_heading_text(_stringify_json_value(val))
                used_top_keys.add(active_mapping.title_field.split(".", 1)[0])
        else:
            tk, tv = _pick_first_field(record, _JSON_TITLE_KEYS)
            if tk is not None:
                entry_title = _clean_heading_text(_stringify_json_value(tv))
                used_top_keys.add(tk)

        # 3. Body content
        body_text = ""
        if active_mapping.content_field:
            found, val = _resolve_dot_path(record, active_mapping.content_field)
            if found:
                body_text = _stringify_json_value(val)
                if body_text:
                    explicit_content_hits += 1
                used_top_keys.add(active_mapping.content_field.split(".", 1)[0])
        else:
            ck, cv = _pick_first_field(record, _JSON_CONTENT_KEYS)
            if ck is not None:
                body_text = _stringify_json_value(cv)
                used_top_keys.add(ck)
            else:
                body_text = _render_dict_as_lines(record, exclude_keys=used_top_keys)

        # 4. Extra metadata lines (explicit extra_fields or helpful auto-detected speaker/tags)
        meta_lines: list[str] = []
        if active_mapping.extra_fields:
            for field_path in active_mapping.extra_fields:
                found, val = _resolve_dot_path(record, field_path)
                if not found:
                    continue
                rendered = _stringify_json_value(val)
                if rendered:
                    label = field_path.rsplit(".", 1)[-1]
                    meta_lines.append(f"{label}：{rendered}")
        elif not active_mapping.content_field and body_text:
            # Auto-include speaker/character/tags hints if present and not already used.
            lower_map = {k.lower(): k for k in record}
            for hint in _JSON_META_HINT_KEYS:
                actual = hint if hint in record else lower_map.get(hint.lower())
                if actual is None or actual in used_top_keys:
                    continue
                rendered = _stringify_json_value(record[actual])
                if rendered and len(rendered) <= 120:
                    meta_lines.append(f"{actual}：{rendered}")

        combined_parts = [*meta_lines, body_text] if body_text else meta_lines
        full_body = "\n".join(part for part in combined_parts if part).strip()
        if not full_body:
            continue

        heading_parts: list[str] = []
        if parent_heading:
            heading_parts.append(parent_heading)
        if entry_title and entry_title != parent_heading:
            heading_parts.append(entry_title)
        heading_path = " / ".join(heading_parts) if heading_parts else f"条目 #{idx}"

        sections.append(ParsedSection(heading_path=heading_path, text=full_body, mergeable=False))
        md_blocks.append(f"## {heading_path}\n\n{full_body}")

    if active_mapping.content_field and explicit_content_hits == 0:
        raise DocumentParseError(
            "JSON 字段映射未匹配到任何有效正文内容，"
            f"请检查正文字段「{active_mapping.content_field}」",
            code="JSON_MAPPING_ERROR",
            details={"contentField": active_mapping.content_field},
        )

    if not sections:
        raise DocumentParseError(
            "JSON 中未提取到有效文本内容，请检查文件内容或字段映射配置",
            code="EMPTY_DOCUMENT",
        )

    return ParsedDocument(
        source_format="json",
        sections=sections,
        normalized_text="\n\n".join(md_blocks).strip(),
        item_count=len(sections),
    )


def parse_document_file(
    file_path: Path,
    *,
    source_format: DocumentFormat,
    json_mapping: JsonFieldMapping | None = None,
) -> ParsedDocument:
    """Dispatch document parsing by normalized format."""
    if not file_path.is_file():
        raise DocumentParseError("原始文档文件不存在，无法解析", code="RAW_DOCUMENT_MISSING")

    if source_format == "md":
        raw_bytes = file_path.read_bytes()
        text = decode_text_bytes(raw_bytes, format_label="Markdown")
        return parse_markdown_text(text, source_format="md")

    if source_format == "txt":
        raw_bytes = file_path.read_bytes()
        text = decode_text_bytes(raw_bytes, format_label="TXT")
        return parse_txt_text(text)

    if source_format == "pdf":
        return parse_pdf_file(file_path)

    if source_format == "docx":
        return parse_docx_file(file_path)

    if source_format == "json":
        raw_bytes = file_path.read_bytes()
        return parse_json_bytes(raw_bytes, mapping=json_mapping)

    raise DocumentParseError(
        f"不支持的文档格式：{source_format}",
        code="UNSUPPORTED_DOCUMENT_FORMAT",
    )
