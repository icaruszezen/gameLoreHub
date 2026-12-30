"""Unit tests for global.db, GameContextManager, SQLite PRAGMAs, sqlite-vec, and isolation."""

from __future__ import annotations

import asyncio
import os
import sqlite3
import uuid
from pathlib import Path

import pytest
import sqlite_vec

from app.db.game_context import GameContextManager, validate_game_id
from app.db.global_db import GlobalDatabase
from app.errors import BadRequestError, NotFoundError


def _open_fds_under(target_dir: Path) -> list[str]:
    """Return open file descriptor targets pointing inside target_dir on Linux."""
    fd_dir = Path("/proc/self/fd")
    if not fd_dir.is_dir():
        return []
    prefix = str(target_dir.resolve())
    leaked: list[str] = []
    for entry in fd_dir.iterdir():
        try:
            resolved = os.readlink(entry)
        except OSError:
            continue
        if resolved.startswith(prefix):
            leaked.append(resolved)
    return leaked


def test_validate_game_id_rejects_traversal_and_invalid_formats() -> None:
    valid_id = str(uuid.uuid4())
    assert validate_game_id(valid_id) == valid_id

    invalid_ids = [
        "",
        "..",
        "../global.db",
        "..\\global.db",
        "genshin-impact",
        valid_id.upper(),
        f"{valid_id}/extra",
        f"/{valid_id}",
        f"{valid_id}\x00",
        "00000000-0000-0000-0000-00000000000g",
    ]
    for bad_id in invalid_ids:
        with pytest.raises(BadRequestError) as exc_info:
            validate_game_id(bad_id)
        assert exc_info.value.code == "INVALID_GAME_ID"


def test_symlink_escape_is_blocked(tmp_path: Path) -> None:
    manager = GameContextManager(tmp_path / "data")
    manager.ensure_root_dir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()

    fake_id = str(uuid.uuid4())
    (manager.games_root / fake_id).symlink_to(outside_dir)

    with pytest.raises(BadRequestError) as exc_info:
        manager.resolve_game_paths(fake_id)
    assert exc_info.value.code == "INVALID_GAME_ID"


def test_global_db_pragmas_and_tables(tmp_path: Path) -> None:
    async def _run() -> None:
        global_db = GlobalDatabase(tmp_path / "data")
        await global_db.initialize()
        try:
            def _inspect(conn: sqlite3.Connection) -> dict[str, object]:
                tables = {
                    row["name"]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    ).fetchall()
                }
                return {
                    "journal_mode": conn.execute("PRAGMA journal_mode;").fetchone()[0],
                    "busy_timeout": conn.execute("PRAGMA busy_timeout;").fetchone()[0],
                    "foreign_keys": conn.execute("PRAGMA foreign_keys;").fetchone()[0],
                    "synchronous": conn.execute("PRAGMA synchronous;").fetchone()[0],
                    "tables": tables,
                }

            info = await global_db.run_read(_inspect)
            assert str(info["journal_mode"]).lower() == "wal"
            assert info["busy_timeout"] == 5000
            assert info["foreign_keys"] == 1
            assert info["synchronous"] == 1  # NORMAL
            assert {"settings", "games"}.issubset(info["tables"])  # type: ignore[arg-type]
        finally:
            await global_db.close()

    asyncio.run(_run())


