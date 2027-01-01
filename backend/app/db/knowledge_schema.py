"""Single-game knowledge.db DDL, sqlite-vec table helpers, and stats queries."""

from __future__ import annotations

import hashlib
import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from app.errors import BadRequestError
from app.schemas.games import IndexMismatchReason
from app.schemas.settings import EmbeddingProtocol

logger = logging.getLogger("gamelorehub.knowledge_schema")

KNOWLEDGE_SCHEMA_VERSION = "3"
MAX_EMBEDDING_DIM = 65536
DEFAULT_LEGACY_EMBEDDING_PROTOCOL: EmbeddingProtocol = "openai_compatible"

EMBEDDING_PROTOCOL_LABELS: dict[EmbeddingProtocol, str] = {
    "openai_compatible": "OpenAI 兼容纯文本",
    "vllm_multimodal": "vLLM 多模态（messages）",
}

KNOWLEDGE_BASE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS entities (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL CHECK (type IN ('character', 'scene', 'prop', 'faction', 'concept')),
    name TEXT NOT NULL,
    aliases_json TEXT NOT NULL DEFAULT '[]',
    faction TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    personality_speech TEXT NOT NULL DEFAULT '',
    visual_anchor TEXT NOT NULL DEFAULT '',
    extra_json TEXT NOT NULL DEFAULT '{}',
    cover_asset_id TEXT,
    folder_path TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_entities_type ON entities(type);
CREATE INDEX IF NOT EXISTS idx_entities_name ON entities(name);
CREATE INDEX IF NOT EXISTS idx_entities_faction ON entities(faction);
CREATE INDEX IF NOT EXISTS idx_entities_folder_path ON entities(folder_path);

CREATE TABLE IF NOT EXISTS entity_relations (
    id TEXT PRIMARY KEY,
    source_entity_id TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    target_entity_id TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    relation_type TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    stage TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_entity_relations_source ON entity_relations(source_entity_id);
CREATE INDEX IF NOT EXISTS idx_entity_relations_target ON entity_relations(target_entity_id);

CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    category TEXT NOT NULL CHECK (
        category IN ('worldview', 'main_story', 'side_quest', 'dialogue', 'wiki', 'other')
    ),
    source_filename TEXT NOT NULL DEFAULT '',
    source_format TEXT NOT NULL CHECK (source_format IN ('md', 'txt', 'pdf', 'docx', 'json')),
    raw_path TEXT NOT NULL DEFAULT '',
    folder_path TEXT NOT NULL DEFAULT '',
    content_sha256 TEXT NOT NULL DEFAULT '',
    chunk_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (
        status IN ('pending', 'indexing', 'ready', 'error')
    ),
    error_message TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_documents_category ON documents(category);
CREATE INDEX IF NOT EXISTS idx_documents_folder_path ON documents(folder_path);
CREATE INDEX IF NOT EXISTS idx_documents_content_sha256 ON documents(content_sha256);

CREATE TABLE IF NOT EXISTS chunks (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    seq_index INTEGER NOT NULL,
    heading_path TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    token_estimate INTEGER NOT NULL DEFAULT 0,
    linked_entity_ids_json TEXT NOT NULL DEFAULT '[]',
    is_manual_edited INTEGER NOT NULL DEFAULT 0 CHECK (is_manual_edited IN (0, 1)),
    embedding_status TEXT NOT NULL DEFAULT 'pending' CHECK (
        embedding_status IN ('pending', 'ready', 'error')
    ),
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_chunks_document_seq ON chunks(document_id, seq_index);

CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    chunk_id UNINDEXED,
    segmented_text
);

CREATE TABLE IF NOT EXISTS assets (
    id TEXT PRIMARY KEY,
    original_name TEXT NOT NULL,
    storage_name TEXT NOT NULL,
    thumb_name TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    file_size INTEGER NOT NULL,
    width INTEGER NOT NULL DEFAULT 0,
    height INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT NOT NULL UNIQUE,
    tags_json TEXT NOT NULL DEFAULT '[]',
    vlm_caption TEXT NOT NULL DEFAULT '',
    vlm_caption_source TEXT NOT NULL DEFAULT 'none' CHECK (
        vlm_caption_source IN ('none', 'vlm', 'manual', 'imported')
    ),
    vlm_status TEXT NOT NULL DEFAULT 'none' CHECK (
        vlm_status IN ('none', 'queued', 'running', 'done', 'error')
    ),
    vlm_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_assets_vlm_status ON assets(vlm_status);
CREATE INDEX IF NOT EXISTS idx_assets_vlm_caption_source ON assets(vlm_caption_source);
CREATE INDEX IF NOT EXISTS idx_assets_created_at ON assets(created_at DESC);

CREATE TABLE IF NOT EXISTS asset_entities (
    asset_id TEXT NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    entity_id TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    asset_role TEXT NOT NULL CHECK (
        asset_role IN (
            'default_portrait',
            'three_view',
            'battle_damaged',
            'expression',
            'scene_ref',
            'prop_ref',
            'cg_screenshot',
            'other'
        )
    ),
    note TEXT NOT NULL DEFAULT '',
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    PRIMARY KEY (asset_id, entity_id, asset_role)
);

CREATE INDEX IF NOT EXISTS idx_asset_entities_entity ON asset_entities(entity_id);
CREATE INDEX IF NOT EXISTS idx_asset_entities_role ON asset_entities(asset_role);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL CHECK (type IN ('doc_ingest', 'vlm_batch', 'rebuild_vectors')),
    status TEXT NOT NULL DEFAULT 'queued' CHECK (
        status IN ('queued', 'running', 'done', 'error', 'cancelled')
    ),
    total INTEGER NOT NULL DEFAULT 0,
    done INTEGER NOT NULL DEFAULT 0,
    failed INTEGER NOT NULL DEFAULT 0,
    message TEXT NOT NULL DEFAULT '',
    error_log TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
"""


@dataclass(slots=True)
class KnowledgeStats:
    """Summary counts and vector index metadata read from a single game's knowledge.db."""

    entity_count: int = 0
    document_count: int = 0
    chunk_count: int = 0
    asset_count: int = 0
    schema_version: str | None = None
    embedding_model: str | None = None
    embedding_protocol: EmbeddingProtocol | None = None
    embedding_dim: int | None = None
    vector_tables_ready: bool = False


@dataclass(frozen=True, slots=True)
class VectorIndexEvaluation:
    """Canonical vector space consistency assessment comparing game meta vs global settings."""

    index_status: Literal["ready", "uninitialized", "dim_mismatch"]
    mismatch_reason: IndexMismatchReason | None = None
    mismatch_message: str | None = None
    effective_game_protocol: EmbeddingProtocol | None = None


def normalize_embedding_protocol(value: str | None) -> EmbeddingProtocol | None:
    """Normalize a stored protocol string to a valid EmbeddingProtocol or None."""
    if value in ("openai_compatible", "vllm_multimodal"):
        return value
    return None


def evaluate_vector_index_status(
    stats: KnowledgeStats,
    *,
    global_dim: int | None,
    global_model: str | None = None,
    global_protocol: EmbeddingProtocol | None = None,
) -> VectorIndexEvaluation:
    """Check whether a game's vector index matches global Embedding (dim, protocol, model)."""
    if stats.embedding_dim is None or not stats.vector_tables_ready:
        return VectorIndexEvaluation(
            index_status="uninitialized",
            mismatch_reason=None,
            mismatch_message=None,
            effective_game_protocol=stats.embedding_protocol,
        )

    effective_game_protocol: EmbeddingProtocol = (
        stats.embedding_protocol or DEFAULT_LEGACY_EMBEDDING_PROTOCOL
    )

    if global_dim is not None and stats.embedding_dim != global_dim:
        return VectorIndexEvaluation(
            index_status="dim_mismatch",
            mismatch_reason="dim",
            mismatch_message=(
                f"当前游戏向量索引维度（{stats.embedding_dim}）与全局 Embedding 配置维度"
                f"（{global_dim}）不一致，请先点击「一键重建向量索引」"
            ),
            effective_game_protocol=effective_game_protocol,
        )

    cleaned_global_model = (global_model or "").strip()
    if cleaned_global_model:
        if global_protocol is not None and effective_game_protocol != global_protocol:
            game_proto_label = EMBEDDING_PROTOCOL_LABELS[effective_game_protocol]
            global_proto_label = EMBEDDING_PROTOCOL_LABELS[global_protocol]
            return VectorIndexEvaluation(
                index_status="dim_mismatch",
                mismatch_reason="protocol",
                mismatch_message=(
                    f"当前游戏向量索引协议（{game_proto_label}）与全局 Embedding 配置协议"
                    f"（{global_proto_label}）不一致，禁止混写不同向量空间，"
                    "请先点击「一键重建向量索引」"
                ),
                effective_game_protocol=effective_game_protocol,
            )

        cleaned_game_model = (stats.embedding_model or "").strip()
        if cleaned_game_model and cleaned_game_model != cleaned_global_model:
            return VectorIndexEvaluation(
                index_status="dim_mismatch",
                mismatch_reason="model",
                mismatch_message=(
                    f"当前游戏向量索引模型（{cleaned_game_model}）与全局 Embedding 配置模型"
                    f"（{cleaned_global_model}）不一致，禁止混写不同向量空间，"
                    "请先点击「一键重建向量索引」"
                ),
                effective_game_protocol=effective_game_protocol,
            )

    return VectorIndexEvaluation(
        index_status="ready",
        mismatch_reason=None,
        mismatch_message=None,
        effective_game_protocol=effective_game_protocol,
    )


def _validate_embedding_dim(embedding_dim: int) -> int:
    if isinstance(embedding_dim, bool) or not isinstance(embedding_dim, int):
        raise BadRequestError("Embedding 维度必须为正整数", code="INVALID_EMBEDDING_DIM")
    if embedding_dim < 1 or embedding_dim > MAX_EMBEDDING_DIM:
        raise BadRequestError(
            f"Embedding 维度必须在 1 到 {MAX_EMBEDDING_DIM} 之间",
            code="INVALID_EMBEDDING_DIM",
        )
    return embedding_dim


def set_meta_sync(conn: sqlite3.Connection, key: str, value: str) -> None:
    """Upsert a key-value entry in the knowledge.db meta table."""
    conn.execute(
        """
        INSERT INTO meta (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (key, value),
    )


def ensure_vector_tables_sync(
    conn: sqlite3.Connection,
    *,
    embedding_dim: int,
    embedding_model: str | None = None,
    embedding_protocol: EmbeddingProtocol | None = None,
) -> None:
    """Create sqlite-vec virtual tables for chunks and assets if absent, and record metadata."""
    dim = _validate_embedding_dim(embedding_dim)
    conn.execute(
        f"""
        CREATE VIRTUAL TABLE IF NOT EXISTS chunks_vec USING vec0(
            chunk_id TEXT PRIMARY KEY,
            embedding float[{dim}] distance_metric=cosine
        );
        """
    )
    conn.execute(
        f"""
        CREATE VIRTUAL TABLE IF NOT EXISTS assets_vec USING vec0(
            asset_id TEXT PRIMARY KEY,
            embedding float[{dim}] distance_metric=cosine
        );
        """
    )
    set_meta_sync(conn, "embedding_dim", str(dim))
    if embedding_model:
        set_meta_sync(conn, "embedding_model", embedding_model)
    if embedding_protocol is not None:
        set_meta_sync(conn, "embedding_protocol", embedding_protocol)


def recreate_vector_tables_sync(
    conn: sqlite3.Connection,
    *,
    embedding_dim: int,
    embedding_model: str | None = None,
    embedding_protocol: EmbeddingProtocol | None = None,
) -> None:
    """Drop and recreate sqlite-vec virtual tables when rebuilding after vector space change."""
    dim = _validate_embedding_dim(embedding_dim)
    conn.execute("DROP TABLE IF EXISTS chunks_vec;")
    conn.execute("DROP TABLE IF EXISTS assets_vec;")
    ensure_vector_tables_sync(
        conn,
        embedding_dim=dim,
        embedding_model=embedding_model,
        embedding_protocol=embedding_protocol or DEFAULT_LEGACY_EMBEDDING_PROTOCOL,
    )


def _table_columns_sync(conn: sqlite3.Connection, table_name: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table_name});").fetchall()
    return {str(row["name"]) for row in rows}


def _compute_file_sha256_sync(file_path: Path) -> str | None:
    if not file_path.is_file():
        return None
    hasher = hashlib.sha256()
    try:
        with open(file_path, "rb") as fh:
            while True:
                chunk = fh.read(65536)
                if not chunk:
                    break
                hasher.update(chunk)
        return hasher.hexdigest()
    except OSError as exc:
        logger.warning("Failed to backfill SHA-256 for %s: %s", file_path.name, exc)
        return None


def backfill_document_sha256_sync(
    conn: sqlite3.Connection,
    raw_docs_dir: Path,
) -> int:
    """Backfill empty documents.content_sha256 values from backed-up rawDocs files."""
    if not raw_docs_dir.is_dir():
        return 0
    rows = conn.execute(
        """
        SELECT id, raw_path
        FROM documents
        WHERE TRIM(content_sha256) = '' AND TRIM(raw_path) != ''
        """
    ).fetchall()
    if not rows:
        return 0

    base_real = raw_docs_dir.resolve()
    updated = 0
    for row in rows:
        raw_path = str(row["raw_path"] or "").strip()
        filename = raw_path.replace("\\", "/").rsplit("/", 1)[-1].strip()
        if not filename or filename in (".", ".."):
            continue
        candidate = (base_real / filename).resolve()
        if candidate.parent != base_real or not candidate.is_relative_to(base_real):
            continue
        digest = _compute_file_sha256_sync(candidate)
        if digest:
            conn.execute(
                "UPDATE documents SET content_sha256 = ? WHERE id = ?",
                (digest, str(row["id"])),
            )
            updated += 1
    return updated


def migrate_knowledge_schema_sync(
    conn: sqlite3.Connection,
    *,
    raw_docs_dir: Path | None = None,
) -> bool:
    """Idempotently migrate existing knowledge.db files to the latest schema version.

    Returns True if any DDL, data backfill, or metadata upgrade was applied.
    """
    changed = False

    entity_cols = _table_columns_sync(conn, "entities")
    if entity_cols and "folder_path" not in entity_cols:
        conn.execute("ALTER TABLE entities ADD COLUMN folder_path TEXT NOT NULL DEFAULT '';")
        changed = True
    if entity_cols:
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_entities_folder_path ON entities(folder_path);"
        )

    doc_cols = _table_columns_sync(conn, "documents")
    if doc_cols and "folder_path" not in doc_cols:
        conn.execute("ALTER TABLE documents ADD COLUMN folder_path TEXT NOT NULL DEFAULT '';")
        changed = True
    if doc_cols and "content_sha256" not in doc_cols:
        conn.execute("ALTER TABLE documents ADD COLUMN content_sha256 TEXT NOT NULL DEFAULT '';")
        changed = True
    if doc_cols:
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_documents_folder_path ON documents(folder_path);"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_documents_content_sha256 ON documents(content_sha256);"
        )
        if raw_docs_dir is not None:
            backfilled = backfill_document_sha256_sync(conn, raw_docs_dir)
            if backfilled > 0:
                logger.info("Backfilled content_sha256 for %d legacy documents", backfilled)
                changed = True

    asset_cols = _table_columns_sync(conn, "assets")
    if asset_cols and "vlm_caption_source" not in asset_cols:
        conn.execute(
            "ALTER TABLE assets ADD COLUMN vlm_caption_source TEXT NOT NULL DEFAULT 'none';"
        )
        # Backfill legacy non-empty captions cleanly: done -> 'vlm', manual/other -> 'manual'.
        conn.execute(
            """
            UPDATE assets
            SET vlm_caption_source = CASE
                WHEN TRIM(vlm_caption) = '' THEN 'none'
                WHEN vlm_status = 'done' THEN 'vlm'
                ELSE 'manual'
            END
            """
        )
        changed = True
    if asset_cols:
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_assets_vlm_caption_source "
            "ON assets(vlm_caption_source);"
        )

    meta_row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    current_ver = str(meta_row["value"]) if meta_row is not None else None
    if current_ver != KNOWLEDGE_SCHEMA_VERSION:
        set_meta_sync(conn, "schema_version", KNOWLEDGE_SCHEMA_VERSION)
        changed = True

    return changed


def init_knowledge_schema_sync(
    conn: sqlite3.Connection,
    *,
    game_id: str,
    game_name: str,
    embedding_model: str | None = None,
    embedding_dim: int | None = None,
    embedding_protocol: EmbeddingProtocol | None = None,
) -> None:
    """Initialize all core relational tables, FTS5 table, metadata, and optional vec0 tables."""
    conn.executescript(KNOWLEDGE_BASE_SCHEMA_SQL)
    set_meta_sync(conn, "schema_version", KNOWLEDGE_SCHEMA_VERSION)
    set_meta_sync(conn, "game_id", game_id)
    set_meta_sync(conn, "game_name", game_name)
    if embedding_dim is not None and embedding_dim > 0:
        ensure_vector_tables_sync(
            conn,
            embedding_dim=embedding_dim,
            embedding_model=embedding_model,
            embedding_protocol=embedding_protocol or DEFAULT_LEGACY_EMBEDDING_PROTOCOL,
        )


def read_knowledge_stats_sync(conn: sqlite3.Connection) -> KnowledgeStats:
    """Read table counts and vector index metadata from a game's knowledge.db."""
    entity_count = int(conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0])
    document_count = int(conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0])
    chunk_count = int(conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])
    asset_count = int(conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0])

    meta_rows = conn.execute("SELECT key, value FROM meta").fetchall()
    meta = {row["key"]: row["value"] for row in meta_rows}

    raw_dim = meta.get("embedding_dim")
    embedding_dim: int | None = None
    if raw_dim is not None and raw_dim.isdigit():
        parsed = int(raw_dim)
        if parsed > 0:
            embedding_dim = parsed

    vec_tables = {
        row["name"]
        for row in conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type = 'table' AND name IN ('chunks_vec', 'assets_vec')"
        ).fetchall()
    }

    vector_tables_ready = "chunks_vec" in vec_tables and "assets_vec" in vec_tables
    stored_protocol = normalize_embedding_protocol(meta.get("embedding_protocol"))
    effective_protocol = (
        stored_protocol
        if stored_protocol is not None
        else (DEFAULT_LEGACY_EMBEDDING_PROTOCOL if vector_tables_ready else None)
    )

    return KnowledgeStats(
        entity_count=entity_count,
        document_count=document_count,
        chunk_count=chunk_count,
        asset_count=asset_count,
        schema_version=meta.get("schema_version"),
        embedding_model=meta.get("embedding_model") or None,
        embedding_protocol=effective_protocol,
        embedding_dim=embedding_dim,
        vector_tables_ready=vector_tables_ready,
    )
