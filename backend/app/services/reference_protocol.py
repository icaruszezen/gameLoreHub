"""Internal in-game URI reference protocol (gamelore://asset|entity|document/<uuid>).

Provides canonical parsing, validation, and strictly game-isolated SQLite resolution so
Markdown lore documents, chunks, REST APIs, and MCP tools can reference visual assets,
entities, and documents by immutable UUID without dead relative links.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

ReferenceKind = Literal["asset", "entity", "document"]

GAMELORE_SCHEME = "gamelore://"

_GAMELORE_URI_RE = re.compile(
    r"gamelore://(asset|entity|document|doc)/"
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
    r"(?:\?[^\s)\"'>]*)?(?:#[^\s)\"'>]*)?",
    re.IGNORECASE,
)


def build_ref_uri(kind: ReferenceKind, target_id: str) -> str:
    """Build canonical gamelore://<kind>/<uuid> URI."""
    return f"{GAMELORE_SCHEME}{kind}/{target_id}"


def is_gamelore_uri(target: str) -> bool:
    """Return True if target uses the GameLoreHub internal reference protocol."""
    return target.strip().lower().startswith(GAMELORE_SCHEME)


@dataclass(slots=True)
class ExtractedReferences:
    """Deduplicated in-order gamelore:// references extracted from text or URI lists."""

    asset_ids: list[str] = field(default_factory=list)
    entity_ids: list[str] = field(default_factory=list)
    document_ids: list[str] = field(default_factory=list)
    uris: list[str] = field(default_factory=list)


def extract_gamelore_references(
    text: str | None = None,
    *,
    uris: list[str] | None = None,
) -> ExtractedReferences:
    """Extract canonical gamelore://asset|entity|document/<uuid> references in encounter order."""
    result = ExtractedReferences()
    seen_assets: set[str] = set()
    seen_entities: set[str] = set()
    seen_docs: set[str] = set()
    seen_uris: set[str] = set()

    sources: list[str] = []
    if text:
        sources.append(text)
    if uris:
        sources.extend(u for u in uris if isinstance(u, str) and u.strip())

    for source in sources:
        for match in _GAMELORE_URI_RE.finditer(source):
            raw_kind = match.group(1).lower()
            kind: ReferenceKind = "document" if raw_kind == "doc" else raw_kind  # type: ignore[assignment]
            target_id = match.group(2).lower()
            canonical = build_ref_uri(kind, target_id)
            if canonical not in seen_uris:
                seen_uris.add(canonical)
                result.uris.append(canonical)
            if kind == "asset" and target_id not in seen_assets:
                seen_assets.add(target_id)
                result.asset_ids.append(target_id)
            elif kind == "entity" and target_id not in seen_entities:
                seen_entities.add(target_id)
                result.entity_ids.append(target_id)
            elif kind == "document" and target_id not in seen_docs:
                seen_docs.add(target_id)
                result.document_ids.append(target_id)

    return result


class ReferenceResolveRequest(BaseModel):
    """Request body for POST /api/v1/games/{gameId}/references/resolve."""

    model_config = ConfigDict(extra="forbid")

    text: str | None = Field(default=None, max_length=200_000)
    uris: list[str] = Field(default_factory=list, max_length=200)

    @model_validator(mode="after")
    def _require_text_or_uris(self) -> ReferenceResolveRequest:
        has_text = bool(self.text and self.text.strip())
        has_uris = any(u.strip() for u in self.uris)
        if not has_text and not has_uris:
            raise ValueError("请至少提供 text 或 uris 参数")
        return self


class ResolvedAssetReference(BaseModel):
    uri: str
    assetId: str
    originalName: str
    mimeType: str
    width: int
    height: int
    tags: list[str] = Field(default_factory=list)
    vlmCaption: str = ""
    vlmCaptionSource: str = "none"
    thumbUrl: str
    fileUrl: str


class ResolvedEntityReference(BaseModel):
    uri: str
    entityId: str
    type: str
    name: str
    faction: str = ""
    summary: str = ""
    coverThumbUrl: str | None = None


class ResolvedDocumentReference(BaseModel):
    uri: str
    documentId: str
    title: str
    category: str
    folderPath: str = ""
    chunkCount: int = 0


class ReferenceResolveResponse(BaseModel):
    """Game-isolated resolution result for gamelore:// URIs."""

    gameId: str
    uris: list[str] = Field(default_factory=list)
    assets: list[ResolvedAssetReference] = Field(default_factory=list)
    entities: list[ResolvedEntityReference] = Field(default_factory=list)
    documents: list[ResolvedDocumentReference] = Field(default_factory=list)
    missingUris: list[str] = Field(default_factory=list)


