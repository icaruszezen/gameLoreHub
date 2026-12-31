"""Shared folder hierarchy normalization and tree-building helpers for documents and entities."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from app.schemas.folders import (
    MAX_FOLDER_DEPTH,
    MAX_FOLDER_PATH_LENGTH,
    FolderTreeNodeResponse,
    normalize_folder_path,
)

__all__ = [
    "MAX_FOLDER_DEPTH",
    "MAX_FOLDER_PATH_LENGTH",
    "FolderTreeNodeResponse",
    "build_folder_filter_sql",
    "build_folder_tree",
    "collect_folder_counts",
    "normalize_folder_path",
]


@dataclass(slots=True)
class _TreeBuilderNode:
    name: str
    path: str
    direct_count: int = 0
    total_count: int = 0
    children: dict[str, _TreeBuilderNode] = field(default_factory=dict)


def build_folder_tree(folder_counts: dict[str, int]) -> list[FolderTreeNodeResponse]:
    """Build a sorted hierarchical folder tree from exact folder_path -> direct_count pairs.

    Root-level items (`folder_path == ''`) are excluded from folder nodes (they remain counted
    in `folderCounts['']` and `totalAll`).
    """
    roots: dict[str, _TreeBuilderNode] = {}

    for raw_path, raw_count in folder_counts.items():
        path = raw_path.strip("/")
        count = int(raw_count)
        if not path or count <= 0:
            continue
        parts = [p for p in path.split("/") if p]
        if not parts:
            continue

        current_map = roots
        prefix_parts: list[str] = []
        last_node: _TreeBuilderNode | None = None
        for part in parts:
            prefix_parts.append(part)
            cur_path = "/".join(prefix_parts)
            node = current_map.get(part)
            if node is None:
                node = _TreeBuilderNode(name=part, path=cur_path)
                current_map[part] = node
            node.total_count += count
            last_node = node
            current_map = node.children

        if last_node is not None:
            last_node.direct_count += count

    def _to_response(nodes: dict[str, _TreeBuilderNode]) -> list[FolderTreeNodeResponse]:
        out: list[FolderTreeNodeResponse] = []
        for node in sorted(nodes.values(), key=lambda n: n.name.casefold()):
            out.append(
                FolderTreeNodeResponse(
                    name=node.name,
                    path=node.path,
                    count=node.total_count,
                    directCount=node.direct_count,
                    children=_to_response(node.children),
                )
            )
        return out

    return _to_response(roots)


def build_folder_filter_sql(
    column: str,
    folder_path: str,
    *,
    recursive: bool,
) -> tuple[str, list[str]]:
    """Build parameterized SQL clause matching an exact folder or its recursive subtree."""
    if not folder_path:
        if recursive:
            return "1 = 1", []
        return f"{column} = ''", []

    if not recursive:
        return f"{column} = ?", [folder_path]

    return f"({column} = ? OR {column} LIKE ?)", [folder_path, f"{folder_path}/%"]


def collect_folder_counts(rows: Iterable[tuple[str, int]]) -> dict[str, int]:
    """Normalize `(folder_path, count)` SQL rows into a sorted dictionary."""
    counts: dict[str, int] = {}
    for raw_path, raw_count in rows:
        key = str(raw_path or "").strip("/")
        counts[key] = counts.get(key, 0) + int(raw_count)
    return dict(sorted(counts.items(), key=lambda item: item[0].casefold()))
