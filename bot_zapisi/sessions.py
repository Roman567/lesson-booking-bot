"""Состояние диалогов и профили учеников (локальный SQLite).

Эти данные не дублируются в Google Таблицу: там хранится только расписание и записи.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_SESSION = {"state": "idle", "data": {}}


class SessionStore:
    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 10000")
        return conn

    def _init_schema(self) -> None:
        conn = self._connect()
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    chat_id TEXT PRIMARY KEY,
                    state TEXT NOT NULL DEFAULT 'idle',
                    data TEXT NOT NULL DEFAULT '{}',
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS profiles (
                    chat_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    phone TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
        finally:
            conn.close()

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    def get_session(self, chat_id: str | int) -> dict:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT state, data FROM sessions WHERE chat_id = ?", (str(chat_id),)
            ).fetchone()
        finally:
            conn.close()
        if not row:
            return {"state": "idle", "data": {}}
        try:
            data = json.loads(row["data"] or "{}")
            if not isinstance(data, dict):
                data = {}
        except json.JSONDecodeError:
            data = {}
        return {"state": row["state"] or "idle", "data": data}

    def save_session(self, chat_id: str | int, session: dict) -> None:
        state = str(session.get("state") or "idle")
        data = session.get("data") or {}
        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT INTO sessions (chat_id, state, data, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    state = excluded.state,
                    data = excluded.data,
                    updated_at = excluded.updated_at
                """,
                (str(chat_id), state, json.dumps(data, ensure_ascii=False), self._now()),
            )
        finally:
            conn.close()

    def clear_session(self, chat_id: str | int) -> None:
        conn = self._connect()
        try:
            conn.execute("DELETE FROM sessions WHERE chat_id = ?", (str(chat_id),))
        finally:
            conn.close()

    def get_profile(self, chat_id: str | int) -> dict | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT name, phone FROM profiles WHERE chat_id = ?", (str(chat_id),)
            ).fetchone()
        finally:
            conn.close()
        if not row:
            return None
        return {"name": row["name"], "phone": row["phone"]}

    def save_profile(self, chat_id: str | int, name: str, phone: str) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT INTO profiles (chat_id, name, phone, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    name = excluded.name,
                    phone = excluded.phone,
                    updated_at = excluded.updated_at
                """,
                (str(chat_id), name, phone, self._now()),
            )
        finally:
            conn.close()