def _parse_json_str_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item).strip() for item in parsed if isinstance(item, str) and item.strip()]


def resolve_gamelore_references_sync(
    conn: sqlite3.Connection,
    *,
    game_id: str,
    text: str | None = None,
    uris: list[str] | None = None,
) -> ReferenceResolveResponse:
    """Resolve gamelore:// URIs strictly within a single game's knowledge.db."""
    extracted = extract_gamelore_references(text, uris=uris)
    missing: list[str] = []

    assets_out: list[ResolvedAssetReference] = []
    if extracted.asset_ids:
        placeholders = ", ".join("?" for _ in extracted.asset_ids)
        rows = conn.execute(
            f"""
            SELECT id, original_name, mime_type, width, height,
                   tags_json, vlm_caption, vlm_caption_source
            FROM assets
            WHERE id IN ({placeholders})
            """,
            extracted.asset_ids,
        ).fetchall()
        by_id = {str(r["id"]): r for r in rows}
        for aid in extracted.asset_ids:
            row = by_id.get(aid)
            uri = build_ref_uri("asset", aid)
            if row is None:
                missing.append(uri)
                continue
            assets_out.append(
                ResolvedAssetReference(
                    uri=uri,
                    assetId=aid,
                    originalName=str(row["original_name"]),
                    mimeType=str(row["mime_type"]),
                    width=int(row["width"]),
                    height=int(row["height"]),
                    tags=_parse_json_str_list(row["tags_json"]),
                    vlmCaption=str(row["vlm_caption"] or ""),
                    vlmCaptionSource=str(row["vlm_caption_source"] or "none"),
                    thumbUrl=f"/api/v1/games/{game_id}/assets/{aid}/thumb",
                    fileUrl=f"/api/v1/games/{game_id}/assets/{aid}/file",
                )
            )

    entities_out: list[ResolvedEntityReference] = []
    if extracted.entity_ids:
        placeholders = ", ".join("?" for _ in extracted.entity_ids)
        rows = conn.execute(
            f"""
            SELECT e.id, e.type, e.name, e.faction, e.summary,
                   ca.id AS verified_cover_id
            FROM entities e
            LEFT JOIN assets ca ON ca.id = e.cover_asset_id
            WHERE e.id IN ({placeholders})
            """,
            extracted.entity_ids,
        ).fetchall()
        by_id = {str(r["id"]): r for r in rows}
        for eid in extracted.entity_ids:
            row = by_id.get(eid)
            uri = build_ref_uri("entity", eid)
            if row is None:
                missing.append(uri)
                continue
            cover_id = row["verified_cover_id"]
            entities_out.append(
                ResolvedEntityReference(
                    uri=uri,
                    entityId=eid,
                    type=str(row["type"]),
                    name=str(row["name"]),
                    faction=str(row["faction"] or ""),
                    summary=str(row["summary"] or ""),
                    coverThumbUrl=(
                        f"/api/v1/games/{game_id}/assets/{cover_id}/thumb"
                        if cover_id
                        else None
                    ),
                )
            )

    documents_out: list[ResolvedDocumentReference] = []
    if extracted.document_ids:
        placeholders = ", ".join("?" for _ in extracted.document_ids)
        rows = conn.execute(
            f"""
            SELECT id, title, category, folder_path, chunk_count
            FROM documents
            WHERE id IN ({placeholders})
            """,
            extracted.document_ids,
        ).fetchall()
        by_id = {str(r["id"]): r for r in rows}
        for did in extracted.document_ids:
            row = by_id.get(did)
            uri = build_ref_uri("document", did)
            if row is None:
                missing.append(uri)
                continue
            documents_out.append(
                ResolvedDocumentReference(
                    uri=uri,
                    documentId=did,
                    title=str(row["title"]),
                    category=str(row["category"]),
                    folderPath=str(row["folder_path"] or ""),
                    chunkCount=int(row["chunk_count"]),
                )
            )

    # Also capture any explicitly supplied URIs that didn't match valid gamelore:// syntax.
    if uris:
        valid_set = set(extracted.uris)
        for raw_u in uris:
            cleaned = raw_u.strip()
            if not cleaned:
                continue
            if not _GAMELORE_URI_RE.fullmatch(cleaned) and cleaned not in valid_set:
                if cleaned not in missing:
                    missing.append(cleaned)

    return ReferenceResolveResponse(
        gameId=game_id,
        uris=extracted.uris,
        assets=assets_out,
        entities=entities_out,
        documents=documents_out,
        missingUris=missing,
    )
