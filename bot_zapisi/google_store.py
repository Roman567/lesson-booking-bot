"""Хранилище в Google Таблицах: листы «Расписание», «Исключения», «Записи».

Порядок колонок фиксирован (см. HEADERS_*). Записи добавляются атомарно
с точки зрения процесса бота: проверка → append → контрольная перечитка →
автоотмена дубля, если время успели занять параллельно.
"""
from __future__ import annotations

import logging
import re
import threading
from datetime import datetime, time

from .config import Config
from .demo_data import DEMO_TEMPLATES
from .google_client import GoogleSheetsClient, GoogleSheetsError, a1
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
from .timeutil import (
    WEEKDAY_SHORT,
    clean_text,
    format_ts,
    parse_date,
    parse_int,
    parse_time,
    parse_weekday,
)

log = logging.getLogger(__name__)

SCHEDULE_SHEET = "Расписание"
EXCEPTIONS_SHEET = "Исключения"
BOOKINGS_SHEET = "Записи"

HEADERS_SCHEDULE = [
    "ID", "Педагог", "Предмет", "День_недели", "Начало", "Конец",
    "Длительность_мин", "Формат", "Стоимость", "Статус",
]
HEADERS_EXCEPTIONS = ["Дата", "Время", "Педагог", "Причина"]
HEADERS_BOOKINGS = [
    "ID", "Создана", "Дата_занятия", "Время", "Длительность_мин", "Педагог",
    "Предмет", "Формат", "Ученик", "Телефон", "Telegram_ID", "Статус",
    "Обновлено", "Комментарий",
]
SCHEMA_HEADERS: dict[str, list[str]] = {
    SCHEDULE_SHEET: HEADERS_SCHEDULE,
    EXCEPTIONS_SHEET: HEADERS_EXCEPTIONS,
    BOOKINGS_SHEET: HEADERS_BOOKINGS,
}

RANGE_SCHEDULE = a1(SCHEDULE_SHEET, "A1:J5000")
RANGE_EXCEPTIONS = a1(EXCEPTIONS_SHEET, "A1:D5000")
RANGE_BOOKINGS = a1(BOOKINGS_SHEET, "A1:N5000")

_ALL_DAY_TOKENS = {"", "весь день", "целый день", "круглый день", "all", "day", "*"}
_RANGE_SPLIT = re.compile(r"\s*[-–—]\s*")


def _cell(row: list, index: int, default: str = "") -> str:
    if index < len(row):
        value = clean_text(row[index])
        return value if value != "" else default
    return default


def _normalize_chat_id(value: object) -> str:
    text = clean_text(value)
    if re.fullmatch(r"-?\d+\.0", text):
        text = text[:-2]
    return text


def parse_exception_time(value: object) -> tuple[time | None, time | None, bool] | None:
    """Возвращает (start, end, is_point) или None, если строку не разобрать.

    Пусто / «весь день» → (None, None, False) — блокируется весь день.
    «16:00» → (16:00, 16:00, True) — точка внутри слота.
    «12:00–14:00» → (12:00, 14:00, False) — интервал.
    """
    text = clean_text(value).lower().replace("ё", "е")
    if text in _ALL_DAY_TOKENS:
        return (None, None, False)
    parts = _RANGE_SPLIT.split(text)
    if len(parts) == 2:
        start, end = parse_time(parts[0]), parse_time(parts[1])
        if start is None or end is None or end <= start:
            return None
        return (start, end, False)
    point = parse_time(text)
    if point is None:
        return None
    return (point, point, True)


def templates_to_rows(templates: list[Template]) -> list[list[str]]:
    return [
        [
            t.id, t.teacher, t.subject, WEEKDAY_SHORT[t.weekday % 7], f"{t.start:%H:%M}",
            f"{t.end:%H:%M}", str(t.duration_min), t.format, t.price, t.status,
        ]
        for t in templates
    ]


def booking_to_row(b: Booking) -> list[str]:
    return [
        b.id, b.created_at, b.date.isoformat(), f"{b.start:%H:%M}",
        str(b.duration_min), b.teacher, b.subject, b.format, b.student_name,
        b.phone, str(b.chat_id), b.status, b.updated_at, b.comment,
    ]


