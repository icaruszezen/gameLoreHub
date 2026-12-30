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
    EntityBoundAssetItem,
    EntityCreateRequest,
    EntityDetailResponse,
    EntityListItemResponse,
    EntityListResponse,
    EntityRelationDetailItem,
    EntityRelationResponse,
    EntitySummaryResponse,
    EntityType,
    EntityUpdateRequest,
    RelationCreateRequest,
)
from app.schemas.games import DeleteResultResponse
from app.services.asset_vector_service import AssetVectorService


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
    ) -> EntityListResponse:
        """List entities for a single game with optional type/q/faction filtering and counts."""
        safe_game_id, ctx = await self._resolve_game_context(game_id)
        cleaned_q = q.strip().casefold() if q and q.strip() else None
        cleaned_faction = faction.strip() if faction and faction.strip() else None

        return await ctx.run_read(
            lambda conn: self._list_entities_sync(
                conn,
                game_id=safe_game_id,
                entity_type=entity_type,
                query_lower=cleaned_q,
                faction=cleaned_faction,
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
                    id, type, name, aliases_json, faction, summary,
                    personality_speech, visual_anchor, extra_json,
                    cover_asset_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entity_id,
                    payload.type,
                    payload.name,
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
    ) -> EntityListResponse:
        # Compute game-wide type counts, distinct factions, and faction suggestions.
        type_counts: dict[EntityType, int] = {t: 0 for t in ENTITY_TYPES}
        for row in conn.execute(
            "SELECT type, COUNT(*) AS cnt FROM entities GROUP BY type"
        ).fetchall():
            t = str(row["type"])
            if t in type_counts:
                type_counts[t] = int(row["cnt"])  # type: ignore[index]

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

        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
        rows = conn.execute(
            f"""
            SELECT
                e.id, e.type, e.name, e.aliases_json, e.faction, e.summary,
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

        items: list[EntityListItemResponse] = []
        for row in rows:
            aliases = _parse_json_list(row["aliases_json"])
            name = str(row["name"])
            row_faction = str(row["faction"])
            summary = str(row["summary"])
            personality_speech = str(row["personality_speech"])
            visual_anchor = str(row["visual_anchor"])

            if query_lower is not None:
                haystacks = [
                    name,
                    row_faction,
                    summary,
                    personality_speech,
                    visual_anchor,
                    *aliases,
                ]
                if not any(query_lower in text.casefold() for text in haystacks if text):
                    continue

            entity_id = str(row["id"])
            explicit_cover = row["cover_asset_id"]
            verified_cover = row["verified_cover_id"]
            effective_cover = verified_cover or fallback_covers.get(entity_id)

            items.append(
                EntityListItemResponse(
                    id=entity_id,
                    type=row["type"],
                    name=name,
                    aliases=aliases,
                    faction=row_faction,
                    summary=summary,
                    personalitySpeech=personality_speech,
                    visualAnchor=visual_anchor,
                    extra=_parse_json_dict(row["extra_json"]),
                    coverAssetId=explicit_cover,
                    effectiveCoverAssetId=effective_cover,
                    coverThumbUrl=_build_asset_thumb_url(game_id, effective_cover),
                    assetCount=asset_counts.get(entity_id, 0),
                    relationCount=relation_counts.get(entity_id, 0),
                    createdAt=str(row["created_at"]),
                    updatedAt=str(row["updated_at"]),
                )
            )

        return EntityListResponse(
            items=items,
            total=len(items),
            typeCounts=type_counts,
            factions=sorted(factions_set),
            factionSuggestions=sorted(suggestions_set),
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
                e.id, e.type, e.name, e.aliases_json, e.faction, e.summary,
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
                a.tags_json, a.vlm_caption, a.vlm_status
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
            createdAt=str(row["created_at"]),
            updatedAt=str(row["updated_at"]),
            relations=relations,
            assets=assets,
        )
