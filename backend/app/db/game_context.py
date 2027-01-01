"""Physical per-game directory isolation and SQLite connection lifecycle management."""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
import re
import shutil
import sqlite3
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, TypeVar

from app.db.knowledge_schema import (
    KnowledgeStats,
    ensure_vector_tables_sync,
    init_knowledge_schema_sync,
    migrate_knowledge_schema_sync,
    read_knowledge_stats_sync,
    recreate_vector_tables_sync,
    set_meta_sync,
)
from app.db.sqlite_utils import (
    WalCheckpointMode,
    checkpoint_wal_sync,
    close_sqlite_connection,
    open_sqlite_connection,
    run_in_transaction,
)
from app.errors import BadRequestError, ConflictError, NotFoundError
from app.schemas.settings import EmbeddingProtocol

logger = logging.getLogger("gamelorehub.game_context")

T = TypeVar("T")

GAME_ID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)

GameSubdir = Literal["assets", "thumbs", "rawDocs", "mmCache"]
CancelHook = Callable[[], Awaitable[None] | None]

WAL_AUTO_CHECKPOINT_BYTES = 8 * 1024 * 1024
WAL_AUTO_CHECKPOINT_WRITES = 64


def validate_game_id(game_id: str) -> str:
    """Validate that gameId is a strict canonical lowercase UUID with no path components."""
    if not isinstance(game_id, str) or not GAME_ID_RE.fullmatch(game_id):
        raise BadRequestError(
            "非法的 gameId 格式，必须为标准小写 UUID",
            code="INVALID_GAME_ID",
            details={"gameId": game_id},
        )
    return game_id


@dataclass(frozen=True, slots=True)
class GamePaths:
    """Resolved on-disk directory layout for a single game project."""

    game_dir: Path
    db_path: Path
    assets_dir: Path
    thumbs_dir: Path
    raw_docs_dir: Path
    mm_cache_dir: Path

    def subdir(self, name: GameSubdir) -> Path:
        mapping: dict[GameSubdir, Path] = {
            "assets": self.assets_dir,
            "thumbs": self.thumbs_dir,
            "rawDocs": self.raw_docs_dir,
            "mmCache": self.mm_cache_dir,
        }
        return mapping[name]


