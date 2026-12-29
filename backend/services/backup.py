"""Online WAL-safe SQLite backup service with 7-daily + 4-weekly retention.

Implements SPEC §9.3:
- Uses `sqlite3.Connection.backup()` so live readers/writers proceed without `SQLITE_BUSY`.
- Gzips snapshots into `<data_dir>/backups/moci-YYYY-MM-DD.sqlite3.gz`.
- Retains 7 daily + 4 weekly snapshots locally.
- Provides `create_offsite_backup_copy()` which scrubs `auth_tokens` and optionally
  encrypts with `MOCI_BACKUP_KEY` (Fernet) before any off-site upload.
"""

from __future__ import annotations

import asyncio
import base64
import gzip
import hashlib
import os
import re
import shutil
import sqlite3
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet

from backend.config import get_settings

BACKUP_NAME_RE = re.compile(r"^moci-(\d{4}-\d{2}-\d{2})\.sqlite3\.gz$")


def _run_online_backup(src_path: Path, dst_path: Path) -> None:
    """Copy SQLite database using online backup API (safe under active WAL traffic)."""
    src_conn = sqlite3.connect(str(src_path), timeout=5.0)
    dst_conn = sqlite3.connect(str(dst_path), timeout=5.0)
    try:
        src_conn.execute("PRAGMA busy_timeout = 5000")
        src_conn.backup(dst_conn, pages=100, sleep=0.01)
    finally:
        dst_conn.close()
        src_conn.close()


def _gzip_file(src_path: Path, dst_gz_path: Path) -> None:
    tmp_gz = dst_gz_path.with_suffix(dst_gz_path.suffix + ".tmp")
    try:
        with src_path.open("rb") as f_in, gzip.open(tmp_gz, "wb", compresslevel=6) as f_out:
            shutil.copyfileobj(f_in, f_out, length=64 * 1024)
        os.replace(tmp_gz, dst_gz_path)
    finally:
        if tmp_gz.exists():
            tmp_gz.unlink(missing_ok=True)


def prune_backups(
    backups_dir: Path,
    *,
    keep_daily: int = 7,
    keep_weekly: int = 4,
) -> list[Path]:
    """Keep the newest `keep_daily` snapshots plus up to `keep_weekly` older weekly snapshots."""
    if not backups_dir.exists():
        return []

    dated_files: list[tuple[date, Path]] = []
    for p in backups_dir.iterdir():
        if not p.is_file():
            continue
        m = BACKUP_NAME_RE.match(p.name)
        if not m:
            continue
        try:
            d = date.fromisoformat(m.group(1))
        except ValueError:
            continue
        dated_files.append((d, p))

    # Newest first
    dated_files.sort(key=lambda item: item[0], reverse=True)

    keep: set[Path] = set()
    for _d, p in dated_files[:keep_daily]:
        keep.add(p)

    # For older snapshots, retain the newest snapshot from up to `keep_weekly` distinct ISO weeks
    kept_weeks: set[tuple[int, int]] = set()
    for d, p in dated_files[keep_daily:]:
        iso = d.isocalendar()
        week_key = (iso.year, iso.week)
        if week_key not in kept_weeks and len(kept_weeks) < keep_weekly:
            kept_weeks.add(week_key)
            keep.add(p)

    removed: list[Path] = []
    for _d, p in dated_files:
        if p not in keep:
            p.unlink(missing_ok=True)
            removed.append(p)
    return removed


