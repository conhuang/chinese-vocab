"""SQLite WAL connection management, serialized write transactions, and crash recovery."""

from __future__ import annotations

import asyncio
import sqlite3
import time
import weakref
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

import aiosqlite

from backend.config import get_settings

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"

# Per-event-loop asyncio.Lock so tests creating fresh event loops never hit
# "bound to a different event loop" errors while still strictly serializing
# writes within the single uvicorn --workers 1 process.
_loop_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
    weakref.WeakKeyDictionary()
)


def now_ms() -> int:
    """Return current UTC epoch time in milliseconds."""
    return int(time.time() * 1000)


def get_write_lock() -> asyncio.Lock:
    """Return the in-process asyncio.Lock for the running event loop."""
    loop = asyncio.get_running_loop()
    lock = _loop_locks.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _loop_locks[loop] = lock
    return lock


def get_db_path(db_path: Path | None = None) -> Path:
    path = db_path if db_path is not None else get_settings().db_path
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


async def _configure_connection(conn: aiosqlite.Connection) -> None:
    conn.row_factory = aiosqlite.Row
    await conn.execute("PRAGMA journal_mode = WAL")
    await conn.execute("PRAGMA synchronous = NORMAL")
    await conn.execute("PRAGMA foreign_keys = ON")
    await conn.execute("PRAGMA busy_timeout = 5000")


async def open_connection(db_path: Path | None = None) -> aiosqlite.Connection:
    """Open an aiosqlite connection with WAL, foreign keys, busy_timeout, and manual tx control."""
    path = get_db_path(db_path)
    conn = await aiosqlite.connect(str(path), isolation_level=None)
    await _configure_connection(conn)
    return conn


def open_sync_connection(db_path: Path | None = None) -> sqlite3.Connection:
    """Open a synchronous sqlite3 connection with matching MoCi PRAGMAs."""
    path = get_db_path(db_path)
    conn = sqlite3.connect(str(path), isolation_level=None, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


@asynccontextmanager
async def get_read_conn(db_path: Path | None = None) -> AsyncIterator[aiosqlite.Connection]:
    """Async context manager yielding a read connection."""
    conn = await open_connection(db_path)
    try:
        yield conn
    finally:
        await conn.close()


@asynccontextmanager
async def write_transaction(db_path: Path | None = None) -> AsyncIterator[aiosqlite.Connection]:
    """Acquire the in-process write lock and execute inside `BEGIN IMMEDIATE`."""
    lock = get_write_lock()
    async with lock:
        conn = await open_connection(db_path)
        try:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                if conn.in_transaction:
                    await conn.execute("ROLLBACK")
                raise
            else:
                if conn.in_transaction:
                    await conn.execute("COMMIT")
        finally:
            await conn.close()


async def get_app_meta(
    conn: aiosqlite.Connection, key: str, default: str | None = None
) -> str | None:
    cur = await conn.execute("SELECT value FROM app_meta WHERE key = ?", (key,))
    row = await cur.fetchone()
    return str(row["value"]) if row is not None else default


async def set_app_meta(conn: aiosqlite.Connection, key: str, value: str) -> None:
    await conn.execute(
        "INSERT INTO app_meta (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, str(value)),
    )


async def get_dataset_version(conn: aiosqlite.Connection) -> int:
    raw = await get_app_meta(conn, "dataset_version", "1")
    try:
        return int(raw or "1")
    except ValueError:
        return 1


async def increment_dataset_version(conn: aiosqlite.Connection) -> int:
    """Increment `app_meta['dataset_version']` atomically inside an active write transaction."""
    current = await get_dataset_version(conn)
    new_version = current + 1
    await set_app_meta(conn, "dataset_version", str(new_version))
    return new_version


async def next_word_seq(conn: aiosqlite.Connection) -> int:
    """Return max(seq) + 1 for newly captured words."""
    cur = await conn.execute("SELECT COALESCE(MAX(seq), 0) AS max_seq FROM words")
    row = await cur.fetchone()
    return int(row["max_seq"]) + 1


async def init_db(db_path: Path | None = None) -> dict[str, int]:
    """Initialize schema DDL and run startup crash recovery.

    Returns counts of recovered rows:
      `words_reset`, `contexts_reset`, `sync_runs_failed`.
    """
    path = get_db_path(db_path)
    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")

    # Apply idempotent DDL
    conn = await open_connection(path)
    try:
        await conn.executescript(schema_sql)
        # Re-assert PRAGMAs after executescript
        await _configure_connection(conn)
    finally:
        await conn.close()

    # Startup crash recovery inside a serialized write transaction
    ts = now_ms()
    async with write_transaction(path) as wconn:
        c1 = await wconn.execute(
            "UPDATE words SET enrichment_status = 'pending', updated_at = ? "
            "WHERE enrichment_status = 'enriching'",
            (ts,),
        )
        words_reset = c1.rowcount or 0

        c2 = await wconn.execute(
            "UPDATE word_contexts SET context_enrichment_status = 'pending' "
            "WHERE context_enrichment_status = 'enriching'"
        )
        contexts_reset = c2.rowcount or 0

        c3 = await wconn.execute(
            "UPDATE sync_runs "
            "SET status = 'failed', "
            "    error_message = 'Interrupted by server restart', "
            "    finished_at = ? "
            "WHERE status = 'running'",
            (ts,),
        )
        sync_runs_failed = c3.rowcount or 0

    return {
        "words_reset": words_reset,
        "contexts_reset": contexts_reset,
        "sync_runs_failed": sync_runs_failed,
    }


def init_db_sync(db_path: Path | None = None) -> None:
    """Synchronous schema initialization helper for CLI scripts (`migrate_phase1.py`)."""
    path = get_db_path(db_path)
    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    conn = open_sync_connection(path)
    try:
        conn.executescript(schema_sql)
    finally:
        conn.close()