class GameContext:
    """Isolated runtime context for a single game's directory, lock, and knowledge.db."""

    def __init__(self, game_id: str, paths: GamePaths) -> None:
        self.game_id = game_id
        self.paths = paths
        self._write_lock = asyncio.Lock()
        self._write_conn_thread_lock = threading.Lock()
        self._write_conn: sqlite3.Connection | None = None
        self._active_reads = 0
        self._all_reads_done = asyncio.Event()
        self._all_reads_done.set()
        self._closed = False
        self._migrated = False
        self._writes_since_checkpoint = 0
        self._cancel_hooks: list[CancelHook] = []

    @property
    def write_lock(self) -> asyncio.Lock:
        """Per-game asyncio write lock serializing mutations to knowledge.db."""
        return self._write_lock

    @property
    def is_closed(self) -> bool:
        return self._closed

    def register_cancel_hook(self, hook: CancelHook) -> None:
        """Register a cancellation callback invoked when this game context is closed/deleted."""
        if hook not in self._cancel_hooks:
            self._cancel_hooks.append(hook)

    def unregister_cancel_hook(self, hook: CancelHook) -> None:
        """Unregister a previously registered cancellation callback."""
        try:
            self._cancel_hooks.remove(hook)
        except ValueError:
            pass

    def resolve_subpath(self, subdir: GameSubdir, filename: str) -> Path:
        """Resolve a file path strictly inside one of the game's subdirectories."""
        if (
            not filename
            or "/" in filename
            or "\\" in filename
            or "\x00" in filename
            or filename in (".", "..")
        ):
            raise BadRequestError(
                "非法的文件名，禁止包含路径分隔符或相对路径",
                code="INVALID_PATH",
                details={"filename": filename},
            )
        base_dir = self.paths.subdir(subdir).resolve()
        candidate = (base_dir / filename).resolve()
        if candidate.parent != base_dir or not candidate.is_relative_to(base_dir):
            raise BadRequestError(
                "目标文件路径超出游戏目录边界",
                code="INVALID_PATH",
                details={"subdir": subdir, "filename": filename},
            )
        return candidate

    async def run_read(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        """Run a read operation on knowledge.db with WAL & sqlite-vec enabled."""
        if self._closed:
            raise NotFoundError(
                "游戏项目上下文已关闭或已被删除",
                code="GAME_CONTEXT_CLOSED",
                details={"gameId": self.game_id},
            )
        if not self.paths.db_path.is_file():
            raise NotFoundError(
                "该游戏项目的知识库文件缺失",
                code="GAME_STORAGE_NOT_FOUND",
                details={"gameId": self.game_id},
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
        conn = open_sqlite_connection(self.paths.db_path, load_vec=True)
        try:
            return fn(conn)
        finally:
            close_sqlite_connection(conn, checkpoint_wal=False)

    async def run_write(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        """Run a write transaction on knowledge.db serialized by the per-game asyncio.Lock."""
        async with self._write_lock:
            if self._closed:
                raise NotFoundError(
                    "游戏项目上下文已关闭或已被删除",
                    code="GAME_CONTEXT_CLOSED",
                    details={"gameId": self.game_id},
                )
            if not self.paths.db_path.is_file():
                raise NotFoundError(
                    "该游戏项目的知识库文件缺失",
                    code="GAME_STORAGE_NOT_FOUND",
                    details={"gameId": self.game_id},
                )
            # Shield the worker-thread SQLite transaction so repeated cancellations of the
            # caller coroutine never release _write_lock while the thread still uses _write_conn.
            work = asyncio.ensure_future(asyncio.to_thread(self._execute_write_sync, fn))
            try:
                result = await asyncio.shield(work)
            except asyncio.CancelledError:
                while not work.done():
                    try:
                        await asyncio.shield(work)
                    except asyncio.CancelledError:
                        continue
                    except Exception:
                        break
                raise
            self._writes_since_checkpoint += 1
            if self._should_auto_checkpoint():
                self._writes_since_checkpoint = 0
                mode: WalCheckpointMode = "TRUNCATE" if self._active_reads == 0 else "PASSIVE"
                await asyncio.to_thread(self._checkpoint_wal_on_write_conn_sync, mode)
            return result

    def _should_auto_checkpoint(self) -> bool:
        if self._writes_since_checkpoint >= WAL_AUTO_CHECKPOINT_WRITES:
            return True
        wal_path = Path(f"{self.paths.db_path}-wal")
        try:
            if wal_path.is_file() and wal_path.stat().st_size >= WAL_AUTO_CHECKPOINT_BYTES:
                return True
        except OSError:
            pass
        return False

    def _checkpoint_wal_on_write_conn_sync(
        self,
        mode: WalCheckpointMode,
    ) -> tuple[int, int, int]:
        with self._write_conn_thread_lock:
            if self._write_conn is None:
                return 0, 0, 0
            try:
                return checkpoint_wal_sync(self._write_conn, mode=mode)
            except sqlite3.Error as exc:
                logger.debug(
                    "Ignoring WAL checkpoint(%s) error for game %s: %s",
                    mode,
                    self.game_id,
                    exc,
                )
                return 1, 0, 0

    async def checkpoint_wal(self, *, mode: WalCheckpointMode = "TRUNCATE") -> tuple[int, int, int]:
        """Flush WAL frames back into knowledge.db after bulk writes without blocking readers."""
        async with self._write_lock:
            if self._closed or not self.paths.db_path.is_file():
                return 0, 0, 0
            if self._write_conn is None:
                self._write_conn = open_sqlite_connection(self.paths.db_path, load_vec=True)
            effective_mode: WalCheckpointMode = (
                "PASSIVE" if mode == "TRUNCATE" and self._active_reads > 0 else mode
            )
            self._writes_since_checkpoint = 0
            return await asyncio.to_thread(
                self._checkpoint_wal_on_write_conn_sync,
                effective_mode,
            )

    async def ensure_migrated(self) -> None:
        """Ensure an existing knowledge.db has been upgraded to the current schema version."""
        if self._migrated:
            return
        async with self._write_lock:
            if self._migrated or self._closed or not self.paths.db_path.is_file():
                return

            def _migrate_sync() -> bool:
                with self._write_conn_thread_lock:
                    if self._write_conn is None:
                        self._write_conn = open_sqlite_connection(self.paths.db_path, load_vec=True)
                    return run_in_transaction(
                        self._write_conn,
                        lambda conn: migrate_knowledge_schema_sync(
                            conn,
                            raw_docs_dir=self.paths.raw_docs_dir,
                        ),
                    )

            upgraded = await asyncio.to_thread(_migrate_sync)
            self._migrated = True
            if upgraded:
                logger.info("Upgraded knowledge.db schema for game %s", self.game_id)

    def _execute_write_sync(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        with self._write_conn_thread_lock:
            if self._closed:
                raise NotFoundError(
                    "游戏项目上下文已关闭或已被删除",
                    code="GAME_CONTEXT_CLOSED",
                    details={"gameId": self.game_id},
                )
            if self._write_conn is None:
                self._write_conn = open_sqlite_connection(self.paths.db_path, load_vec=True)
            return run_in_transaction(self._write_conn, fn)

    async def initialize_schema(
        self,
        *,
        game_name: str,
        embedding_model: str | None = None,
        embedding_dim: int | None = None,
        embedding_protocol: EmbeddingProtocol | None = None,
    ) -> None:
        """Initialize the game's knowledge.db schema under the per-game write lock."""
        async with self._write_lock:
            if self._closed:
                raise NotFoundError(
                    "游戏项目上下文已关闭",
                    code="GAME_CONTEXT_CLOSED",
                    details={"gameId": self.game_id},
                )
            await asyncio.to_thread(
                self._init_schema_sync,
                game_name,
                embedding_model,
                embedding_dim,
                embedding_protocol,
            )
            self._migrated = True

    def _init_schema_sync(
        self,
        game_name: str,
        embedding_model: str | None,
        embedding_dim: int | None,
        embedding_protocol: EmbeddingProtocol | None,
    ) -> None:
        if self._write_conn is None:
            self._write_conn = open_sqlite_connection(self.paths.db_path, load_vec=True)
        init_knowledge_schema_sync(
            self._write_conn,
            game_id=self.game_id,
            game_name=game_name,
            embedding_model=embedding_model,
            embedding_dim=embedding_dim,
            embedding_protocol=embedding_protocol,
        )

    async def update_game_name_meta(self, game_name: str) -> None:
        """Keep knowledge.db meta.game_name in sync for self-describing folder backups."""
        await self.run_write(lambda conn: set_meta_sync(conn, "game_name", game_name))

    async def ensure_vector_tables(
        self,
        *,
        embedding_dim: int,
        embedding_model: str | None = None,
        embedding_protocol: EmbeddingProtocol | None = None,
    ) -> None:
        """Create sqlite-vec virtual tables if they were deferred at game creation time."""
        await self.run_write(
            lambda conn: ensure_vector_tables_sync(
                conn,
                embedding_dim=embedding_dim,
                embedding_model=embedding_model,
                embedding_protocol=embedding_protocol,
            )
        )

    async def recreate_vector_tables(
        self,
        *,
        embedding_dim: int,
        embedding_model: str | None = None,
        embedding_protocol: EmbeddingProtocol | None = None,
    ) -> None:
        """Drop and recreate sqlite-vec virtual tables for a new embedding vector space."""
        await self.run_write(
            lambda conn: recreate_vector_tables_sync(
                conn,
                embedding_dim=embedding_dim,
                embedding_model=embedding_model,
                embedding_protocol=embedding_protocol,
            )
        )

    async def read_stats(self) -> KnowledgeStats:
        """Read entity/document/chunk/asset counts and vector index metadata."""
        return await self.run_read(read_knowledge_stats_sync)

    def _close_write_conn_sync(self) -> None:
        with self._write_conn_thread_lock:
            conn = self._write_conn
            self._write_conn = None
            if conn is not None:
                close_sqlite_connection(conn, checkpoint_wal=True)

    async def close(self) -> None:
        """Cancel hooks, drain active operations, and release all SQLite file handles."""
        if self._closed and self._write_conn is None and self._active_reads == 0:
            return
        self._closed = True

        hooks = list(self._cancel_hooks)
        self._cancel_hooks.clear()
        for hook in hooks:
            try:
                outcome = hook()
                if inspect.isawaitable(outcome):
                    await outcome
            except Exception as exc:
                logger.warning(
                    "Cancel hook error while closing game %s: %s",
                    self.game_id,
                    exc,
                )

        async with self._write_lock:
            await self._all_reads_done.wait()
            await asyncio.to_thread(self._close_write_conn_sync)


class GameContextManager:
    """Central gatekeeper enforcing per-game physical directory isolation and handle lifecycle."""

    def __init__(self, data_dir: Path) -> None:
        self._data_dir = data_dir.resolve()
        self._games_root = self._data_dir / "games"
        self._manager_lock = asyncio.Lock()
        self._contexts: dict[str, GameContext] = {}
        self._deleting_ids: set[str] = set()

    @property
    def data_dir(self) -> Path:
        return self._data_dir

    @property
    def games_root(self) -> Path:
        return self._games_root

    def ensure_root_dir(self) -> None:
        """Ensure data/games directory exists."""
        self._games_root.mkdir(parents=True, exist_ok=True)

    def resolve_game_paths(self, game_id: str) -> GamePaths:
        """Validate gameId strictly and enforce realpath boundary under data/games/."""
        safe_id = validate_game_id(game_id)
        games_root_real = Path(os.path.realpath(self._games_root))
        raw_game_dir = games_root_real / safe_id

        if raw_game_dir.is_symlink():
            raise BadRequestError(
                "禁止使用符号链接作为游戏目录",
                code="INVALID_GAME_ID",
                details={"gameId": safe_id},
            )

        resolved_game_dir = Path(os.path.realpath(raw_game_dir))
        if (
            resolved_game_dir == games_root_real
            or resolved_game_dir.parent != games_root_real
            or not resolved_game_dir.is_relative_to(games_root_real)
        ):
            raise BadRequestError(
                "游戏目录路径越界",
                code="INVALID_GAME_ID",
                details={"gameId": safe_id},
            )

        return GamePaths(
            game_dir=resolved_game_dir,
            db_path=resolved_game_dir / "knowledge.db",
            assets_dir=resolved_game_dir / "assets",
            thumbs_dir=resolved_game_dir / "thumbs",
            raw_docs_dir=resolved_game_dir / "rawDocs",
            mm_cache_dir=resolved_game_dir / "mmCache",
        )

    def storage_exists(self, game_id: str) -> bool:
        """Return True if the game directory and knowledge.db both exist on disk."""
        paths = self.resolve_game_paths(game_id)
        return paths.game_dir.is_dir() and paths.db_path.is_file()

    async def create_game_storage(
        self,
        *,
        game_id: str,
        game_name: str,
        embedding_model: str | None = None,
        embedding_dim: int | None = None,
        embedding_protocol: EmbeddingProtocol | None = None,
    ) -> GameContext:
        """Create isolated directories and initialize knowledge.db for a new game."""
        paths = self.resolve_game_paths(game_id)
        async with self._manager_lock:
            if game_id in self._deleting_ids:
                raise ConflictError("该游戏项目正在删除中", code="GAME_DELETING")
            if game_id in self._contexts or paths.game_dir.exists():
                raise ConflictError(
                    "游戏目录已存在，无法重复创建",
                    code="GAME_STORAGE_EXISTS",
                    details={"gameId": game_id},
                )

            self.ensure_root_dir()
            ctx: GameContext | None = None
            try:
                await asyncio.to_thread(self._mkdirs_sync, paths)
                ctx = GameContext(game_id, paths)
                await ctx.initialize_schema(
                    game_name=game_name,
                    embedding_model=embedding_model,
                    embedding_dim=embedding_dim,
                    embedding_protocol=embedding_protocol,
                )
                self._contexts[game_id] = ctx
                return ctx
            except Exception:
                # Close any opened handle before rolling back the partial directory.
                if ctx is not None:
                    await ctx.close()
                await asyncio.to_thread(self._cleanup_dir_sync, paths.game_dir)
                raise

    @staticmethod
    def _mkdirs_sync(paths: GamePaths) -> None:
        paths.game_dir.mkdir(parents=True, exist_ok=False)
        paths.assets_dir.mkdir(parents=True, exist_ok=True)
        paths.thumbs_dir.mkdir(parents=True, exist_ok=True)
        paths.raw_docs_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _cleanup_dir_sync(game_dir: Path) -> None:
        if game_dir.exists():
            shutil.rmtree(game_dir, ignore_errors=False)

    async def get_context(self, game_id: str) -> GameContext:
        """Return an open GameContext for an existing game directory."""
        paths = self.resolve_game_paths(game_id)
        async with self._manager_lock:
            if game_id in self._deleting_ids:
                raise ConflictError(
                    "该游戏项目正在删除中",
                    code="GAME_DELETING",
                    details={"gameId": game_id},
                )
            existing = self._contexts.get(game_id)
            if existing is not None and not existing.is_closed:
                if not paths.db_path.is_file():
                    await existing.close()
                    self._contexts.pop(game_id, None)
                    raise NotFoundError(
                        "该游戏项目的知识库文件缺失",
                        code="GAME_STORAGE_NOT_FOUND",
                        details={"gameId": game_id},
                    )
                ctx = existing
            else:
                if not paths.game_dir.is_dir() or not paths.db_path.is_file():
                    raise NotFoundError(
                        "该游戏项目的独立存储目录或知识库文件不存在",
                        code="GAME_STORAGE_NOT_FOUND",
                        details={"gameId": game_id},
                    )
                ctx = GameContext(game_id, paths)
                self._contexts[game_id] = ctx

        await ctx.ensure_migrated()
        return ctx

    async def close_context(self, game_id: str) -> None:
        """Release cached handles for a single game without deleting files."""
        safe_id = validate_game_id(game_id)
        async with self._manager_lock:
            ctx = self._contexts.pop(safe_id, None)
        if ctx is not None:
            await ctx.close()

    async def delete_game_storage(self, game_id: str) -> None:
        """Close all SQLite handles/tasks and permanently delete data/games/<gameId>/."""
        paths = self.resolve_game_paths(game_id)
        async with self._manager_lock:
            if game_id in self._deleting_ids:
                raise ConflictError("该游戏项目正在删除中", code="GAME_DELETING")
            self._deleting_ids.add(game_id)
            ctx = self._contexts.pop(game_id, None)

        try:
            if ctx is not None:
                await ctx.close()
            if paths.game_dir.exists():
                await asyncio.to_thread(self._cleanup_dir_sync, paths.game_dir)
        finally:
            async with self._manager_lock:
                self._deleting_ids.discard(game_id)

    async def close_all(self) -> None:
        """Close all cached GameContexts cleanly (used on FastAPI shutdown)."""
        async with self._manager_lock:
            contexts = list(self._contexts.values())
            self._contexts.clear()
        for ctx in contexts:
            await ctx.close()
