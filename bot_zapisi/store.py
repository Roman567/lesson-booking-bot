"""Выбор хранилища: Google Таблицы или локальный SQLite."""
from __future__ import annotations

import logging

from .config import Config
from .google_client import GoogleSheetsError
from .google_store import GoogleSheetsStore
from .sqlite_store import SQLiteStore

log = logging.getLogger(__name__)


def create_store(config: Config, backend: str | None = None):
    """Создаёт хранилище.

    backend: None — по config.resolved_storage_mode(); "local" — принудительно SQLite;
    "google" — принудительно Google Таблицы.
    """
    mode = (backend or config.resolved_storage_mode()).lower()
    if mode == "google":
        if not config.google_configured:
            raise GoogleSheetsError(
                "Для режима Google Таблиц укажите GOOGLE_SPREADSHEET_ID и GOOGLE_CREDENTIALS_FILE в .env."
            )
        store = GoogleSheetsStore(config)
        store.ensure_schema()
        log.info("Хранилище: Google Таблицы (spreadsheet_id=%s)", config.google_spreadsheet_id)
        return store

    store = SQLiteStore(config.db_path, timezone=config.timezone)
    if config.seed_demo:
        if store.seed_demo_if_empty():
            log.info("Локальное хранилище: загружено учебное расписание центра «Маяк».")
    log.info("Хранилище: локальная таблица SQLite (%s)", config.db_path)
    return store
