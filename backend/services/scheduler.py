"""In-process background scheduler for Dropbox sync, daily SQLite backups, and token cleanup.

Runs inside the single `uvicorn --workers 1` FastAPI lifespan:
- Dropbox Kobo poll every `DROPBOX_SYNC_INTERVAL_MINUTES` (default 15m), only when
  Dropbox credentials are configured and not marked revoked.
- Daily WAL-safe SQLite backup via `backend.services.backup.create_backup`.
- Daily expired/revoked `auth_tokens` cleanup via `backend.auth.cleanup_expired_auth_tokens`.
"""

from __future__ import annotations

import asyncio
import logging
import weakref
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.auth import cleanup_expired_auth_tokens
from backend.config import get_settings
from backend.db import get_app_meta, get_read_conn, set_app_meta, write_transaction
from backend.services.backup import create_backup
from backend.services.dropbox_sync import (
    DropboxNotConfiguredError,
    SyncInProgressError,
    is_dropbox_token_revoked,
    sync_dropbox_kobo,
)

logger = logging.getLogger("moci.scheduler")

LAST_MAINTENANCE_DATE_KEY = "last_daily_maintenance_date"
DAILY_CHECK_INTERVAL_SECONDS = 3600  # Check hourly; run once per UTC date

_scheduler_tasks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, list[asyncio.Task[None]]] = (
    weakref.WeakKeyDictionary()
)


async def run_scheduled_dropbox_sync(*, db_path: Path | None = None) -> dict[str, Any] | None:
    """Execute one scheduled Dropbox sync tick if configured and token not revoked."""
    settings = get_settings()
    if not settings.dropbox_configured:
        return None
    if await is_dropbox_token_revoked(db_path):
        logger.debug("Skipping scheduled Dropbox sync: refresh token is marked revoked.")
        return None
    try:
        return await sync_dropbox_kobo(force=False, db_path=db_path)
    except (SyncInProgressError, DropboxNotConfiguredError):
        return None
    except Exception as exc:
        logger.exception("Scheduled Dropbox sync failed: %s", exc)
        return None


async def run_daily_maintenance(
    *,
    force: bool = False,
    db_path: Path | None = None,
    backups_dir: Path | None = None,
) -> dict[str, Any]:
    """Run daily WAL-safe SQLite backup and expired/revoked auth_tokens cleanup."""
    today = datetime.now(timezone.utc).date().isoformat()
    if not force:
        try:
            async with get_read_conn(db_path) as conn:
                last_date = await get_app_meta(conn, LAST_MAINTENANCE_DATE_KEY, "")
            if last_date == today:
                return {"skipped": True, "date": today}
        except Exception as exc:
            logger.warning("Could not read last maintenance date: %s", exc)

    backup_info: dict[str, Any] | None = None
    tokens_deleted = 0
    errors: list[str] = []

    settings = get_settings()
    target_db = db_path if db_path is not None else settings.db_path
    if target_db.exists():
        try:
            backup_info = await create_backup(db_path=target_db, backups_dir=backups_dir)
            logger.info("Daily SQLite backup complete: %s", backup_info.get("path"))
        except Exception as exc:
            logger.exception("Daily SQLite backup failed: %s", exc)
            errors.append(f"backup: {exc}")

    try:
        tokens_deleted = await cleanup_expired_auth_tokens()
        if tokens_deleted:
            logger.info("Cleaned up %d expired/revoked auth tokens.", tokens_deleted)
    except Exception as exc:
        logger.exception("Daily auth_tokens cleanup failed: %s", exc)
        errors.append(f"auth_cleanup: {exc}")

    if not errors:
        try:
            async with write_transaction(db_path) as wconn:
                await set_app_meta(wconn, LAST_MAINTENANCE_DATE_KEY, today)
        except Exception as exc:
            logger.warning("Failed to record last maintenance date: %s", exc)

    return {
        "skipped": False,
        "date": today,
        "backup": backup_info,
        "tokensDeleted": tokens_deleted,
        "errors": errors,
    }


async def _dropbox_poll_loop() -> None:
    while True:
        settings = get_settings()
        interval_sec = max(60, settings.dropbox_sync_interval_minutes * 60)
        try:
            await asyncio.sleep(interval_sec)
            await run_scheduled_dropbox_sync()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("Unexpected error in Dropbox poll loop: %s", exc)
            await asyncio.sleep(60)


async def _daily_maintenance_loop() -> None:
    # Short initial delay so server startup completes cleanly before running first daily check
    try:
        await asyncio.sleep(30)
    except asyncio.CancelledError:
        raise

    while True:
        try:
            await run_daily_maintenance(force=False)
            await asyncio.sleep(DAILY_CHECK_INTERVAL_SECONDS)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("Unexpected error in daily maintenance loop: %s", exc)
            await asyncio.sleep(300)


async def start_scheduler() -> None:
    """Start background Dropbox poll and daily maintenance tasks (idempotent per loop)."""
    loop = asyncio.get_running_loop()
    existing = _scheduler_tasks.get(loop)
    if existing and any(not t.done() for t in existing):
        return

    tasks = [
        loop.create_task(_dropbox_poll_loop(), name="moci-dropbox-scheduler"),
        loop.create_task(_daily_maintenance_loop(), name="moci-daily-maintenance"),
    ]
    _scheduler_tasks[loop] = tasks
    logger.info("Background scheduler started (Dropbox poll + daily backup & token cleanup).")


async def stop_scheduler() -> None:
    """Cancel and await all scheduler tasks cleanly."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    tasks = _scheduler_tasks.pop(loop, [])
    for task in tasks:
        if not task.done():
            task.cancel()
    for task in tasks:
        try:
            await task
        except asyncio.CancelledError:
            pass
    logger.info("Background scheduler stopped.")
