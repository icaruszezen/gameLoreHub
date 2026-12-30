"""Global SQLite database (data/global.db) for cross-game settings and game registry."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from app.db.sqlite_utils import (
    close_sqlite_connection,
    open_sqlite_connection,
    run_in_transaction,
    utc_now_iso,
)
from app.errors import ConflictError, ServiceUnavailableError

T = TypeVar("T")

GLOBAL_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS games (
    id TEXT PRIMARY KEY,
    slug TEXT UNIQUE,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    art_style_anchor TEXT NOT NULL DEFAULT '',
    cover_asset_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_games_created_at ON games(created_at DESC);
"""


@dataclass(slots=True)
class GameRecord:
    """Row representation for the global games registry table."""

    id: str
    slug: str | None
    name: str
    description: str
    art_style_anchor: str
    cover_asset_id: str | None
    created_at: str
    updated_at: str

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> GameRecord:
        return cls(
            id=row["id"],
            slug=row["slug"],
            name=row["name"],
            description=row["description"],
            art_style_anchor=row["art_style_anchor"],
            cover_asset_id=row["cover_asset_id"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )


class GlobalDatabase:
    """Manages data/global.db with WAL mode, serialized writes, and clean shutdown."""

    def __init__(self, data_dir: Path) -> None:
        self._data_dir = data_dir.resolve()
        self._db_path = self._data_dir / "global.db"
        self._write_lock = asyncio.Lock()
        self._write_conn: sqlite3.Connection | None = None
        self._active_reads = 0
        self._all_reads_done = asyncio.Event()
        self._all_reads_done.set()
        self._closed = False

    @property
    def db_path(self) -> Path:
        return self._db_path

    async def initialize(self) -> None:
        """Create data directory and initialize global.db tables."""
        async with self._write_lock:
            self._closed = False
            await asyncio.to_thread(self._init_sync)

    def _init_sync(self) -> None:
        self._data_dir.mkdir(parents=True, exist_ok=True)
        if self._write_conn is None:
            self._write_conn = open_sqlite_connection(self._db_path, load_vec=False)
        self._write_conn.executescript(GLOBAL_SCHEMA_SQL)

    async def close(self) -> None:
        """Wait for active reads/writes and close global.db cleanly."""
        self._closed = True
        async with self._write_lock:
            await self._all_reads_done.wait()
            conn = self._write_conn
            self._write_conn = None
            if conn is not None:
                await asyncio.to_thread(close_sqlite_connection, conn, checkpoint_wal=True)

    async def run_read(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        """Run a read-only operation against global.db."""
        if self._closed:
            raise ServiceUnavailableError(
                "全局数据库已关闭",
                code="GLOBAL_DB_CLOSED",
            )
        self._active_reads += 1
        self._all_reads_done.clear()
        try:
            return await asyncio.to_thread(self._execute_read_sync, fn)
        finally:
            self._active_reads -= 1
            if self._active_reads == 0:
                self._all_reads_done.set()

    def _execute_read_sync(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        conn = open_sqlite_connection(self._db_path, load_vec=False)
        try:
            return fn(conn)
        finally:
            close_sqlite_connection(conn, checkpoint_wal=False)

    async def run_write(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        """Run a write transaction serialized by the global write lock."""
        async with self._write_lock:
            if self._closed:
                raise ServiceUnavailableError(
                    "全局数据库已关闭",
                    code="GLOBAL_DB_CLOSED",
                )
            return await asyncio.to_thread(self._execute_write_sync, fn)

    def _execute_write_sync(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        if self._write_conn is None:
            self._data_dir.mkdir(parents=True, exist_ok=True)
            self._write_conn = open_sqlite_connection(self._db_path, load_vec=False)
        return run_in_transaction(self._write_conn, fn)

    # --- Settings helpers ---

    async def get_setting(self, key: str) -> tuple[dict[str, Any] | None, str | None]:
        """Fetch a JSON settings object and its updated_at timestamp by key."""

        def _read(conn: sqlite3.Connection) -> tuple[dict[str, Any] | None, str | None]:
            row = conn.execute(
                "SELECT value_json, updated_at FROM settings WHERE key = ?",
                (key,),
            ).fetchone()
            if row is None:
                return None, None
            return json.loads(row["value_json"]), row["updated_at"]

        return await self.run_read(_read)

    async def set_setting(self, key: str, value: dict[str, Any]) -> str:
        """Upsert a JSON settings object and return its updated_at timestamp."""
        now = utc_now_iso()
        serialized = json.dumps(value, ensure_ascii=False)

        def _write(conn: sqlite3.Connection) -> str:
            conn.execute(
                """
                INSERT INTO settings (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = excluded.updated_at
                """,
                (key, serialized, now),
            )
            return now

        return await self.run_write(_write)

    # --- Games registry helpers ---

    async def list_games(self) -> list[GameRecord]:
        """Return all registered games ordered by newest first."""

        def _read(conn: sqlite3.Connection) -> list[GameRecord]:
            rows = conn.execute(
                """
                SELECT id, slug, name, description, art_style_anchor,
                       cover_asset_id, created_at, updated_at
                FROM games
                ORDER BY created_at DESC, id DESC
                """
            ).fetchall()
            return [GameRecord.from_row(row) for row in rows]

        return await self.run_read(_read)

    async def get_game(self, game_id: str) -> GameRecord | None:
        """Return a single game registry record by UUID."""

        def _read(conn: sqlite3.Connection) -> GameRecord | None:
            row = conn.execute(
                """
                SELECT id, slug, name, description, art_style_anchor,
                       cover_asset_id, created_at, updated_at
                FROM games
                WHERE id = ?
                """,
                (game_id,),
            ).fetchone()
            return GameRecord.from_row(row) if row is not None else None

        return await self.run_read(_read)

    async def insert_game(self, record: GameRecord) -> GameRecord:
        """Insert a newly created game into the global registry."""

        def _write(conn: sqlite3.Connection) -> GameRecord:
            try:
                conn.execute(
                    """
                    INSERT INTO games (
                        id, slug, name, description, art_style_anchor,
                        cover_asset_id, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record.id,
                        record.slug,
                        record.name,
                        record.description,
                        record.art_style_anchor,
                        record.cover_asset_id,
                        record.created_at,
                        record.updated_at,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                if "games.slug" in str(exc) or "UNIQUE constraint failed: games.slug" in str(exc):
                    raise ConflictError(
                        f"游戏标识 slug '{record.slug}' 已被其他项目占用",
                        code="GAME_SLUG_CONFLICT",
                        details={"slug": record.slug},
                    ) from exc
                raise ConflictError(
                    "游戏项目记录已存在",
                    code="GAME_CONFLICT",
                ) from exc
            return record

        return await self.run_write(_write)

    async def update_game(self, game_id: str, updates: dict[str, Any]) -> GameRecord | None:
        """Update mutable fields of a game record and return the updated record."""
        allowed_columns = {
            "slug",
            "name",
            "description",
            "art_style_anchor",
            "cover_asset_id",
        }
        filtered = {k: v for k, v in updates.items() if k in allowed_columns}
        now = utc_now_iso()

        def _write(conn: sqlite3.Connection) -> GameRecord | None:
            existing = conn.execute(
                "SELECT id FROM games WHERE id = ?",
                (game_id,),
            ).fetchone()
            if existing is None:
                return None

            if filtered:
                set_clauses = [f"{col} = ?" for col in filtered]
                set_clauses.append("updated_at = ?")
                params = [*filtered.values(), now, game_id]
                try:
                    conn.execute(
                        f"UPDATE games SET {', '.join(set_clauses)} WHERE id = ?",
                        params,
                    )
                except sqlite3.IntegrityError as exc:
                    if "slug" in str(exc):
                        raise ConflictError(
                            f"游戏标识 slug '{filtered.get('slug')}' 已被其他项目占用",
                            code="GAME_SLUG_CONFLICT",
                            details={"slug": filtered.get("slug")},
                        ) from exc
                    raise ConflictError("更新游戏信息冲突", code="GAME_CONFLICT") from exc

            row = conn.execute(
                """
                SELECT id, slug, name, description, art_style_anchor,
                       cover_asset_id, created_at, updated_at
                FROM games
                WHERE id = ?
                """,
                (game_id,),
            ).fetchone()
            return GameRecord.from_row(row) if row is not None else None

        return await self.run_write(_write)

    async def delete_game(self, game_id: str) -> bool:
        """Delete a game from the global registry, returning True if a row was removed."""

        def _write(conn: sqlite3.Connection) -> bool:
            cursor = conn.execute("DELETE FROM games WHERE id = ?", (game_id,))
            return cursor.rowcount > 0

        return await self.run_write(_write)
