"""Configuration loader for MoCi backend.

Safely loads `.env` from the repository root without overwriting existing
process environment variables, and constructs dynamic `Settings` from
`os.environ` so tests can override configuration cleanly via `monkeypatch`.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT_DIR / ".env"

_dotenv_loaded = False


def load_env_once() -> None:
    """Load `.env` into `os.environ` without overriding already-set variables."""
    global _dotenv_loaded
    if _dotenv_loaded:
        return
    if ENV_FILE.exists():
        load_dotenv(dotenv_path=ENV_FILE, override=False)
    _dotenv_loaded = True


def _parse_bool(raw: str | None) -> bool | None:
    if raw is None:
        return None
    v = raw.strip().lower()
    if v in ("1", "true", "yes", "on"):
        return True
    if v in ("0", "false", "no", "off"):
        return False
    return None


def _parse_int(raw: str | None, default: int) -> int:
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _parse_csv(raw: str | None, default: list[str]) -> list[str]:
    if raw is None or not raw.strip():
        return list(default)
    items = [item.strip() for item in raw.split(",") if item.strip()]
    return items if items else list(default)


DEFAULT_FALLBACK_MODELS = [
    "gemini-4-helium",
    "gemini-3.5-flash-lite",
    "gemini-2.5-flash",
]


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    db_path: Path
    cedict_path: Path
    backups_dir: Path
    web_dist_dir: Path
    env: str
    auth_enabled: bool
    passphrase_hash: str
    api_token: str
    cookie_secure: bool | None
    trusted_proxy_header: str
    session_ttl_days: int
    gemini_api_key: str
    gemini_model: str
    gemini_thinking_level: str
    gemini_fallback_models: list[str] = field(default_factory=lambda: list(DEFAULT_FALLBACK_MODELS))
    gemini_max_words_per_day: int = 500
    dropbox_refresh_token: str = ""
    dropbox_app_key: str = ""
    dropbox_app_secret: str = ""
    dropbox_vocab_path: str = "/Apps/KOReader/vocabulary_builder.sqlite3"
    dropbox_sync_interval_minutes: int = 15
    backup_key: str = ""

    @property
    def is_production(self) -> bool:
        return self.env.lower() == "production"

    @property
    def dropbox_configured(self) -> bool:
        return bool(
            self.dropbox_refresh_token.strip()
            and self.dropbox_app_key.strip()
            and self.dropbox_app_secret.strip()
        )

    @property
    def gemini_configured(self) -> bool:
        return bool(self.gemini_api_key.strip())


def get_settings() -> Settings:
    """Read current configuration from environment (loading `.env` once)."""
    load_env_once()

    raw_data_dir = os.environ.get("MOCI_DATA_DIR", "").strip()
    data_dir = Path(raw_data_dir).expanduser().resolve() if raw_data_dir else (ROOT_DIR / "data")
    db_path = data_dir / "moci.sqlite3"

    cedict_candidate = data_dir / "cedict_ts.u8"
    repo_cedict = ROOT_DIR / "data" / "cedict_ts.u8"
    cedict_path = cedict_candidate if cedict_candidate.exists() else (repo_cedict if repo_cedict.exists() else cedict_candidate)

    backups_dir = data_dir / "backups"
    web_dist_dir = ROOT_DIR / "web" / "dist"

    env = os.environ.get("MOCI_ENV", "development").strip().lower() or "development"

    auth_flag = _parse_bool(os.environ.get("MOCI_AUTH_ENABLED"))
    if auth_flag is None:
        auth_enabled = env == "production"
    else:
        auth_enabled = auth_flag

    cookie_secure = _parse_bool(os.environ.get("MOCI_COOKIE_SECURE"))

    return Settings(
        data_dir=data_dir,
        db_path=db_path,
        cedict_path=cedict_path,
        backups_dir=backups_dir,
        web_dist_dir=web_dist_dir,
        env=env,
        auth_enabled=auth_enabled,
        passphrase_hash=os.environ.get("MOCI_PASSPHRASE_HASH", "").strip(),
        api_token=os.environ.get("MOCI_API_TOKEN", "").strip(),
        cookie_secure=cookie_secure,
        trusted_proxy_header=os.environ.get("MOCI_TRUSTED_PROXY_HEADER", "").strip(),
        session_ttl_days=_parse_int(os.environ.get("MOCI_SESSION_TTL_DAYS"), 30),
        gemini_api_key=os.environ.get("GEMINI_API_KEY", "").strip(),
        gemini_model=os.environ.get("GEMINI_MODEL", "gemini-helium").strip() or "gemini-helium",
        gemini_thinking_level=os.environ.get("GEMINI_THINKING_LEVEL", "low").strip() or "low",
        gemini_fallback_models=_parse_csv(
            os.environ.get("GEMINI_FALLBACK_MODELS"),
            DEFAULT_FALLBACK_MODELS,
        ),
        gemini_max_words_per_day=_parse_int(os.environ.get("GEMINI_MAX_WORDS_PER_DAY"), 500),
        dropbox_refresh_token=os.environ.get("DROPBOX_REFRESH_TOKEN", "").strip(),
        dropbox_app_key=os.environ.get("DROPBOX_APP_KEY", "").strip(),
        dropbox_app_secret=os.environ.get("DROPBOX_APP_SECRET", "").strip(),
        dropbox_vocab_path=(
            os.environ.get("DROPBOX_VOCAB_PATH", "/Apps/KOReader/vocabulary_builder.sqlite3").strip()
            or "/Apps/KOReader/vocabulary_builder.sqlite3"
        ),
        dropbox_sync_interval_minutes=_parse_int(
            os.environ.get("DROPBOX_SYNC_INTERVAL_MINUTES"), 15
        ),
        backup_key=os.environ.get("MOCI_BACKUP_KEY", "").strip(),
    )
