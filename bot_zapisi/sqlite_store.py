"""Локальное хранилище (SQLite) — демо-режим и запасной вариант без Google Таблиц.

Атомарность записи обеспечивается транзакцией BEGIN IMMEDIATE:
проверка занятости и вставка записи происходят под одним замком.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, time
from pathlib import Path

from .demo_data import DEMO_TEMPLATES
from .models import (
    ACTIVE_STATUS,
    CANCELLED_STATUS,
    RESCHEDULED_STATUS,
    Booking,
    BookingResult,
    ExceptionWindow,
    Slot,
    Template,
    append_comment,
    new_booking_id,
)
from .schedule import (
    find_student_conflict,
    same_booking_conflict,
    teacher_conflict,
)
from .sessions import SessionStore
from .timeutil import format_ts, parse_date, parse_time


class SQLiteStore:
    mode = "local"

    def __init__(self, db_path: str | Path, timezone: str = "Europe/Moscow"):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.timezone = timezone
        self.sessions = SessionStore(self.db_path)
        self._init_schema()

    # ---------- подключение и схема ----------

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
                CREATE TABLE IF NOT EXISTS templates (
                    id TEXT PRIMARY KEY,
                    teacher TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    weekday INTEGER NOT NULL,
                    start TEXT NOT NULL,
                    end TEXT NOT NULL,
                    duration_min INTEGER NOT NULL DEFAULT 60,
                    format TEXT NOT NULL DEFAULT '',
                    price TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'работает'
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS exceptions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    date TEXT NOT NULL,
                    start TEXT,
                    end TEXT,
                    teacher TEXT NOT NULL DEFAULT '',
                    reason TEXT NOT NULL DEFAULT ''
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS bookings (
                    id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    date TEXT NOT NULL,
                    start TEXT NOT NULL,
                    duration_min INTEGER NOT NULL DEFAULT 60,
                    teacher TEXT NOT NULL,
                    subject TEXT NOT NULL DEFAULT '',
                    format TEXT NOT NULL DEFAULT '',
                    student_name TEXT NOT NULL,
                    phone TEXT NOT NULL,
                    chat_id TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'подтверждена',
                    updated_at TEXT NOT NULL DEFAULT '',
                    comment TEXT NOT NULL DEFAULT ''
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_bookings_chat ON bookings(chat_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_bookings_date ON bookings(date)")
        finally:
            conn.close()

    # ---------- сессии и профили ----------

    def get_session(self, chat_id):
        return self.sessions.get_session(chat_id)

    def save_session(self, chat_id, session: dict):
        self.sessions.save_session(chat_id, session)

    def clear_session(self, chat_id):
        self.sessions.clear_session(chat_id)

    def get_profile(self, chat_id):
        return self.sessions.get_profile(chat_id)

    def save_profile(self, chat_id, name: str, phone: str):
        self.sessions.save_profile(chat_id, name, phone)

    # ---------- чтение расписания ----------

    @staticmethod
    def _template_from_row(row: sqlite3.Row) -> Template:
        return Template(
            id=row["id"],
            teacher=row["teacher"],
            subject=row["subject"],
            weekday=int(row["weekday"]),
            start=parse_time(row["start"]) or time(0, 0),
            end=parse_time(row["end"]) or time(0, 0),
            duration_min=int(row["duration_min"] or 60),
            format=row["format"] or "",
            price=row["price"] or "",
            status=row["status"] or "работает",
        )

    @staticmethod
    def _exception_from_row(row: sqlite3.Row) -> ExceptionWindow:
        return ExceptionWindow(
            date=parse_date(row["date"]),
            start=parse_time(row["start"]) if row["start"] else None,
            end=parse_time(row["end"]) if row["end"] else None,
            teacher=row["teacher"] or "",
            reason=row["reason"] or "",
        )

    @staticmethod
    def _booking_from_row(row: sqlite3.Row) -> Booking:
        return Booking(
            id=row["id"],
            created_at=row["created_at"] or "",
            date=parse_date(row["date"]),
            start=parse_time(row["start"]) or time(0, 0),
            duration_min=int(row["duration_min"] or 60),
            teacher=row["teacher"] or "",
            subject=row["subject"] or "",
            format=row["format"] or "",
            student_name=row["student_name"] or "",
            phone=row["phone"] or "",
            chat_id=str(row["chat_id"] or ""),
            status=row["status"] or ACTIVE_STATUS,
            updated_at=row["updated_at"] or "",
            comment=row["comment"] or "",
            row=None,
        )

    def _select_templates(self, conn: sqlite3.Connection) -> list[Template]:
        rows = conn.execute("SELECT * FROM templates ORDER BY rowid").fetchall()
        return [self._template_from_row(r) for r in rows]

    def _select_exceptions(self, conn: sqlite3.Connection) -> list[ExceptionWindow]:
        rows = conn.execute("SELECT * FROM exceptions ORDER BY id").fetchall()
        result = []
        for r in rows:
            day = parse_date(r["date"])
            if day is None:
                continue
            result.append(self._exception_from_row(r))
        return result

    def _select_bookings(self, conn: sqlite3.Connection) -> list[Booking]:
        rows = conn.execute("SELECT * FROM bookings ORDER BY rowid").fetchall()
        result = []
        for r in rows:
            if parse_date(r["date"]) is None or parse_time(r["start"]) is None:
                continue
            result.append(self._booking_from_row(r))
        return result

    def snapshot(self) -> tuple[list[Template], list[ExceptionWindow], list[Booking]]:
        conn = self._connect()
        try:
            return (
                self._select_templates(conn),
                self._select_exceptions(conn),
                self._select_bookings(conn),
            )
        finally:
            conn.close()

    def list_templates(self) -> list[Template]:
        return self.snapshot()[0]

    def list_exceptions(self) -> list[ExceptionWindow]:
        return self.snapshot()[1]

    def list_bookings(self, active_only: bool = False) -> list[Booking]:
        bookings = self.snapshot()[2]
        if active_only:
            bookings = [b for b in bookings if b.is_active]
        return bookings

    def get_booking(self, booking_id: str) -> Booking | None:
        for booking in self.list_bookings():
            if booking.id == booking_id:
                return booking
        return None

    # ---------- наполнение и сброс ----------

    def replace_templates(self, templates: list[Template]) -> None:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM templates")
            conn.executemany(
                """
                INSERT INTO templates
                    (id, teacher, subject, weekday, start, end, duration_min, format, price, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        t.id, t.teacher, t.subject, int(t.weekday),
                        f"{t.start:%H:%M}", f"{t.end:%H:%M}", int(t.duration_min),
                        t.format, t.price, t.status,
                    )
                    for t in templates
                ],
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def replace_exceptions(self, exceptions: list[ExceptionWindow]) -> None:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM exceptions")
            conn.executemany(
                "INSERT INTO exceptions (date, start, end, teacher, reason) VALUES (?, ?, ?, ?, ?)",
                [
                    (
                        e.date.isoformat(),
                        f"{e.start:%H:%M}" if e.start else None,
                        f"{e.end:%H:%M}" if e.end else None,
                        e.teacher,
                        e.reason,
                    )
                    for e in exceptions
                ],
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def add_exception(self, window: ExceptionWindow) -> None:
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO exceptions (date, start, end, teacher, reason) VALUES (?, ?, ?, ?, ?)",
                (
                    window.date.isoformat(),
                    f"{window.start:%H:%M}" if window.start else None,
                    f"{window.end:%H:%M}" if window.end else None,
                    window.teacher,
                    window.reason,
                ),
            )
        finally:
            conn.close()

    def seed_demo_if_empty(self) -> bool:
        conn = self._connect()
        try:
            count = conn.execute("SELECT COUNT(*) AS n FROM templates").fetchone()["n"]
        finally:
            conn.close()
        if count:
            return False
        self.replace_templates(DEMO_TEMPLATES)
        return True

    def reset_all(self) -> None:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM bookings")
            conn.execute("DELETE FROM templates")
            conn.execute("DELETE FROM exceptions")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    # ---------- атомарные операции с записями ----------

    def atomic_book(
        self,
        slot: Slot,
        student_name: str,
        phone: str,
        chat_id: str | int,
        now: datetime,
    ) -> BookingResult:
        chat = str(chat_id)
        created = format_ts(now)
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            bookings = self._select_bookings(conn)
            exceptions = self._select_exceptions(conn)

            same = same_booking_conflict(slot, chat, bookings)
            if same:
                conn.execute("COMMIT")
                return BookingResult("already_booked", booking=same, existing=same)

            own = find_student_conflict(slot, chat, bookings)
            if own:
                conn.execute("COMMIT")
                return BookingResult("student_busy", existing=own)

            conflict = teacher_conflict(slot, bookings, exceptions)
            if conflict:
                conn.execute("COMMIT")
                existing = conflict if isinstance(conflict, Booking) else None
                return BookingResult("teacher_busy", existing=existing)

            existing_ids = {b.id for b in bookings}
            booking = Booking(
                id=new_booking_id(existing_ids),
                created_at=created,
                date=slot.date,
                start=slot.start,
                duration_min=slot.duration_min,
                teacher=slot.teacher,
                subject=slot.subject,
                format=slot.format,
                student_name=student_name,
                phone=phone,
                chat_id=chat,
                status=ACTIVE_STATUS,
                updated_at=created,
                comment="",
            )
            conn.execute(
                """
                INSERT INTO bookings
                    (id, created_at, date, start, duration_min, teacher, subject, format,
                     student_name, phone, chat_id, status, updated_at, comment)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    booking.id, booking.created_at, booking.date.isoformat(),
                    f"{booking.start:%H:%M}", booking.duration_min, booking.teacher,
                    booking.subject, booking.format, booking.student_name, booking.phone,
                    booking.chat_id, booking.status, booking.updated_at, booking.comment,
                ),
            )
            conn.execute("COMMIT")
            return BookingResult("booked", booking=booking)
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    def atomic_reschedule(
        self,
        booking_id: str,
        chat_id: str | int,
        new_slot: Slot,
        now: datetime,
    ) -> BookingResult:
        chat = str(chat_id)
        changed = format_ts(now)
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            bookings = self._select_bookings(conn)
            exceptions = self._select_exceptions(conn)
            old = next((b for b in bookings if b.id == booking_id), None)

            if old is None or str(old.chat_id) != chat:
                conn.execute("COMMIT")
                return BookingResult("not_found")
            if not old.is_active:
                conn.execute("COMMIT")
                return BookingResult("inactive", booking=old)

            others = [b for b in bookings if b.id != old.id]
            own = find_student_conflict(new_slot, chat, others)
            if own:
                conn.execute("COMMIT")
                return BookingResult("student_busy", booking=old, existing=own)

            conflict = teacher_conflict(new_slot, others, exceptions)
            if conflict:
                conn.execute("COMMIT")
                existing = conflict if isinstance(conflict, Booking) else None
                return BookingResult("teacher_busy", booking=old, existing=existing)

            existing_ids = {b.id for b in bookings}
            new_id = new_booking_id(existing_ids)
            new_booking = Booking(
                id=new_id,
                created_at=changed,
                date=new_slot.date,
                start=new_slot.start,
                duration_min=new_slot.duration_min,
                teacher=new_slot.teacher,
                subject=new_slot.subject,
                format=new_slot.format,
                student_name=old.student_name,
                phone=old.phone,
                chat_id=chat,
                status=ACTIVE_STATUS,
                updated_at=changed,
                comment=f"Перенос записи {old.id}",
            )
            old.status = RESCHEDULED_STATUS
            old.updated_at = changed
            old.comment = append_comment(old.comment, f"Перенесена в {new_id}")

            conn.execute(
                "UPDATE bookings SET status = ?, updated_at = ?, comment = ? WHERE id = ?",
                (old.status, old.updated_at, old.comment, old.id),
            )
            conn.execute(
                """
                INSERT INTO bookings
                    (id, created_at, date, start, duration_min, teacher, subject, format,
                     student_name, phone, chat_id, status, updated_at, comment)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_booking.id, new_booking.created_at, new_booking.date.isoformat(),
                    f"{new_booking.start:%H:%M}", new_booking.duration_min, new_booking.teacher,
                    new_booking.subject, new_booking.format, new_booking.student_name,
                    new_booking.phone, new_booking.chat_id, new_booking.status,
                    new_booking.updated_at, new_booking.comment,
                ),
            )
            # Если вставка не удалась, транзакция откатится целиком.
            conn.execute("COMMIT")
            return BookingResult("booked", booking=new_booking, previous=old)
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    def cancel_booking(self, booking_id: str, chat_id: str | int, now: datetime) -> BookingResult:
        chat = str(chat_id)
        changed = format_ts(now)
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            bookings = self._select_bookings(conn)
            old = next((b for b in bookings if b.id == booking_id), None)
            if old is None or str(old.chat_id) != chat:
                conn.execute("COMMIT")
                return BookingResult("not_found")
            if not old.is_active:
                conn.execute("COMMIT")
                return BookingResult("inactive", booking=old)

            old.status = CANCELLED_STATUS
            old.updated_at = changed
            old.comment = append_comment(old.comment, "Отменена учеником")
            conn.execute(
                "UPDATE bookings SET status = ?, updated_at = ?, comment = ? WHERE id = ?",
                (old.status, old.updated_at, old.comment, old.id),
            )
            conn.execute("COMMIT")
            return BookingResult("cancelled", booking=old)
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()