def test_knowledge_db_pragmas_schema_vec_and_isolation(tmp_path: Path) -> None:
    async def _run() -> None:
        manager = GameContextManager(tmp_path / "data")
        game_a = str(uuid.uuid4())
        game_b = str(uuid.uuid4())

        ctx_a = await manager.create_game_storage(game_id=game_a, game_name="Game A")
        ctx_b = await manager.create_game_storage(
            game_id=game_b,
            game_name="Game B",
            embedding_model="text-embedding-3-small",
            embedding_dim=4,
        )

        try:
            # Verify isolated folder structure on disk.
            for ctx in (ctx_a, ctx_b):
                assert ctx.paths.game_dir.is_dir()
                assert ctx.paths.db_path.is_file()
                assert ctx.paths.assets_dir.is_dir()
                assert ctx.paths.thumbs_dir.is_dir()
                assert ctx.paths.raw_docs_dir.is_dir()

            # Verify PRAGMAs, tables, FTS5, and sqlite-vec extension on Game A.
            def _inspect_db(conn: sqlite3.Connection) -> dict[str, object]:
                tables = {
                    row["name"]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    ).fetchall()
                }
                return {
                    "journal_mode": conn.execute("PRAGMA journal_mode;").fetchone()[0],
                    "busy_timeout": conn.execute("PRAGMA busy_timeout;").fetchone()[0],
                    "foreign_keys": conn.execute("PRAGMA foreign_keys;").fetchone()[0],
                    "synchronous": conn.execute("PRAGMA synchronous;").fetchone()[0],
                    "vec_version": conn.execute("SELECT vec_version();").fetchone()[0],
                    "tables": tables,
                }

            info_a = await ctx_a.run_read(_inspect_db)
            assert str(info_a["journal_mode"]).lower() == "wal"
            assert info_a["busy_timeout"] == 5000
            assert info_a["foreign_keys"] == 1
            assert info_a["synchronous"] == 1
            assert str(info_a["vec_version"]).startswith("v")

            expected_core_tables = {
                "meta",
                "entities",
                "entity_relations",
                "documents",
                "chunks",
                "chunks_fts",
                "assets",
                "asset_entities",
                "jobs",
            }
            assert expected_core_tables.issubset(info_a["tables"])  # type: ignore[arg-type]
            # Deferred vector tables when embedding_dim was not provided.
            assert "chunks_vec" not in info_a["tables"]  # type: ignore[operator]
            assert "assets_vec" not in info_a["tables"]  # type: ignore[operator]

            # Game B created with embedding_dim=4 should have vector tables ready immediately.
            stats_b = await ctx_b.read_stats()
            assert stats_b.vector_tables_ready is True
            assert stats_b.embedding_dim == 4
            assert stats_b.embedding_model == "text-embedding-3-small"

            # Verify real sqlite-vec write and cosine MATCH query on Game B.
            def _insert_and_query_vec(conn: sqlite3.Connection) -> list[tuple[str, float]]:
                vec = sqlite_vec.serialize_float32([1.0, 0.0, 0.0, 0.0])
                conn.execute(
                    "INSERT INTO chunks_vec(chunk_id, embedding) VALUES (?, ?)",
                    ("chunk-1", vec),
                )
                rows = conn.execute(
                    "SELECT chunk_id, distance FROM chunks_vec WHERE embedding MATCH ? AND k = 1",
                    (vec,),
                ).fetchall()
                return [(row["chunk_id"], float(row["distance"])) for row in rows]

            vec_hits = await ctx_b.run_write(_insert_and_query_vec)
            assert vec_hits == [("chunk-1", 0.0)]

            # Lazily initialize and then recreate vector tables on Game A.
            await ctx_a.ensure_vector_tables(embedding_dim=4, embedding_model="emb-v1")
            assert (await ctx_a.read_stats()).embedding_dim == 4
            await ctx_a.recreate_vector_tables(embedding_dim=8, embedding_model="emb-v2")
            stats_a_rebuilt = await ctx_a.read_stats()
            assert stats_a_rebuilt.embedding_dim == 8
            assert stats_a_rebuilt.embedding_model == "emb-v2"

            # Verify strict cross-game data isolation.
            await ctx_a.run_write(
                lambda conn: conn.execute(
                    """
                    INSERT INTO entities (id, type, name, created_at, updated_at)
                    VALUES (
                        'ent-a', 'character', '天命人',
                        '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'
                    )
                    """
                )
            )
            assert (await ctx_a.read_stats()).entity_count == 1
            assert (await ctx_b.read_stats()).entity_count == 0

            # Verify resolve_subpath prevents traversal.
            ok_asset = ctx_a.resolve_subpath("assets", "portrait.png")
            assert ok_asset == ctx_a.paths.assets_dir / "portrait.png"
            for bad_name in ("../knowledge.db", "sub/file.png", "..\\a.png", "", ".."):
                with pytest.raises(BadRequestError):
                    ctx_a.resolve_subpath("assets", bad_name)
        finally:
            await manager.close_all()

    asyncio.run(_run())


def test_per_game_write_lock_serializes_concurrent_writes(tmp_path: Path) -> None:
    async def _run() -> None:
        manager = GameContextManager(tmp_path / "data")
        game_id = str(uuid.uuid4())
        ctx = await manager.create_game_storage(game_id=game_id, game_name="Concurrency Test")

        try:
            async def _insert(idx: int) -> None:
                await ctx.run_write(
                    lambda conn: conn.execute(
                        """
                        INSERT INTO entities (id, type, name, created_at, updated_at)
                        VALUES (?, 'character', ?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')
                        """,
                        (f"ent-{idx}", f"Role {idx}"),
                    )
                )

            await asyncio.gather(*(_insert(i) for i in range(25)))
            assert (await ctx.read_stats()).entity_count == 25
        finally:
            await manager.close_all()

    asyncio.run(_run())


def test_delete_game_storage_invokes_cancel_hooks_and_leaks_zero_fds(tmp_path: Path) -> None:
    async def _run() -> None:
        manager = GameContextManager(tmp_path / "data")
        game_id = str(uuid.uuid4())
        ctx = await manager.create_game_storage(game_id=game_id, game_name="Disposable Game")
        game_dir = ctx.paths.game_dir

        hook_called = False

        async def _on_cancel() -> None:
            nonlocal hook_called
            hook_called = True

        ctx.register_cancel_hook(_on_cancel)

        # Perform writes & reads so WAL/SHM handles are definitely opened.
        await ctx.run_write(
            lambda conn: conn.execute(
                """
                INSERT INTO entities (id, type, name, created_at, updated_at)
                VALUES ('ent-1', 'scene', '花果山', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')
                """
            )
        )
        assert (await ctx.read_stats()).entity_count == 1

        await manager.delete_game_storage(game_id)

        assert hook_called is True
        assert ctx.is_closed is True
        assert not game_dir.exists()
        assert _open_fds_under(game_dir) == []

        with pytest.raises(NotFoundError) as exc_info:
            await manager.get_context(game_id)
        assert exc_info.value.code == "GAME_STORAGE_NOT_FOUND"

    asyncio.run(_run())