def create_backup_sync(
    db_path: Path | None = None,
    backups_dir: Path | None = None,
    *,
    snapshot_date: date | None = None,
    keep_daily: int = 7,
    keep_weekly: int = 4,
) -> dict[str, Any]:
    """Create a WAL-safe gzipped daily snapshot and apply retention pruning."""
    settings = get_settings()
    src = db_path if db_path is not None else settings.db_path
    out_dir = backups_dir if backups_dir is not None else settings.backups_dir

    if not src.exists():
        raise FileNotFoundError(f"Database not found at {src}")

    out_dir.mkdir(parents=True, exist_ok=True)
    snap_date = snapshot_date or datetime.now(timezone.utc).date()
    out_path = out_dir / f"moci-{snap_date.isoformat()}.sqlite3.gz"

    fd, tmp_sqlite_str = tempfile.mkstemp(prefix=".moci-backup-", suffix=".sqlite3", dir=str(out_dir))
    os.close(fd)
    tmp_sqlite = Path(tmp_sqlite_str)
    try:
        _run_online_backup(src, tmp_sqlite)
        _gzip_file(tmp_sqlite, out_path)
    finally:
        tmp_sqlite.unlink(missing_ok=True)

    pruned = prune_backups(out_dir, keep_daily=keep_daily, keep_weekly=keep_weekly)
    return {
        "path": str(out_path),
        "date": snap_date.isoformat(),
        "sizeBytes": out_path.stat().st_size,
        "prunedCount": len(pruned),
    }


async def create_backup(
    db_path: Path | None = None,
    backups_dir: Path | None = None,
    *,
    snapshot_date: date | None = None,
    keep_daily: int = 7,
    keep_weekly: int = 4,
) -> dict[str, Any]:
    """Async wrapper running the online SQLite backup off the event loop."""
    return await asyncio.to_thread(
        create_backup_sync,
        db_path,
        backups_dir,
        snapshot_date=snapshot_date,
        keep_daily=keep_daily,
        keep_weekly=keep_weekly,
    )


def _derive_fernet(raw_key: str) -> Fernet:
    key_bytes = raw_key.strip().encode("utf-8")
    try:
        return Fernet(key_bytes)
    except Exception:
        digest = hashlib.sha256(key_bytes).digest()
        return Fernet(base64.urlsafe_b64encode(digest))


def create_offsite_backup_copy(
    db_path: Path | None = None,
    output_path: Path | None = None,
    *,
    scrub_tokens: bool = True,
    backup_key: str | None = None,
) -> Path:
    """Create a scrubbed (and optionally Fernet-encrypted) backup safe for off-site upload."""
    settings = get_settings()
    src = db_path if db_path is not None else settings.db_path
    key = backup_key if backup_key is not None else settings.backup_key

    out_dir = settings.backups_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    snap_date = datetime.now(timezone.utc).date().isoformat()
    suffix = ".sqlite3.gz.enc" if key else ".sqlite3.gz"
    target = output_path if output_path is not None else (out_dir / f"moci-offsite-{snap_date}{suffix}")
    target.parent.mkdir(parents=True, exist_ok=True)

    fd, tmp_sqlite_str = tempfile.mkstemp(prefix=".moci-offsite-", suffix=".sqlite3", dir=str(target.parent))
    os.close(fd)
    tmp_sqlite = Path(tmp_sqlite_str)
    tmp_gz = tmp_sqlite.with_suffix(".sqlite3.gz")
    try:
        _run_online_backup(src, tmp_sqlite)
        if scrub_tokens:
            conn = sqlite3.connect(str(tmp_sqlite))
            try:
                conn.execute("DELETE FROM auth_tokens")
                conn.commit()
            finally:
                conn.close()
        _gzip_file(tmp_sqlite, tmp_gz)
        if key:
            fernet = _derive_fernet(key)
            encrypted = fernet.encrypt(tmp_gz.read_bytes())
            tmp_enc = target.with_suffix(target.suffix + ".tmp")
            try:
                tmp_enc.write_bytes(encrypted)
                os.replace(tmp_enc, target)
            finally:
                tmp_enc.unlink(missing_ok=True)
        else:
            os.replace(tmp_gz, target)
    finally:
        tmp_sqlite.unlink(missing_ok=True)
        tmp_gz.unlink(missing_ok=True)

    return target


def decrypt_offsite_backup(encrypted_bytes: bytes, backup_key: str) -> bytes:
    """Decrypt a Fernet-encrypted off-site backup archive back to gzipped SQLite bytes."""
    return _derive_fernet(backup_key).decrypt(encrypted_bytes)
