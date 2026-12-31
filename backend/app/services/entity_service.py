"""Per-game structured entities and entity relations service."""

from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Any

from app.db.game_context import GameContext, GameContextManager, validate_game_id
from app.db.global_db import GlobalDatabase
from app.db.sqlite_utils import utc_now_iso
from app.errors import BadRequestError, ConflictError, NotFoundError
from app.schemas.entities import (
    ENTITY_TYPES,
    UUID_LOWER_RE,
    EntityBatchUpsertItemResult,
    EntityBatchUpsertRequest,
    EntityBatchUpsertResponse,
    EntityBoundAssetItem,
    EntityCreateRequest,
    EntityDetailResponse,
    EntityListItemResponse,
    EntityListResponse,
    EntityRelationDetailItem,
    EntityRelationResponse,
    EntitySortBy,
    EntitySummaryResponse,
    EntityType,
    EntityUpdateRequest,
    RelationBatchUpsertItemResult,
    RelationBatchUpsertRequest,
    RelationBatchUpsertResponse,
    RelationCreateRequest,
    RelationListResponse,
    _normalize_aliases,
    _normalize_extra,
)
from app.schemas.games import DeleteResultResponse
from app.services.asset_vector_service import AssetVectorService
from app.services.folder_utils import (
    build_folder_filter_sql,
    build_folder_tree,
    collect_folder_counts,
    normalize_folder_path,
)
from app.services.reference_protocol import build_ref_uri


def validate_entity_id(entity_id: str) -> str:
    """Validate canonical lowercase UUID format for an entityId."""
    if not isinstance(entity_id, str) or not UUID_LOWER_RE.fullmatch(entity_id):
        raise BadRequestError(
            "非法的 entityId 格式，必须为标准小写 UUID",
            code="INVALID_ENTITY_ID",
            details={"entityId": entity_id},
        )
    return entity_id


def validate_relation_id(relation_id: str) -> str:
    """Validate canonical lowercase UUID format for a relationId."""
    if not isinstance(relation_id, str) or not UUID_LOWER_RE.fullmatch(relation_id):
        raise BadRequestError(
            "非法的 relationId 格式，必须为标准小写 UUID",
            code="INVALID_RELATION_ID",
            details={"relationId": relation_id},
        )
    return relation_id


def _build_asset_thumb_url(game_id: str, asset_id: str | None) -> str | None:
    if not asset_id:
        return None
    return f"/api/v1/games/{game_id}/assets/{asset_id}/thumb"


def _build_asset_file_url(game_id: str, asset_id: str) -> str:
    return f"/api/v1/games/{game_id}/assets/{asset_id}/file"


def _parse_json_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item) for item in parsed if isinstance(item, str) and item.strip()]


