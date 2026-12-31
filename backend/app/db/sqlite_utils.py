"""Shared SQLite connection configuration, sqlite-vec loading, and transaction helpers."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, TypeVar

import sqlite_vec

logger = logging.getLogger("gamelorehub.db")

T = TypeVar("T")

SQLITE_BUSY_TIMEOUT_MS = 5000
WalCheckpointMode = Literal["PASSIVE", "FULL", "RESTART", "TRUNCATE"]


def checkpoint_wal_sync(
    conn: sqlite3.Connection,
    *,
    mode: WalCheckpointMode = "PASSIVE",
) -> tuple[int, int, int]:
    """Run PRAGMA wal_checkpoint(<mode>) and return (busy, log_frames, checkpointed_frames)."""
    if mode not in ("PASSIVE", "FULL", "RESTART", "TRUNCATE"):
        mode = "PASSIVE"
    row = conn.execute(f"PRAGMA wal_checkpoint({mode});").fetchone()
    if row is None:
        return 0, 0, 0
    busy = int(row[0])
    log_frames = int(row[1])
    checkpointed = int(row[2])
    if log_frames > 0:
        logger.debug(
            "SQLite WAL checkpoint(%s): busy=%d log=%d checkpointed=%d",
            mode,
            busy,
            log_frames,
            checkpointed,
        )
    return busy, log_frames, checkpointed


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format with trailing Z."""
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def open_sqlite_connection(
    db_path: Path,
    *,
    load_vec: bool = False,
    check_same_thread: bool = False,
) -> sqlite3.Connection:
    """Open a SQLite connection enforcing WAL, busy_timeout, foreign keys, and optional vec0."""
    conn = sqlite3.connect(
        str(db_path),
        timeout=SQLITE_BUSY_TIMEOUT_MS / 1000.0,
        isolation_level=None,
        check_same_thread=check_same_thread,
    )
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute(f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS};")
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA synchronous = NORMAL;")

        if load_vec:
            conn.enable_load_extension(True)
            try:
                sqlite_vec.load(conn)
            finally:
                conn.enable_load_extension(False)
    except Exception:
        conn.close()
        raise

    return conn


def close_sqlite_connection(
    conn: sqlite3.Connection | None,
    *,
    checkpoint_wal: bool = False,
) -> None:
    """Safely checkpoint (optional) and close a SQLite connection."""
    if conn is None:
        return
    try:
        if checkpoint_wal:
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            except sqlite3.Error as exc:
                logger.debug("Ignoring WAL checkpoint error during close: %s", exc)
    finally:
        conn.close()


def run_in_transaction(
    conn: sqlite3.Connection,
    fn: Callable[[sqlite3.Connection], T],
) -> T:
    """Execute a callable inside an explicit BEGIN IMMEDIATE transaction."""
    conn.execute("BEGIN IMMEDIATE;")
    try:
        result = fn(conn)
        if conn.in_transaction:
            conn.execute("COMMIT;")
        return result
    except Exception:
        if conn.in_transaction:
            try:
                conn.execute("ROLLBACK;")
            except sqlite3.Error:
                pass
        raise
