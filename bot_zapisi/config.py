"""Настройки бота из переменных окружения / файла .env."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

BASE_DIR = Path(__file__).resolve().parent.parent


def _env(env: dict[str, str] | os._Environ, name: str, default: str = "") -> str:
    value = env.get(name)
    return default if value is None else str(value).strip()


def _env_int(env: dict[str, str] | os._Environ, name: str, default: int) -> int:
    raw = _env(env, name, "")
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_bool(env: dict[str, str] | os._Environ, name: str, default: bool) -> bool:
    raw = _env(env, name, "").lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "да", "on"}


def _resolve_path(value: str, default: Path) -> Path:
    if not value:
        return default
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = BASE_DIR / path
    return path


@dataclass
class Config:
    center_name: str = "Центр «Маяк»"
    center_contact: str = "@mayak_admin"
    center_address: str = "Москва, ул. Лесная, 7 (вход со двора)"
    timezone: str = "Europe/Moscow"

    horizon_days: int = 14
    min_lead_minutes: int = 60
    slot_page_size: int = 6
    alternatives_limit: int = 3

    base_dir: Path = BASE_DIR
    data_dir: Path = BASE_DIR / "data"
    db_path: Path = BASE_DIR / "data" / "bot.sqlite3"
    web_dir: Path = BASE_DIR / "web"

    storage_mode: str = "auto"  # auto | local | google
    google_spreadsheet_id: str = ""
    google_credentials_file: str = ""
    google_credentials_file_path: Path | None = None
    seed_demo: bool = True

    telegram_bot_token: str = ""
    admin_chat_id: str = ""

    web_host: str = "127.0.0.1"
    web_port: int = 8080

    @property
    def tzinfo(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def google_credentials_path(self) -> Path:
        if self.google_credentials_file_path is not None:
            return self.google_credentials_file_path
        return _resolve_path(self.google_credentials_file, BASE_DIR / "credentials" / "service_account.json")

    @property
    def google_configured(self) -> bool:
        return bool(self.google_spreadsheet_id and self.google_credentials_file)

    @property
    def google_ready(self) -> bool:
        return self.google_configured and self.google_credentials_path.is_file()

    def resolved_storage_mode(self) -> str:
        mode = (self.storage_mode or "auto").lower()
        if mode in {"local", "sqlite"}:
            return "local"
        if mode == "google":
            return "google"
        return "google" if self.google_ready else "local"

    @classmethod
    def from_env(cls, env: dict[str, str] | os._Environ | None = None) -> "Config":
        env = os.environ if env is None else env
        data_dir = _resolve_path(_env(env, "DATA_DIR", ""), BASE_DIR / "data")
        default_db = data_dir / "bot.sqlite3"
        db_path = _resolve_path(_env(env, "DB_PATH", ""), default_db)
        creds_file = _env(env, "GOOGLE_CREDENTIALS_FILE", "")
        creds_path = _resolve_path(creds_file, BASE_DIR / "credentials" / "service_account.json") if creds_file else None
        return cls(
            center_name=_env(env, "CENTER_NAME", "Центр «Маяк»"),
            center_contact=_env(env, "CENTER_CONTACT", "@mayak_admin"),
            center_address=_env(env, "CENTER_ADDRESS", "Москва, ул. Лесная, 7 (вход со двора)"),
            timezone=_env(env, "TZ", "Europe/Moscow"),
            horizon_days=max(1, _env_int(env, "HORIZON_DAYS", 14)),
            min_lead_minutes=max(0, _env_int(env, "MIN_LEAD_MINUTES", 60)),
            slot_page_size=max(1, min(12, _env_int(env, "SLOT_PAGE_SIZE", 6))),
            alternatives_limit=max(1, min(6, _env_int(env, "ALTERNATIVES_LIMIT", 3))),
            base_dir=BASE_DIR,
            data_dir=data_dir,
            db_path=db_path,
            web_dir=BASE_DIR / "web",
            storage_mode=_env(env, "STORAGE_MODE", "auto").lower() or "auto",
            google_spreadsheet_id=_env(env, "GOOGLE_SPREADSHEET_ID", ""),
            google_credentials_file=creds_file,
            google_credentials_file_path=creds_path,
            seed_demo=_env_bool(env, "SEED_DEMO", True),
            telegram_bot_token=_env(env, "TELEGRAM_BOT_TOKEN", ""),
            admin_chat_id=_env(env, "ADMIN_CHAT_ID", ""),
            web_host=_env(env, "WEB_HOST", "127.0.0.1") or "127.0.0.1",
            web_port=_env_int(env, "PORT", _env_int(env, "WEB_PORT", 8080)),
        )
