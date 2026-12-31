"""Shared folder hierarchy Pydantic schema and path normalization helper."""

from __future__ import annotations

from pydantic import BaseModel, Field

MAX_FOLDER_PATH_LENGTH = 300
MAX_FOLDER_DEPTH = 12


def normalize_folder_path(raw: str | None) -> str:
    """Normalize a slash-separated relative folder path without leading/trailing slashes.

    Rejects NUL bytes and traversal segments ('.' / '..'). Returns '' for root level.
    """
    if raw is None:
        return ""
    cleaned = raw.replace("\\", "/").replace("\x00", "").strip()
    if not cleaned:
        return ""
    segments: list[str] = []
    for part in cleaned.split("/"):
        seg = part.strip()
        if not seg or seg == ".":
            continue
        if seg == "..":
            raise ValueError("目录路径不能包含相对上级路径 '..'")
        segments.append(seg)
    if len(segments) > MAX_FOLDER_DEPTH:
        raise ValueError(f"目录层级深度不能超过 {MAX_FOLDER_DEPTH} 层")
    normalized = "/".join(segments)
    if len(normalized) > MAX_FOLDER_PATH_LENGTH:
        raise ValueError(f"目录路径长度不能超过 {MAX_FOLDER_PATH_LENGTH} 个字符")
    return normalized


class FolderTreeNodeResponse(BaseModel):
    """Single node in a hierarchical folder tree for documents or entities."""

    name: str
    path: str
    count: int = 0
    directCount: int = 0
    children: list[FolderTreeNodeResponse] = Field(default_factory=list)