def _parse_json_dict(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


class EntityService:
    """CRUD and relation management strictly isolated to each game's knowledge.db."""

    def __init__(
        self,
        *,
        global_db: GlobalDatabase,
        context_manager: GameContextManager,
        vector_service: AssetVectorService | None = None,
    ) -> None:
        self._global_db = global_db
        self._context_manager = context_manager
        self._vector_service = vector_service

    async def _resolve_game_context(self, game_id: str) -> tuple[str, GameContext]:
        safe_id = validate_game_id(game_id)
        record = await self._global_db.get_game(safe_id)
        if record is None:
            raise NotFoundError(
                f"未找到游戏项目：{safe_id}",
                code="GAME_NOT_FOUND",
                details={"gameId": safe_id},
            )
        ctx = await self._context_manager.get_context(safe_id)
        return safe_id, ctx

    async def list_entities(
        self,
        game_id: str,
        *,
        entity_type: EntityType | None = None,
        q: str | None = None,
        faction: str | None = None,
        folder_path: str | None = None,
        recursive: bool = True,
        sort: EntitySortBy = "updated_desc",
        page: int = 1,
        page_size: int = 50,
    ) -> EntityListResponse:
        """List entities for a single game with filtering, folder hierarchy, and pagination."""
        safe_game_id, ctx = await self._resolve_game_context(game_id)
        cleaned_q = q.strip().casefold() if q and q.strip() else None
        cleaned_faction = faction.strip() if faction and faction.strip() else None
        normalized_folder: str | None = None
        if folder_path is not None:
            try:
                normalized_folder = normalize_folder_path(folder_path)
            except ValueError as exc:
                raise BadRequestError(str(exc), code="INVALID_FOLDER_PATH") from exc

        return await ctx.run_read(
            lambda conn: self._list_entities_sync(
                conn,
                game_id=safe_game_id,
                entity_type=entity_type,
                query_lower=cleaned_q,
                faction=cleaned_faction,
                folder_path=normalized_folder,
                recursive=recursive,
                sort=sort,
                page=page,
                page_size=page_size,
            )
        )

    async def create_entity(
        self,
        game_id: str,
        payload: EntityCreateRequest,
    ) -> EntityDetailResponse:
        """Create a new structured entity inside the specified game's knowledge.db."""
        safe_game_id, ctx = await self._resolve_game_context(game_id)
        entity_id = str(uuid.uuid4())
        now = utc_now_iso()

        def _insert(conn: sqlite3.Connection) -> EntityDetailResponse:
            if payload.coverAssetId is not None:
                self._ensure_asset_exists_sync(conn, payload.coverAssetId)

            conn.execute(
                """
                INSERT INTO entities (
                    id, type, name, folder_path, aliases_json, faction, summary,
                    personality_speech, visual_anchor, extra_json,
                    cover_asset_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entity_id,
                    payload.type,
                    payload.name,
                    payload.folderPath,
                    json.dumps(payload.aliases, ensure_ascii=False),
                    payload.faction,
                    payload.summary,
                    payload.personalitySpeech,
                    payload.visualAnchor,
                    json.dumps(payload.extra, ensure_ascii=False),
                    payload.coverAssetId,
                    now,
                    now,
                ),
            )
            return self._get_entity_detail_sync(
                conn,
                game_id=safe_game_id,
                entity_id=entity_id,
            )

        return await ctx.run_write(_insert)

    async def batch_upsert_entities(
        self,
        game_id: str,
        payload: EntityBatchUpsertRequest,
    ) -> EntityBatchUpsertResponse:
        """Atomically upsert up to 500 entities inside a single game's knowledge.db."""
        safe_game_id, ctx = await self._resolve_game_context(game_id)
        now = utc_now_iso()

        def _batch_upsert(
            conn: sqlite3.Connection,
        ) -> tuple[EntityBatchUpsertResponse, list[str]]:
            cover_ids = list(
                dict.fromkeys(
                    item.coverAssetId for item in payload.items if item.coverAssetId is not None
                )
            )
            if cover_ids:
                placeholders = ", ".join("?" for _ in cover_ids)
                found_rows = conn.execute(
                    f"SELECT id FROM assets WHERE id IN ({placeholders})",
                    cover_ids,
                ).fetchall()
                found_covers = {str(r["id"]) for r in found_rows}
                missing_covers = [cid for cid in cover_ids if cid not in found_covers]
                if missing_covers:
                    raise NotFoundError(
                        f"未找到指定的封面素材：{missing_covers[0]}",
                        code="ASSET_NOT_FOUND",
                        details={"missingAssetIds": missing_covers},
                    )

            existing_rows = conn.execute(
                """
                SELECT
                    id, type, name, folder_path, aliases_json, faction, summary,
                    personality_speech, visual_anchor, extra_json,
                    cover_asset_id, created_at, updated_at
                FROM entities
                """
            ).fetchall()

            by_id: dict[str, dict[str, Any]] = {}
            by_key: dict[tuple[str, str], str] = {}
            for row in existing_rows:
                eid = str(row["id"])
                state = {
                    "id": eid,
                    "type": str(row["type"]),
                    "name": str(row["name"]),
                    "folder_path": str(row["folder_path"] or ""),
                    "aliases": _parse_json_list(row["aliases_json"]),
                    "faction": str(row["faction"] or ""),
                    "summary": str(row["summary"] or ""),
                    "personality_speech": str(row["personality_speech"] or ""),
                    "visual_anchor": str(row["visual_anchor"] or ""),
                    "extra": _parse_json_dict(row["extra_json"]),
                    "cover_asset_id": row["cover_asset_id"],
                    "created_at": str(row["created_at"]),
                    "updated_at": str(row["updated_at"]),
                }
                by_id[eid] = state
                key = (state["type"], state["name"].casefold())
                if key not in by_key:
                    by_key[key] = eid

            outcomes: list[tuple[int, str, str]] = []
            created_count = 0
            updated_count = 0
            unchanged_count = 0
            vector_refresh_entity_ids: list[str] = []

            for idx, item in enumerate(payload.items):
                fields_set = item.model_fields_set
                lookup_key = (item.type, item.name.casefold())

                target_id: str | None = None
                if item.id is not None and item.id in by_id:
                    target_id = item.id
                elif lookup_key in by_key:
                    target_id = by_key[lookup_key]

                if target_id is None:
                    new_id = item.id or str(uuid.uuid4())
                    conn.execute(
                        """
                        INSERT INTO entities (
                            id, type, name, folder_path, aliases_json, faction, summary,
                            personality_speech, visual_anchor, extra_json,
                            cover_asset_id, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            new_id,
                            item.type,
                            item.name,
                            item.folderPath,
                            json.dumps(item.aliases, ensure_ascii=False),
                            item.faction,
                            item.summary,
                            item.personalitySpeech,
                            item.visualAnchor,
                            json.dumps(item.extra, ensure_ascii=False),
                            item.coverAssetId,
                            now,
                            now,
                        ),
                    )
                    by_id[new_id] = {
                        "id": new_id,
                        "type": item.type,
                        "name": item.name,
                        "folder_path": item.folderPath,
                        "aliases": list(item.aliases),
                        "faction": item.faction,
                        "summary": item.summary,
                        "personality_speech": item.personalitySpeech,
                        "visual_anchor": item.visualAnchor,
                        "extra": dict(item.extra),
                        "cover_asset_id": item.coverAssetId,
                        "created_at": now,
                        "updated_at": now,
                    }
                    by_key[lookup_key] = new_id
                    created_count += 1
                    outcomes.append((idx, "created", new_id))
                    continue

                cur = by_id[target_id]
                old_key = (cur["type"], cur["name"].casefold())
                next_type = item.type if "type" in fields_set else cur["type"]
                next_name = item.name if "name" in fields_set else cur["name"]
                next_folder = (
                    item.folderPath if "folderPath" in fields_set else cur["folder_path"]
                )
                if "aliases" in fields_set:
                    if payload.mergeAliases:
                        try:
                            next_aliases = _normalize_aliases([*cur["aliases"], *item.aliases])
                        except ValueError as exc:
                            raise BadRequestError(
                                f"第 {idx + 1} 项实体合并别名失败：{exc}",
                                code="INVALID_ALIASES",
                                details={"index": idx, "entityId": target_id},
                            ) from exc
                    else:
                        next_aliases = list(item.aliases)
                else:
                    next_aliases = list(cur["aliases"])

                next_faction = item.faction if "faction" in fields_set else cur["faction"]
                next_summary = item.summary if "summary" in fields_set else cur["summary"]
                next_personality = (
                    item.personalitySpeech
                    if "personalitySpeech" in fields_set
                    else cur["personality_speech"]
                )
                next_visual = (
                    item.visualAnchor
                    if "visualAnchor" in fields_set
                    else cur["visual_anchor"]
                )
                if "extra" in fields_set:
                    if payload.mergeExtra:
                        try:
                            next_extra = _normalize_extra({**cur["extra"], **item.extra})
                        except ValueError as exc:
                            raise BadRequestError(
                                f"第 {idx + 1} 项实体合并扩展属性失败：{exc}",
                                code="INVALID_EXTRA",
                                details={"index": idx, "entityId": target_id},
                            ) from exc
                    else:
                        next_extra = dict(item.extra)
                else:
                    next_extra = dict(cur["extra"])

                next_cover = (
                    item.coverAssetId if "coverAssetId" in fields_set else cur["cover_asset_id"]
                )

                changed = any(
                    [
                        next_type != cur["type"],
                        next_name != cur["name"],
                        next_folder != cur["folder_path"],
                        next_aliases != cur["aliases"],
                        next_faction != cur["faction"],
                        next_summary != cur["summary"],
                        next_personality != cur["personality_speech"],
                        next_visual != cur["visual_anchor"],
                        next_extra != cur["extra"],
                        next_cover != cur["cover_asset_id"],
                    ]
                )
                if not changed:
                    unchanged_count += 1
                    outcomes.append((idx, "unchanged", target_id))
                    continue

                if next_name != cur["name"] or next_aliases != cur["aliases"]:
                    vector_refresh_entity_ids.append(target_id)

                conn.execute(
                    """
                    UPDATE entities
                    SET type = ?,
                        name = ?,
                        folder_path = ?,
                        aliases_json = ?,
                        faction = ?,
                        summary = ?,
                        personality_speech = ?,
                        visual_anchor = ?,
                        extra_json = ?,
                        cover_asset_id = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        next_type,
                        next_name,
                        next_folder,
                        json.dumps(next_aliases, ensure_ascii=False),
                        next_faction,
                        next_summary,
                        next_personality,
                        next_visual,
                        json.dumps(next_extra, ensure_ascii=False),
                        next_cover,
                        now,
                        target_id,
                    ),
                )
                cur.update(
                    {
                        "type": next_type,
                        "name": next_name,
                        "folder_path": next_folder,
                        "aliases": next_aliases,
                        "faction": next_faction,
                        "summary": next_summary,
                        "personality_speech": next_personality,
                        "visual_anchor": next_visual,
                        "extra": next_extra,
                        "cover_asset_id": next_cover,
                        "updated_at": now,
                    }
                )
                new_key = (next_type, next_name.casefold())
                if old_key != new_key and by_key.get(old_key) == target_id:
                    by_key.pop(old_key, None)
                by_key[new_key] = target_id
                updated_count += 1
                outcomes.append((idx, "updated", target_id))

            asset_counts, fallback_covers = self._collect_asset_stats_sync(conn)
            relation_counts = self._collect_relation_counts_sync(conn)

            touched_ids = list(dict.fromkeys(eid for _, _, eid in outcomes))
            explicit_cover_ids = list(
                dict.fromkeys(
                    str(by_id[eid]["cover_asset_id"])
                    for eid in touched_ids
                    if by_id[eid]["cover_asset_id"]
                )
            )
            verified_covers: set[str] = set()
            if explicit_cover_ids:
                placeholders = ", ".join("?" for _ in explicit_cover_ids)
                vrows = conn.execute(
                    f"SELECT id FROM assets WHERE id IN ({placeholders})",
                    explicit_cover_ids,
                ).fetchall()
                verified_covers = {str(r["id"]) for r in vrows}

            result_items: list[EntityBatchUpsertItemResult] = []
            for idx, action, eid in outcomes:
                st = by_id[eid]
                explicit_cover = st["cover_asset_id"]
                effective_cover = (
                    explicit_cover
                    if explicit_cover and explicit_cover in verified_covers
                    else fallback_covers.get(eid)
                )
                result_items.append(
                    EntityBatchUpsertItemResult(
                        index=idx,
                        action=action,  # type: ignore[arg-type]
                        entity=EntityListItemResponse(
                            id=eid,
                            type=st["type"],
                            name=st["name"],
                            folderPath=st["folder_path"],
                            aliases=st["aliases"],
                            faction=st["faction"],
                            summary=st["summary"],
                            personalitySpeech=st["personality_speech"],
                            visualAnchor=st["visual_anchor"],
                            extra=st["extra"],
                            coverAssetId=explicit_cover,
                            effectiveCoverAssetId=effective_cover,
                            coverThumbUrl=_build_asset_thumb_url(safe_game_id, effective_cover),
                            assetCount=asset_counts.get(eid, 0),
                            relationCount=relation_counts.get(eid, 0),
                            refUri=build_ref_uri("entity", eid),
                            createdAt=st["created_at"],
                            updatedAt=st["updated_at"],
                        ),
                    )
                )

            bound_asset_ids: list[str] = []
            if vector_refresh_entity_ids:
                uniq_ref = list(dict.fromkeys(vector_refresh_entity_ids))
                placeholders = ", ".join("?" for _ in uniq_ref)
                brows = conn.execute(
                    f"""
                    SELECT DISTINCT asset_id
                    FROM asset_entities
                    WHERE entity_id IN ({placeholders})
                    """,
                    uniq_ref,
                ).fetchall()
                bound_asset_ids = [str(r["asset_id"]) for r in brows]

            return (
                EntityBatchUpsertResponse(
                    items=result_items,
                    totalCount=len(result_items),
                    createdCount=created_count,
                    updatedCount=updated_count,
                    unchangedCount=unchanged_count,
                ),
                bound_asset_ids,
            )

        response, bound_asset_ids = await ctx.run_write(_batch_upsert)
        if bound_asset_ids and self._vector_service is not None:
            await self._vector_service.sync_assets(safe_game_id, bound_asset_ids, strict=False)
        if response.createdCount + response.updatedCount > 0:
            await ctx.checkpoint_wal()
        return response

    async def get_entity(
        self,
        game_id: str,
        entity_id: str,
    ) -> EntityDetailResponse:
        """Fetch full entity card along with directed relations and bound visual assets."""
        safe_game_id, ctx = await self._resolve_game_context(game_id)
        safe_entity_id = validate_entity_id(entity_id)

        return await ctx.run_read(
            lambda conn: self._get_entity_detail_sync(
                conn,
                game_id=safe_game_id,
                entity_id=safe_entity_id,
            )
        )

    async def get_entities_detail(
        self,
        game_id: str,
        *,
        entity_ids: list[str] | None = None,
        entity_type: EntityType | None = None,
        limit: int = 20,
    ) -> tuple[list[EntityDetailResponse], int, list[str]]:
        """Batch-load full entity details strictly within one game's knowledge.db.

        Returns `(items, total_matched, missing_entity_ids)`.
        - When `entity_ids` is provided, preserves caller order, reports IDs absent from
          this game in `missing_entity_ids` without cross-game leakage, and applies optional
          `entity_type` filtering.
        - When `entity_ids` is `None`, lists entities ordered by recency/name with optional
          `entity_type` filtering up to `limit`.
        """
        safe_game_id, ctx = await self._resolve_game_context(game_id)
        capped_limit = max(1, min(limit, 100))

        deduped_ids: list[str] | None = None
        if entity_ids is not None:
            deduped_ids = []
            seen: set[str] = set()
            for raw_id in entity_ids:
                safe_eid = validate_entity_id(raw_id.strip() if isinstance(raw_id, str) else raw_id)
                if safe_eid not in seen:
                    seen.add(safe_eid)
                    deduped_ids.append(safe_eid)
            if not deduped_ids:
                return [], 0, []

        def _load_batch(
            conn: sqlite3.Connection,
        ) -> tuple[list[EntityDetailResponse], int, list[str]]:
            if deduped_ids is not None:
                placeholders = ", ".join("?" for _ in deduped_ids)
                existing_rows = conn.execute(
                    f"SELECT id, type FROM entities WHERE id IN ({placeholders})",
                    deduped_ids,
                ).fetchall()
                existing_types = {str(r["id"]): str(r["type"]) for r in existing_rows}

                missing_ids = [eid for eid in deduped_ids if eid not in existing_types]
                matched_ids = [
                    eid
                    for eid in deduped_ids
                    if eid in existing_types
                    and (entity_type is None or existing_types[eid] == entity_type)
                ]
                selected_ids = matched_ids[:capped_limit]
                details = [
                    self._get_entity_detail_sync(conn, game_id=safe_game_id, entity_id=eid)
                    for eid in selected_ids
                ]
                return details, len(matched_ids), missing_ids

            if entity_type is not None:
                rows = conn.execute(
                    """
                    SELECT id
                    FROM entities
                    WHERE type = ?
                    ORDER BY updated_at DESC, name COLLATE NOCASE ASC
                    """,
                    (entity_type,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT id
                    FROM entities
                    ORDER BY updated_at DESC, name COLLATE NOCASE ASC
                    """
                ).fetchall()

            all_ids = [str(r["id"]) for r in rows]
            selected_ids = all_ids[:capped_limit]
            details = [
                self._get_entity_detail_sync(conn, game_id=safe_game_id, entity_id=eid)
                for eid in selected_ids
            ]
            return details, len(all_ids), []

        return await ctx.run_read(_load_batch)

    async def update_entity(
        self,
        game_id: str,
        entity_id: str,
        payload: EntityUpdateRequest,
    ) -> EntityDetailResponse:
        """Partially update an entity in the specified game's knowledge.db."""
        safe_game_id, ctx = await self._resolve_game_context(game_id)
        safe_entity_id = validate_entity_id(entity_id)

        def _update(conn: sqlite3.Connection) -> EntityDetailResponse:
            existing = conn.execute(
                "SELECT id FROM entities WHERE id = ?",
                (safe_entity_id,),
            ).fetchone()
            if existing is None:
                raise NotFoundError(
                    f"未找到实体：{safe_entity_id}",
                    code="ENTITY_NOT_FOUND",
                    details={"gameId": safe_game_id, "entityId": safe_entity_id},
                )

            fields_set = payload.model_fields_set
            assignments: list[str] = []
            params: list[Any] = []

            if "type" in fields_set and payload.type is not None:
                assignments.append("type = ?")
                params.append(payload.type)
            if "name" in fields_set and payload.name is not None:
                assignments.append("name = ?")
                params.append(payload.name)
            if "folderPath" in fields_set and payload.folderPath is not None:
                assignments.append("folder_path = ?")
                params.append(payload.folderPath)
            if "aliases" in fields_set and payload.aliases is not None:
                assignments.append("aliases_json = ?")
                params.append(json.dumps(payload.aliases, ensure_ascii=False))
            if "faction" in fields_set and payload.faction is not None:
                assignments.append("faction = ?")
                params.append(payload.faction)
            if "summary" in fields_set and payload.summary is not None:
                assignments.append("summary = ?")
                params.append(payload.summary)
            if "personalitySpeech" in fields_set and payload.personalitySpeech is not None:
                assignments.append("personality_speech = ?")
                params.append(payload.personalitySpeech)
            if "visualAnchor" in fields_set and payload.visualAnchor is not None:
                assignments.append("visual_anchor = ?")
                params.append(payload.visualAnchor)
            if "extra" in fields_set and payload.extra is not None:
                assignments.append("extra_json = ?")
                params.append(json.dumps(payload.extra, ensure_ascii=False))
            if "coverAssetId" in fields_set:
                if payload.coverAssetId is not None:
                    self._ensure_asset_exists_sync(conn, payload.coverAssetId)
                assignments.append("cover_asset_id = ?")
                params.append(payload.coverAssetId)

            if assignments:
                assignments.append("updated_at = ?")
                params.append(utc_now_iso())
                params.append(safe_entity_id)
                conn.execute(
                    f"UPDATE entities SET {', '.join(assignments)} WHERE id = ?",
                    params,
                )

            return self._get_entity_detail_sync(
                conn,
                game_id=safe_game_id,
                entity_id=safe_entity_id,
            )

        should_refresh_assets = bool({"name", "aliases"} & payload.model_fields_set)
        detail = await ctx.run_write(_update)
        if should_refresh_assets and self._vector_service is not None and detail.assets:
            bound_ids = list(dict.fromkeys(a.assetId for a in detail.assets))
            await self._vector_service.sync_assets(safe_game_id, bound_ids, strict=False)
        return detail

    async def delete_entity(
        self,
        game_id: str,
        entity_id: str,
    ) -> DeleteResultResponse:
        """Delete an entity (cascading its relations and asset_entities bindings)."""
        safe_game_id, ctx = await self._resolve_game_context(game_id)
        safe_entity_id = validate_entity_id(entity_id)

        def _delete(conn: sqlite3.Connection) -> tuple[DeleteResultResponse, list[str]]:
            bound_rows = conn.execute(
                "SELECT DISTINCT asset_id FROM asset_entities WHERE entity_id = ?",
                (safe_entity_id,),
            ).fetchall()
            bound_asset_ids = [str(r["asset_id"]) for r in bound_rows]
            cursor = conn.execute(
                "DELETE FROM entities WHERE id = ?",
                (safe_entity_id,),
            )
            if cursor.rowcount == 0:
                raise NotFoundError(
                    f"未找到实体：{safe_entity_id}",
                    code="ENTITY_NOT_FOUND",
                    details={"gameId": safe_game_id, "entityId": safe_entity_id},
                )
            return DeleteResultResponse(deleted=True, id=safe_entity_id), bound_asset_ids

        result, bound_asset_ids = await ctx.run_write(_delete)
        if bound_asset_ids and self._vector_service is not None:
            await self._vector_service.sync_assets(safe_game_id, bound_asset_ids, strict=False)
        return result

    async def list_relations(
        self,
        game_id: str,
        *,
        entity_id: str | None = None,
        source_entity_id: str | None = None,
        target_entity_id: str | None = None,
        relation_type: str | None = None,
        stage: str | None = None,
        q: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> RelationListResponse:
        """List directed entity relations inside a single game with filtering and pagination."""
        safe_game_id, ctx = await self._resolve_game_context(game_id)
        safe_entity_id = (
            validate_entity_id(entity_id.strip()) if entity_id and entity_id.strip() else None
        )
        safe_source_id = (
            validate_entity_id(source_entity_id.strip())
            if source_entity_id and source_entity_id.strip()
            else None
        )
        safe_target_id = (
            validate_entity_id(target_entity_id.strip())
            if target_entity_id and target_entity_id.strip()
            else None
        )
        rel_type_lower = (
            relation_type.strip().casefold() if relation_type and relation_type.strip() else None
        )
        stage_lower = stage.strip().casefold() if stage and stage.strip() else None
        q_lower = q.strip().casefold() if q and q.strip() else None

        def _query(conn: sqlite3.Connection) -> RelationListResponse:
            total_all = int(
                conn.execute("SELECT COUNT(*) FROM entity_relations").fetchone()[0]
            )
            type_rows = conn.execute(
                """
                SELECT DISTINCT relation_type
                FROM entity_relations
                WHERE TRIM(relation_type) != ''
                """
            ).fetchall()
            relation_types = sorted(
                {
                    str(r["relation_type"]).strip()
                    for r in type_rows
                    if str(r["relation_type"]).strip()
                },
                key=str.casefold,
            )

            clauses: list[str] = []
            params: list[Any] = []
            if safe_entity_id is not None:
                clauses.append("(r.source_entity_id = ? OR r.target_entity_id = ?)")
                params.extend([safe_entity_id, safe_entity_id])
            if safe_source_id is not None:
                clauses.append("r.source_entity_id = ?")
                params.append(safe_source_id)
            if safe_target_id is not None:
                clauses.append("r.target_entity_id = ?")
                params.append(safe_target_id)

            where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            rows = conn.execute(
                f"""
                SELECT
                    r.id, r.source_entity_id, r.target_entity_id,
                    r.relation_type, r.description, r.stage, r.created_at,
                    se.name AS source_name, se.aliases_json AS source_aliases_json,
                    te.name AS target_name, te.aliases_json AS target_aliases_json
                FROM entity_relations r
                INNER JOIN entities se ON se.id = r.source_entity_id
                INNER JOIN entities te ON te.id = r.target_entity_id
                {where_sql}
                ORDER BY r.created_at DESC, r.id ASC
                """,
                params,
            ).fetchall()

            filtered_rows: list[sqlite3.Row] = []
            for row in rows:
                row_rel_type = str(row["relation_type"] or "")
                row_stage = str(row["stage"] or "")
                if rel_type_lower is not None and row_rel_type.strip().casefold() != rel_type_lower:
                    continue
                if stage_lower is not None and row_stage.strip().casefold() != stage_lower:
                    continue
                if q_lower is not None:
                    haystacks = [
                        row_rel_type,
                        str(row["description"] or ""),
                        row_stage,
                        str(row["source_name"] or ""),
                        str(row["target_name"] or ""),
                        *_parse_json_list(row["source_aliases_json"]),
                        *_parse_json_list(row["target_aliases_json"]),
                    ]
                    if not any(q_lower in text.casefold() for text in haystacks if text):
                        continue
                filtered_rows.append(row)

            total = len(filtered_rows)
            start = (page - 1) * page_size
            page_rows = filtered_rows[start : start + page_size]

            involved_ids: list[str] = []
            for r in page_rows:
                involved_ids.append(str(r["source_entity_id"]))
                involved_ids.append(str(r["target_entity_id"]))
            summaries = self._load_entity_summaries_sync(
                conn,
                game_id=safe_game_id,
                entity_ids=involved_ids,
            )

            items: list[EntityRelationResponse] = []
            for r in page_rows:
                src_id = str(r["source_entity_id"])
                dst_id = str(r["target_entity_id"])
                src_sum = summaries.get(src_id)
                dst_sum = summaries.get(dst_id)
                if src_sum is None or dst_sum is None:
                    continue
                items.append(
                    EntityRelationResponse(
                        id=str(r["id"]),
                        sourceEntityId=src_id,
                        targetEntityId=dst_id,
                        relationType=str(r["relation_type"]),
                        description=str(r["description"]),
                        stage=str(r["stage"]),
                        createdAt=str(r["created_at"]),
                        sourceEntity=src_sum,
                        targetEntity=dst_sum,
                    )
                )

            return RelationListResponse(
                items=items,
                total=total,
                totalAll=total_all,
                page=page,
                pageSize=page_size,
                relationTypes=relation_types,
            )

        return await ctx.run_read(_query)

    async def batch_upsert_relations(
        self,
        game_id: str,
        payload: RelationBatchUpsertRequest,
    ) -> RelationBatchUpsertResponse:
        """Atomically upsert up to 500 directed relations inside a single game."""
        safe_game_id, ctx = await self._resolve_game_context(game_id)
        now = utc_now_iso()

        def _batch_upsert(conn: sqlite3.Connection) -> RelationBatchUpsertResponse:
            entity_rows = conn.execute("SELECT id, type, name FROM entities").fetchall()
            entities_by_id = {str(r["id"]): (str(r["type"]), str(r["name"])) for r in entity_rows}
            entities_by_type_name: dict[tuple[str, str], str] = {}
            entities_by_name: dict[str, list[str]] = {}
            for r in entity_rows:
                eid = str(r["id"])
                etype = str(r["type"])
                ename_key = str(r["name"]).strip().casefold()
                entities_by_type_name.setdefault((etype, ename_key), eid)
                entities_by_name.setdefault(ename_key, []).append(eid)

            def _resolve_endpoint(
                *,
                entity_id: str | None,
                name: str | None,
                entity_type: EntityType | None,
                role_label: str,
            ) -> str:
                if entity_id is not None:
                    if entity_id not in entities_by_id:
                        raise NotFoundError(
                            f"{role_label}实体在当前游戏中不存在：{entity_id}",
                            code="ENTITY_NOT_FOUND",
                            details={"entityId": entity_id},
                        )
                    return entity_id
                assert name is not None
                key = name.strip().casefold()
                if entity_type is not None:
                    matched = entities_by_type_name.get((entity_type, key))
                    if matched is None:
                        raise NotFoundError(
                            f"未找到{role_label}实体（type={entity_type}, name={name}）",
                            code="ENTITY_NOT_FOUND",
                            details={"type": entity_type, "name": name},
                        )
                    return matched
                matches = entities_by_name.get(key, [])
                if not matches:
                    raise NotFoundError(
                        f"未找到{role_label}实体：{name}",
                        code="ENTITY_NOT_FOUND",
                        details={"name": name},
                    )
                if len(matches) > 1:
                    raise ConflictError(
                        (
                            f"{role_label}实体名称「{name}」存在多条同名记录，"
                            "请指定实体类型或 entityId"
                        ),
                        code="AMBIGUOUS_ENTITY_NAME",
                        details={"name": name, "matchedEntityIds": matches},
                    )
                return matches[0]

            existing_rel_rows = conn.execute(
                """
                SELECT id, source_entity_id, target_entity_id,
                       relation_type, description, stage, created_at
                FROM entity_relations
                """
            ).fetchall()
            rel_by_key: dict[tuple[str, str, str, str], dict[str, Any]] = {}
            for r in existing_rel_rows:
                k = (
                    str(r["source_entity_id"]),
                    str(r["target_entity_id"]),
                    str(r["relation_type"]).strip().casefold(),
                    str(r["stage"]).strip().casefold(),
                )
                rel_by_key[k] = {
                    "id": str(r["id"]),
                    "source_entity_id": str(r["source_entity_id"]),
                    "target_entity_id": str(r["target_entity_id"]),
                    "relation_type": str(r["relation_type"]),
                    "description": str(r["description"]),
                    "stage": str(r["stage"]),
                    "created_at": str(r["created_at"]),
                }

            raw_outcomes: list[tuple[int, str, dict[str, Any] | None, str | None, str | None]] = []
            created_count = 0
            updated_count = 0
            unchanged_count = 0
            failed_count = 0

            for idx, item in enumerate(payload.items):
                try:
                    src_id = _resolve_endpoint(
                        entity_id=item.sourceEntityId,
                        name=item.sourceName,
                        entity_type=item.sourceType,
                        role_label="源",
                    )
                    dst_id = _resolve_endpoint(
                        entity_id=item.targetEntityId,
                        name=item.targetName,
                        entity_type=item.targetType,
                        role_label="目标",
                    )
                    if src_id == dst_id:
                        raise BadRequestError(
                            "实体不能与自身建立关系",
                            code="SELF_RELATION_NOT_ALLOWED",
                            details={"entityId": src_id},
                        )
                except (BadRequestError, NotFoundError, ConflictError) as exc:
                    if not payload.skipInvalid:
                        raise
                    failed_count += 1
                    raw_outcomes.append((idx, "failed", None, exc.message, exc.code))
                    continue

                rel_key = (
                    src_id,
                    dst_id,
                    item.relationType.strip().casefold(),
                    item.stage.strip().casefold(),
                )
                existing_rel = rel_by_key.get(rel_key)
                if existing_rel is None:
                    rel_id = str(uuid.uuid4())
                    conn.execute(
                        """
                        INSERT INTO entity_relations (
                            id, source_entity_id, target_entity_id,
                            relation_type, description, stage, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            rel_id,
                            src_id,
                            dst_id,
                            item.relationType,
                            item.description,
                            item.stage,
                            now,
                        ),
                    )
                    rec = {
                        "id": rel_id,
                        "source_entity_id": src_id,
                        "target_entity_id": dst_id,
                        "relation_type": item.relationType,
                        "description": item.description,
                        "stage": item.stage,
                        "created_at": now,
                    }
                    rel_by_key[rel_key] = rec
                    created_count += 1
                    raw_outcomes.append((idx, "created", dict(rec), None, None))
                else:
                    should_update_desc = (
                        "description" in item.model_fields_set
                        and item.description != existing_rel["description"]
                    )
                    if should_update_desc:
                        conn.execute(
                            "UPDATE entity_relations SET description = ? WHERE id = ?",
                            (item.description, existing_rel["id"]),
                        )
                        existing_rel["description"] = item.description
                        updated_count += 1
                        raw_outcomes.append((idx, "updated", dict(existing_rel), None, None))
                    else:
                        unchanged_count += 1
                        raw_outcomes.append((idx, "unchanged", dict(existing_rel), None, None))

            involved_ids: list[str] = []
            for _, _, rec, _, _ in raw_outcomes:
                if rec is not None:
                    involved_ids.append(rec["source_entity_id"])
                    involved_ids.append(rec["target_entity_id"])
            summaries = self._load_entity_summaries_sync(
                conn,
                game_id=safe_game_id,
                entity_ids=involved_ids,
            )

            items_out: list[RelationBatchUpsertItemResult] = []
            for idx, action, rec, err_msg, err_code in raw_outcomes:
                if rec is None:
                    items_out.append(
                        RelationBatchUpsertItemResult(
                            index=idx,
                            action="failed",
                            relation=None,
                            error=err_msg,
                            errorCode=err_code,
                        )
                    )
                else:
                    items_out.append(
                        RelationBatchUpsertItemResult(
                            index=idx,
                            action=action,  # type: ignore[arg-type]
                            relation=EntityRelationResponse(
                                id=rec["id"],
                                sourceEntityId=rec["source_entity_id"],
                                targetEntityId=rec["target_entity_id"],
                                relationType=rec["relation_type"],
                                description=rec["description"],
                                stage=rec["stage"],
                                createdAt=rec["created_at"],
                                sourceEntity=summaries[rec["source_entity_id"]],
                                targetEntity=summaries[rec["target_entity_id"]],
                            ),
                        )
                    )

            return RelationBatchUpsertResponse(
                items=items_out,
                totalCount=len(items_out),
                createdCount=created_count,
                updatedCount=updated_count,
                unchangedCount=unchanged_count,
                failedCount=failed_count,
            )

        response = await ctx.run_write(_batch_upsert)
        if response.createdCount + response.updatedCount > 0:
            await ctx.checkpoint_wal()
        return response

    async def create_relation(
        self,
        game_id: str,
        payload: RelationCreateRequest,
    ) -> EntityRelationResponse:
        """Create a directed relation between two entities inside the same game."""
        safe_game_id, ctx = await self._resolve_game_context(game_id)
        source_id = validate_entity_id(payload.sourceEntityId)
        target_id = validate_entity_id(payload.targetEntityId)

        if source_id == target_id:
            raise BadRequestError(
                "实体不能与自身建立关系",
                code="SELF_RELATION_NOT_ALLOWED",
                details={"entityId": source_id},
            )

        relation_id = str(uuid.uuid4())
        now = utc_now_iso()

        def _insert_relation(conn: sqlite3.Connection) -> EntityRelationResponse:
            summaries = self._load_entity_summaries_sync(
                conn,
                game_id=safe_game_id,
                entity_ids=[source_id, target_id],
            )
            missing_ids = [eid for eid in (source_id, target_id) if eid not in summaries]
            if missing_ids:
                raise NotFoundError(
                    "关联的源实体或目标实体在当前游戏中不存在",
                    code="ENTITY_NOT_FOUND",
                    details={"gameId": safe_game_id, "missingEntityIds": missing_ids},
                )

            existing_rows = conn.execute(
                """
                SELECT relation_type, stage
                FROM entity_relations
                WHERE source_entity_id = ? AND target_entity_id = ?
                """,
                (source_id, target_id),
            ).fetchall()
            target_key = (
                payload.relationType.casefold(),
                payload.stage.casefold(),
            )
            for row in existing_rows:
                row_key = (
                    str(row["relation_type"]).strip().casefold(),
                    str(row["stage"]).strip().casefold(),
                )
                if row_key == target_key:
                    raise ConflictError(
                        "相同方向、关系类型与剧情阶段的关系已存在",
                        code="RELATION_ALREADY_EXISTS",
                        details={
                            "sourceEntityId": source_id,
                            "targetEntityId": target_id,
                            "relationType": payload.relationType,
                            "stage": payload.stage,
                        },
                    )

            conn.execute(
                """
                INSERT INTO entity_relations (
                    id, source_entity_id, target_entity_id,
                    relation_type, description, stage, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    relation_id,
                    source_id,
                    target_id,
                    payload.relationType,
                    payload.description,
                    payload.stage,
                    now,
                ),
            )

            return EntityRelationResponse(
                id=relation_id,
                sourceEntityId=source_id,
                targetEntityId=target_id,
                relationType=payload.relationType,
                description=payload.description,
                stage=payload.stage,
                createdAt=now,
                sourceEntity=summaries[source_id],
                targetEntity=summaries[target_id],
            )

        return await ctx.run_write(_insert_relation)

    async def delete_relation(
        self,
        game_id: str,
        relation_id: str,
    ) -> DeleteResultResponse:
        """Delete an entity relation inside the specified game's knowledge.db."""
        safe_game_id, ctx = await self._resolve_game_context(game_id)
        safe_relation_id = validate_relation_id(relation_id)

        def _delete_relation(conn: sqlite3.Connection) -> DeleteResultResponse:
            cursor = conn.execute(
                "DELETE FROM entity_relations WHERE id = ?",
                (safe_relation_id,),
            )
            if cursor.rowcount == 0:
                raise NotFoundError(
                    f"未找到实体关系：{safe_relation_id}",
                    code="RELATION_NOT_FOUND",
                    details={"gameId": safe_game_id, "relationId": safe_relation_id},
                )
            return DeleteResultResponse(deleted=True, id=safe_relation_id)

        return await ctx.run_write(_delete_relation)

    # ---- Synchronous SQLite helpers executed on worker threads ----

    @staticmethod
    def _ensure_asset_exists_sync(conn: sqlite3.Connection, asset_id: str) -> None:
        row = conn.execute("SELECT 1 FROM assets WHERE id = ?", (asset_id,)).fetchone()
        if row is None:
            raise NotFoundError(
                f"未找到指定的封面素材：{asset_id}",
                code="ASSET_NOT_FOUND",
                details={"assetId": asset_id},
            )

    @staticmethod
    def _collect_asset_stats_sync(
        conn: sqlite3.Connection,
    ) -> tuple[dict[str, int], dict[str, str]]:
        """Return (entity_id -> distinct asset count, entity_id -> fallback cover asset_id)."""
        count_rows = conn.execute(
            """
            SELECT entity_id, COUNT(DISTINCT asset_id) AS asset_count
            FROM asset_entities
            GROUP BY entity_id
            """
        ).fetchall()
        asset_counts = {str(r["entity_id"]): int(r["asset_count"]) for r in count_rows}

        cover_rows = conn.execute(
            """
            SELECT ae.entity_id, ae.asset_id
            FROM asset_entities ae
            INNER JOIN assets a ON a.id = ae.asset_id
            ORDER BY
                ae.entity_id ASC,
                CASE WHEN ae.asset_role = 'default_portrait' THEN 0 ELSE 1 END ASC,
                ae.sort_order ASC,
                ae.created_at ASC
            """
        ).fetchall()
        fallback_covers: dict[str, str] = {}
        for row in cover_rows:
            eid = str(row["entity_id"])
            if eid not in fallback_covers:
                fallback_covers[eid] = str(row["asset_id"])
        return asset_counts, fallback_covers

    @staticmethod
    def _collect_relation_counts_sync(conn: sqlite3.Connection) -> dict[str, int]:
        rows = conn.execute(
            """
            SELECT entity_id, COUNT(*) AS relation_count
            FROM (
                SELECT source_entity_id AS entity_id FROM entity_relations
                UNION ALL
                SELECT target_entity_id AS entity_id FROM entity_relations
            )
            GROUP BY entity_id
            """
        ).fetchall()
        return {str(r["entity_id"]): int(r["relation_count"]) for r in rows}

    def _list_entities_sync(
        self,
        conn: sqlite3.Connection,
        *,
        game_id: str,
        entity_type: EntityType | None,
        query_lower: str | None,
        faction: str | None,
        folder_path: str | None,
        recursive: bool,
        sort: EntitySortBy,
        page: int,
        page_size: int,
    ) -> EntityListResponse:
        # Compute game-wide type counts, distinct factions, faction suggestions, and folder tree.
        type_counts: dict[EntityType, int] = {t: 0 for t in ENTITY_TYPES}
        for row in conn.execute(
            "SELECT type, COUNT(*) AS cnt FROM entities GROUP BY type"
        ).fetchall():
            t = str(row["type"])
            if t in type_counts:
                type_counts[t] = int(row["cnt"])  # type: ignore[index]
        total_all = sum(type_counts.values())

        folder_rows = conn.execute(
            "SELECT folder_path, COUNT(*) AS cnt FROM entities GROUP BY folder_path"
        ).fetchall()
        folder_counts = collect_folder_counts(
            (str(r["folder_path"] or ""), int(r["cnt"])) for r in folder_rows
        )
        folders = build_folder_tree(folder_counts)

        factions_set: set[str] = set()
        for row in conn.execute(
            "SELECT DISTINCT faction FROM entities WHERE TRIM(faction) != ''"
        ).fetchall():
            cleaned = str(row["faction"]).strip()
            if cleaned:
                factions_set.add(cleaned)

        suggestions_set: set[str] = set(factions_set)
        for row in conn.execute(
            "SELECT name FROM entities WHERE type = 'faction' AND TRIM(name) != ''"
        ).fetchall():
            cleaned = str(row["name"]).strip()
            if cleaned:
                suggestions_set.add(cleaned)

        asset_counts, fallback_covers = self._collect_asset_stats_sync(conn)
        relation_counts = self._collect_relation_counts_sync(conn)

        where_clauses: list[str] = []
        params: list[Any] = []
        if entity_type is not None:
            where_clauses.append("e.type = ?")
            params.append(entity_type)
        if faction is not None:
            where_clauses.append("TRIM(e.faction) = ?")
            params.append(faction)
        if folder_path is not None:
            folder_sql, folder_params = build_folder_filter_sql(
                "e.folder_path",
                folder_path,
                recursive=recursive,
            )
            where_clauses.append(folder_sql)
            params.extend(folder_params)

        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
        rows = conn.execute(
            f"""
            SELECT
                e.id, e.type, e.name, e.folder_path, e.aliases_json, e.faction, e.summary,
                e.personality_speech, e.visual_anchor, e.extra_json,
                e.cover_asset_id, e.created_at, e.updated_at,
                ca.id AS verified_cover_id
            FROM entities e
            LEFT JOIN assets ca ON ca.id = e.cover_asset_id
            {where_sql}
            ORDER BY e.updated_at DESC, e.name COLLATE NOCASE ASC
            """,
            params,
        ).fetchall()

        matched_rows: list[tuple[sqlite3.Row, list[str]]] = []
        for row in rows:
            aliases = _parse_json_list(row["aliases_json"])
            if query_lower is not None:
                haystacks = [
                    str(row["name"]),
                    str(row["folder_path"] or ""),
                    str(row["faction"]),
                    str(row["summary"]),
                    str(row["personality_speech"]),
                    str(row["visual_anchor"]),
                    *aliases,
                ]
                if not any(query_lower in text.casefold() for text in haystacks if text):
                    continue
            matched_rows.append((row, aliases))

        if sort == "name_asc":
            matched_rows.sort(
                key=lambda pair: (
                    str(pair[0]["name"]).casefold(),
                    str(pair[0]["name"]),
                    str(pair[0]["id"]),
                )
            )
        elif sort == "assets_desc":
            matched_rows.sort(
                key=lambda pair: (
                    -asset_counts.get(str(pair[0]["id"]), 0),
                    str(pair[0]["name"]).casefold(),
                    str(pair[0]["id"]),
                )
            )

        total = len(matched_rows)
        start = (page - 1) * page_size
        page_rows = matched_rows[start : start + page_size]

        items: list[EntityListItemResponse] = []
        for row, aliases in page_rows:
            entity_id = str(row["id"])
            explicit_cover = row["cover_asset_id"]
            verified_cover = row["verified_cover_id"]
            effective_cover = verified_cover or fallback_covers.get(entity_id)

            items.append(
                EntityListItemResponse(
                    id=entity_id,
                    type=row["type"],
                    name=str(row["name"]),
                    folderPath=str(row["folder_path"] or ""),
                    aliases=aliases,
                    faction=str(row["faction"]),
                    summary=str(row["summary"]),
                    personalitySpeech=str(row["personality_speech"]),
                    visualAnchor=str(row["visual_anchor"]),
                    extra=_parse_json_dict(row["extra_json"]),
                    coverAssetId=explicit_cover,
                    effectiveCoverAssetId=effective_cover,
                    coverThumbUrl=_build_asset_thumb_url(game_id, effective_cover),
                    assetCount=asset_counts.get(entity_id, 0),
                    relationCount=relation_counts.get(entity_id, 0),
                    refUri=build_ref_uri("entity", entity_id),
                    createdAt=str(row["created_at"]),
                    updatedAt=str(row["updated_at"]),
                )
            )

        return EntityListResponse(
            items=items,
            total=total,
            totalAll=total_all,
            page=page,
            pageSize=page_size,
            typeCounts=type_counts,
            factions=sorted(factions_set),
            factionSuggestions=sorted(suggestions_set),
            folderCounts=folder_counts,
            folders=folders,
        )

    def _load_entity_summaries_sync(
        self,
        conn: sqlite3.Connection,
        *,
        game_id: str,
        entity_ids: list[str],
    ) -> dict[str, EntitySummaryResponse]:
        unique_ids = list(dict.fromkeys(entity_ids))
        if not unique_ids:
            return {}

        placeholders = ", ".join("?" for _ in unique_ids)
        rows = conn.execute(
            f"""
            SELECT
                e.id, e.type, e.name, e.faction, e.cover_asset_id,
                ca.id AS verified_cover_id
            FROM entities e
            LEFT JOIN assets ca ON ca.id = e.cover_asset_id
            WHERE e.id IN ({placeholders})
            """,
            unique_ids,
        ).fetchall()

        cover_rows = conn.execute(
            f"""
            SELECT ae.entity_id, ae.asset_id
            FROM asset_entities ae
            INNER JOIN assets a ON a.id = ae.asset_id
            WHERE ae.entity_id IN ({placeholders})
            ORDER BY
                ae.entity_id ASC,
                CASE WHEN ae.asset_role = 'default_portrait' THEN 0 ELSE 1 END ASC,
                ae.sort_order ASC,
                ae.created_at ASC
            """,
            unique_ids,
        ).fetchall()
        fallback_covers: dict[str, str] = {}
        for row in cover_rows:
            eid = str(row["entity_id"])
            if eid not in fallback_covers:
                fallback_covers[eid] = str(row["asset_id"])

        result: dict[str, EntitySummaryResponse] = {}
        for row in rows:
            eid = str(row["id"])
            effective_cover = row["verified_cover_id"] or fallback_covers.get(eid)
            result[eid] = EntitySummaryResponse(
                id=eid,
                type=row["type"],
                name=str(row["name"]),
                faction=str(row["faction"]),
                coverAssetId=row["cover_asset_id"],
                coverThumbUrl=_build_asset_thumb_url(game_id, effective_cover),
            )
        return result

    def _get_entity_detail_sync(
        self,
        conn: sqlite3.Connection,
        *,
        game_id: str,
        entity_id: str,
    ) -> EntityDetailResponse:
        row = conn.execute(
            """
            SELECT
                e.id, e.type, e.name, e.folder_path, e.aliases_json, e.faction, e.summary,
                e.personality_speech, e.visual_anchor, e.extra_json,
                e.cover_asset_id, e.created_at, e.updated_at,
                ca.id AS verified_cover_id
            FROM entities e
            LEFT JOIN assets ca ON ca.id = e.cover_asset_id
            WHERE e.id = ?
            """,
            (entity_id,),
        ).fetchone()
        if row is None:
            raise NotFoundError(
                f"未找到实体：{entity_id}",
                code="ENTITY_NOT_FOUND",
                details={"gameId": game_id, "entityId": entity_id},
            )

        bound_asset_rows = conn.execute(
            """
            SELECT
                ae.asset_id, ae.asset_role, ae.note, ae.sort_order,
                ae.created_at AS bind_created_at,
                a.original_name, a.mime_type, a.width, a.height,
                a.tags_json, a.vlm_caption, a.vlm_caption_source, a.vlm_status
            FROM asset_entities ae
            INNER JOIN assets a ON a.id = ae.asset_id
            WHERE ae.entity_id = ?
            ORDER BY
                CASE WHEN ae.asset_role = 'default_portrait' THEN 0 ELSE 1 END ASC,
                ae.sort_order ASC,
                ae.created_at ASC
            """,
            (entity_id,),
        ).fetchall()

        assets: list[EntityBoundAssetItem] = []
        distinct_asset_ids: set[str] = set()
        fallback_cover: str | None = None
        for arow in bound_asset_rows:
            aid = str(arow["asset_id"])
            distinct_asset_ids.add(aid)
            if fallback_cover is None:
                fallback_cover = aid
            assets.append(
                EntityBoundAssetItem(
                    assetId=aid,
                    originalName=str(arow["original_name"]),
                    mimeType=str(arow["mime_type"]),
                    width=int(arow["width"]),
                    height=int(arow["height"]),
                    assetRole=arow["asset_role"],
                    note=str(arow["note"]),
                    sortOrder=int(arow["sort_order"]),
                    tags=_parse_json_list(arow["tags_json"]),
                    vlmCaption=str(arow["vlm_caption"]),
                    vlmCaptionSource=arow["vlm_caption_source"],
                    vlmStatus=arow["vlm_status"],
                    thumbUrl=_build_asset_thumb_url(game_id, aid) or "",
                    fileUrl=_build_asset_file_url(game_id, aid),
                    createdAt=str(arow["bind_created_at"]),
                )
            )

        relation_rows = conn.execute(
            """
            SELECT
                id, source_entity_id, target_entity_id,
                relation_type, description, stage, created_at
            FROM entity_relations
            WHERE source_entity_id = ? OR target_entity_id = ?
            ORDER BY created_at DESC, id ASC
            """,
            (entity_id, entity_id),
        ).fetchall()

        involved_ids: list[str] = [entity_id]
        for rrow in relation_rows:
            involved_ids.append(str(rrow["source_entity_id"]))
            involved_ids.append(str(rrow["target_entity_id"]))
        summaries = self._load_entity_summaries_sync(
            conn,
            game_id=game_id,
            entity_ids=involved_ids,
        )

        relations: list[EntityRelationDetailItem] = []
        for rrow in relation_rows:
            src_id = str(rrow["source_entity_id"])
            dst_id = str(rrow["target_entity_id"])
            src_summary = summaries.get(src_id)
            dst_summary = summaries.get(dst_id)
            if src_summary is None or dst_summary is None:
                continue
            is_outgoing = src_id == entity_id
            relations.append(
                EntityRelationDetailItem(
                    id=str(rrow["id"]),
                    sourceEntityId=src_id,
                    targetEntityId=dst_id,
                    relationType=str(rrow["relation_type"]),
                    description=str(rrow["description"]),
                    stage=str(rrow["stage"]),
                    createdAt=str(rrow["created_at"]),
                    sourceEntity=src_summary,
                    targetEntity=dst_summary,
                    direction="outgoing" if is_outgoing else "incoming",
                    otherEntity=dst_summary if is_outgoing else src_summary,
                )
            )

        effective_cover = row["verified_cover_id"] or fallback_cover

        return EntityDetailResponse(
            id=entity_id,
            type=row["type"],
            name=str(row["name"]),
            folderPath=str(row["folder_path"] or ""),
            aliases=_parse_json_list(row["aliases_json"]),
            faction=str(row["faction"]),
            summary=str(row["summary"]),
            personalitySpeech=str(row["personality_speech"]),
            visualAnchor=str(row["visual_anchor"]),
            extra=_parse_json_dict(row["extra_json"]),
            coverAssetId=row["cover_asset_id"],
            effectiveCoverAssetId=effective_cover,
            coverThumbUrl=_build_asset_thumb_url(game_id, effective_cover),
            assetCount=len(distinct_asset_ids),
            relationCount=len(relations),
            refUri=build_ref_uri("entity", entity_id),
            createdAt=str(row["created_at"]),
            updatedAt=str(row["updated_at"]),
            relations=relations,
            assets=assets,
        )