class GoogleSheetsStore:
    mode = "google"

    def __init__(self, config: Config, client: GoogleSheetsClient | None = None):
        self.config = config
        self.client = client or GoogleSheetsClient(
            config.google_spreadsheet_id,
            credentials_file=config.google_credentials_path,
        )
        self.sessions = SessionStore(config.db_path)
        self._lock = threading.RLock()
        self._schema_ready = False

    # ---------- сессии и профили (локально) ----------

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

    # ---------- схема ----------

    def ensure_schema(self) -> None:
        self.client.ensure_schema(SCHEMA_HEADERS)
        self._schema_ready = True

    def _ensure_schema_once(self) -> None:
        if not self._schema_ready:
            self.ensure_schema()

    # ---------- парсинг листов ----------

    @staticmethod
    def _parse_templates(rows: list[list[str]]) -> list[Template]:
        result: list[Template] = []
        seen: set[str] = set()
        for index, row in enumerate(rows, start=2):
            if not any(str(c).strip() for c in row):
                continue
            teacher = _cell(row, 1)
            subject = _cell(row, 2)
            weekday = parse_weekday(_cell(row, 3))
            start = parse_time(_cell(row, 4))
            end = parse_time(_cell(row, 5))
            duration = parse_int(_cell(row, 6), 60) or 60
            rid = _cell(row, 0) or f"auto-{index}"
            if rid in seen:
                rid = f"{rid}-{index}"
            if not teacher or not subject or weekday is None or start is None or end is None:
                log.warning("Лист «%s», строка %s пропущена: не хватает данных.", SCHEDULE_SHEET, index)
                continue
            if end <= start:
                log.warning("Лист «%s», строка %s пропущена: конец раньше начала.", SCHEDULE_SHEET, index)
                continue
            seen.add(rid)
            result.append(
                Template(
                    id=rid,
                    teacher=teacher,
                    subject=subject,
                    weekday=weekday,
                    start=start,
                    end=end,
                    duration_min=duration,
                    format=_cell(row, 7),
                    price=_cell(row, 8),
                    status=_cell(row, 9, "работает"),
                )
            )
        return result

    @staticmethod
    def _parse_exceptions(rows: list[list[str]]) -> list[ExceptionWindow]:
        result: list[ExceptionWindow] = []
        for index, row in enumerate(rows, start=2):
            if not any(str(c).strip() for c in row):
                continue
            day = parse_date(_cell(row, 0))
            parsed_time = parse_exception_time(_cell(row, 1))
            if day is None or parsed_time is None:
                log.warning("Лист «%s», строка %s пропущена: проверьте дату и время.", EXCEPTIONS_SHEET, index)
                continue
            start, end, _is_point = parsed_time
            result.append(
                ExceptionWindow(
                    date=day,
                    start=start,
                    end=end,
                    teacher=_cell(row, 2),
                    reason=_cell(row, 3),
                )
            )
        return result

    @staticmethod
    def _parse_bookings(rows: list[list[str]]) -> list[Booking]:
        result: list[Booking] = []
        for index, row in enumerate(rows, start=2):
            if not any(str(c).strip() for c in row):
                continue
            day = parse_date(_cell(row, 2))
            start = parse_time(_cell(row, 3))
            teacher = _cell(row, 5)
            if day is None or start is None or not teacher:
                log.warning("Лист «%s», строка %s пропущена: проверьте дату, время и педагога.", BOOKINGS_SHEET, index)
                continue
            duration = parse_int(_cell(row, 4), 60) or 60
            result.append(
                Booking(
                    id=_cell(row, 0) or f"ROW{index}",
                    created_at=_cell(row, 1),
                    date=day,
                    start=start,
                    duration_min=duration,
                    teacher=teacher,
                    subject=_cell(row, 6),
                    format=_cell(row, 7),
                    student_name=_cell(row, 8),
                    phone=_cell(row, 9),
                    chat_id=_normalize_chat_id(row[10] if 10 < len(row) else ""),
                    status=_cell(row, 11, ACTIVE_STATUS),
                    updated_at=_cell(row, 12),
                    comment=_cell(row, 13),
                    row=index,
                )
            )
        return result

    def _snapshot_raw(self) -> tuple[list[list[str]], list[list[str]], list[list[str]]]:
        self._ensure_schema_once()
        raw = self.client.batch_get([RANGE_SCHEDULE, RANGE_EXCEPTIONS, RANGE_BOOKINGS])
        schedule_rows = raw[0][1:] if raw and len(raw) > 0 else []
        exception_rows = raw[1][1:] if raw and len(raw) > 1 else []
        booking_rows = raw[2][1:] if raw and len(raw) > 2 else []
        return schedule_rows, exception_rows, booking_rows

    def _bookings_exceptions_raw(self) -> tuple[list[list[str]], list[list[str]]]:
        self._ensure_schema_once()
        raw = self.client.batch_get([RANGE_EXCEPTIONS, RANGE_BOOKINGS])
        exception_rows = raw[0][1:] if raw and len(raw) > 0 else []
        booking_rows = raw[1][1:] if raw and len(raw) > 1 else []
        return booking_rows, exception_rows

    def _fetch_bookings(self) -> list[Booking]:
        values = self.client.get_values(RANGE_BOOKINGS)
        return self._parse_bookings(values[1:] if values else [])

    # ---------- чтение ----------

    def snapshot(self) -> tuple[list[Template], list[ExceptionWindow], list[Booking]]:
        schedule_rows, exception_rows, booking_rows = self._snapshot_raw()
        return (
            self._parse_templates(schedule_rows),
            self._parse_exceptions(exception_rows),
            self._parse_bookings(booking_rows),
        )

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

    # ---------- инициализация демо-расписания ----------

    def seed_demo(self, force: bool = False) -> bool:
        """Заполняет лист «Расписание» учебными данными.

        Без force — только если лист пуст. С force — очищает данные на трёх листах
        (шапки остаются) и заново записывает демо-расписание.
        """
        self.ensure_schema()
        schedule_rows = self.client.get_values(RANGE_SCHEDULE)
        has_schedule = any(any(str(c).strip() for c in row) for row in schedule_rows[1:])
        if has_schedule and not force:
            return False
        if force:
            self.client.clear_values(a1(SCHEDULE_SHEET, "A2:J5000"))
            self.client.clear_values(a1(EXCEPTIONS_SHEET, "A2:D5000"))
            self.client.clear_values(a1(BOOKINGS_SHEET, "A2:N5000"))
        rows = templates_to_rows(DEMO_TEMPLATES)
        last_row = len(rows) + 1
        self.client.update_values(a1(SCHEDULE_SHEET, f"A2:J{last_row}"), rows)
        return True

    # ---------- запись в лист «Записи» ----------

    def _append_booking_row(self, booking: Booking) -> None:
        self.client.append_values(a1(BOOKINGS_SHEET, "A1:N1"), [booking_to_row(booking)])

    def _update_booking_row(self, booking: Booking) -> None:
        if booking.row is None:
            raise GoogleSheetsError(f"Не известна строка листа для записи {booking.id}.")
        last_col = "N"
        self.client.update_values(
            a1(BOOKINGS_SHEET, f"A{booking.row}:{last_col}{booking.row}"),
            [booking_to_row(booking)],
        )

    def _resolve_conflicts(self, bookings: list[Booking], now: datetime) -> list[str]:
        """Гарантия от двойной записи: при пересечении у педагога остаётся более ранняя строка.

        Вызывается только после добавления/переноса записи. Более поздняя активная
        запись помечается «отменена» с комментарием.
        """
        changed = format_ts(now)
        accepted: list[Booking] = []
        cancelled: list[str] = []
        for booking in bookings:
            if not booking.is_active:
                continue
            conflict = next(
                (
                    a for a in accepted
                    if a.teacher_key == booking.teacher_key and a.overlaps_booking(booking)
                ),
                None,
            )
            if conflict is None:
                accepted.append(booking)
                continue
            booking.status = CANCELLED_STATUS
            booking.updated_at = changed
            booking.comment = append_comment(booking.comment, "Автоотмена: время педагога уже занято")
            self._update_booking_row(booking)
            cancelled.append(booking.id)
            log.warning(
                "Дубль записи %s (педагог %s, %s %s) автоотменён в пользу %s",
                booking.id, booking.teacher, booking.date, booking.start, conflict.id,
            )
        return cancelled

    @staticmethod
    def _next_id(bookings: list[Booking]) -> str:
        return new_booking_id({b.id for b in bookings})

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
        with self._lock:
            booking_rows, exception_rows = self._bookings_exceptions_raw()
            bookings = self._parse_bookings(booking_rows)
            exceptions = self._parse_exceptions(exception_rows)

            same = same_booking_conflict(slot, chat, bookings)
            if same:
                return BookingResult("already_booked", booking=same, existing=same)

            own = find_student_conflict(slot, chat, bookings)
            if own:
                return BookingResult("student_busy", existing=own)

            conflict = teacher_conflict(slot, bookings, exceptions)
            if conflict:
                existing = conflict if isinstance(conflict, Booking) else None
                return BookingResult("teacher_busy", existing=existing)

            booking = Booking(
                id=self._next_id(bookings),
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
            self._append_booking_row(booking)

            # Контрольная перечитка: если параллельный процесс успел занять время,
            # более поздняя строка (наша) будет автоматически отменена.
            fresh_bookings = self._fetch_bookings()
            self._resolve_conflicts(fresh_bookings, now)
            fresh = next((b for b in fresh_bookings if b.id == booking.id), None)
            if fresh is None:
                raise GoogleSheetsError(
                    f"Запись {booking.id} не найдена в таблице после добавления. Проверьте лист «{BOOKINGS_SHEET}»."
                )
            if fresh.is_active:
                return BookingResult("booked", booking=fresh)

            winner = next(
                (
                    b for b in fresh_bookings
                    if b.is_active and b.teacher_key == slot.teacher_key and b.overlaps_slot(slot)
                ),
                None,
            )
            return BookingResult("teacher_busy", existing=winner or fresh)

    def atomic_reschedule(
        self,
        booking_id: str,
        chat_id: str | int,
        new_slot: Slot,
        now: datetime,
    ) -> BookingResult:
        chat = str(chat_id)
        changed = format_ts(now)
        with self._lock:
            booking_rows, exception_rows = self._bookings_exceptions_raw()
            bookings = self._parse_bookings(booking_rows)
            exceptions = self._parse_exceptions(exception_rows)
            old = next((b for b in bookings if b.id == booking_id), None)

            if old is None or str(old.chat_id) != chat:
                return BookingResult("not_found")
            if not old.is_active:
                return BookingResult("inactive", booking=old)

            others = [b for b in bookings if b.id != old.id]
            own = find_student_conflict(new_slot, chat, others)
            if own:
                return BookingResult("student_busy", booking=old, existing=own)

            conflict = teacher_conflict(new_slot, others, exceptions)
            if conflict:
                existing = conflict if isinstance(conflict, Booking) else None
                return BookingResult("teacher_busy", booking=old, existing=existing)

            new_id = self._next_id(bookings)
            saved_comment = old.comment
            saved_updated = old.updated_at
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
            self._update_booking_row(old)
            self._append_booking_row(new_booking)

            fresh_bookings = self._fetch_bookings()
            self._resolve_conflicts(fresh_bookings, now)
            fresh_new = next((b for b in fresh_bookings if b.id == new_id), None)
            fresh_old = next((b for b in fresh_bookings if b.id == old.id), None)

            if fresh_new is not None and fresh_new.is_active:
                return BookingResult("booked", booking=fresh_new, previous=fresh_old)

            # Перенос не состоялся (время перехватили) — возвращаем старую запись в силу.
            if fresh_old is not None:
                fresh_old.status = ACTIVE_STATUS
                fresh_old.updated_at = saved_updated or changed
                fresh_old.comment = saved_comment
                self._update_booking_row(fresh_old)
                # Пока старая запись была неактивна, кто-то мог занять её время.
                # Контрольная перечитка не даст оставить два активных дубля.
                after_rollback = self._fetch_bookings()
                self._resolve_conflicts(after_rollback, now)
                fresh_old = next((b for b in after_rollback if b.id == old.id), fresh_old)
            winner = next(
                (
                    b for b in fresh_bookings
                    if b.is_active and b.teacher_key == new_slot.teacher_key and b.overlaps_slot(new_slot)
                ),
                None,
            )
            return BookingResult("teacher_busy", existing=winner, booking=fresh_old, previous=fresh_old)

    def cancel_booking(self, booking_id: str, chat_id: str | int, now: datetime) -> BookingResult:
        chat = str(chat_id)
        changed = format_ts(now)
        with self._lock:
            booking_rows, _ = self._bookings_exceptions_raw()
            bookings = self._parse_bookings(booking_rows)
            old = next((b for b in bookings if b.id == booking_id), None)
            if old is None or str(old.chat_id) != chat:
                return BookingResult("not_found")
            if not old.is_active:
                return BookingResult("inactive", booking=old)
            old.status = CANCELLED_STATUS
            old.updated_at = changed
            old.comment = append_comment(old.comment, "Отменена учеником")
            self._update_booking_row(old)
            return BookingResult("cancelled", booking=old)
