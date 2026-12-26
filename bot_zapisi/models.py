"""Модели предметной области: расписание, слоты, записи, сообщения бота."""
from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from .timeutil import (
    clean_text,
    is_active_booking_status,
    normalize_key,
)

ACTIVE_STATUS = "подтверждена"
CANCELLED_STATUS = "отменена"
RESCHEDULED_STATUS = "перенесена"


def make_slot_token(template_id: str, day: date, start: time) -> str:
    raw = f"{template_id}|{day.isoformat()}|{start:%H:%M}".encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:10]


def make_subject_token(subject: str) -> str:
    raw = f"subject|{normalize_key(subject)}".encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:8]


@dataclass(frozen=True)
class Template:
    """Недельный шаблон доступности педагога (одна строка листа «Расписание»)."""

    id: str
    teacher: str
    subject: str
    weekday: int  # 0 = понедельник ... 6 = воскресенье
    start: time
    end: time
    duration_min: int = 60
    format: str = ""
    price: str = ""
    status: str = "работает"

    @property
    def teacher_key(self) -> str:
        return normalize_key(self.teacher)

    @property
    def subject_key(self) -> str:
        return normalize_key(self.subject)

    @property
    def is_active(self) -> bool:
        from .timeutil import is_active_status

        return is_active_status(self.status)


@dataclass(frozen=True)
class ExceptionWindow:
    """Исключение в расписании: педагог недоступен в дату/интервал.

    start=end=None — весь день; start==end — конкретная точка (начало слота);
    start<end — интервал [start, end).
    """

    date: date
    start: time | None = None
    end: time | None = None
    teacher: str = ""
    reason: str = ""

    @property
    def teacher_key(self) -> str:
        return normalize_key(self.teacher)

    @property
    def whole_day(self) -> bool:
        return self.start is None or self.end is None

    @property
    def is_point(self) -> bool:
        return not self.whole_day and self.start == self.end

    def blocks(self, slot: "Slot") -> bool:
        if self.date != slot.date:
            return False
        if self.teacher_key and self.teacher_key != slot.teacher_key:
            return False
        if self.whole_day:
            return True
        assert self.start is not None and self.end is not None
        slot_start = datetime.combine(slot.date, slot.start)
        slot_end = datetime.combine(slot.date, slot.end)
        if self.is_point:
            point = datetime.combine(slot.date, self.start)
            return slot_start <= point < slot_end
        ex_start = datetime.combine(slot.date, self.start)
        ex_end = datetime.combine(slot.date, self.end)
        if ex_end <= ex_start:
            return ex_start <= slot_start < ex_end
        return slot_start < ex_end and ex_start < slot_end


@dataclass(frozen=True)
class Slot:
    """Конкретное свободное/занятое окно: шаблон × дата."""

    template_id: str
    teacher: str
    subject: str
    date: date
    start: time
    end: time
    duration_min: int = 60
    format: str = ""
    price: str = ""

    @property
    def token(self) -> str:
        return make_slot_token(self.template_id, self.date, self.start)

    @property
    def teacher_key(self) -> str:
        return normalize_key(self.teacher)

    @property
    def subject_key(self) -> str:
        return normalize_key(self.subject)

    @property
    def subject_token(self) -> str:
        return make_subject_token(self.subject)

    def starts_at(self, tz) -> datetime:
        return datetime.combine(self.date, self.start, tzinfo=tz)

    def ends_at(self, tz) -> datetime:
        return datetime.combine(self.date, self.end, tzinfo=tz)


@dataclass
class Booking:
    """Запись ученика (строка листа «Записи» или таблицы bookings в SQLite)."""

    id: str
    created_at: str
    date: date
    start: time
    duration_min: int
    teacher: str
    subject: str
    format: str
    student_name: str
    phone: str
    chat_id: str
    status: str = ACTIVE_STATUS
    updated_at: str = ""
    comment: str = ""
    row: int | None = None  # номер строки в Google Таблице (для обновления)

    @property
    def teacher_key(self) -> str:
        return normalize_key(self.teacher)

    @property
    def is_active(self) -> bool:
        return is_active_booking_status(self.status)

    @property
    def end(self) -> time:
        anchor = datetime.combine(self.date, self.start)
        return (anchor + timedelta(minutes=max(1, self.duration_min))).time()

    @property
    def subject_token(self) -> str:
        return make_subject_token(self.subject)

    def overlaps_slot(self, slot: Slot) -> bool:
        if self.date != slot.date:
            return False
        b_start = datetime.combine(self.date, self.start)
        b_end = b_start + timedelta(minutes=max(1, self.duration_min))
        s_start = datetime.combine(slot.date, slot.start)
        s_end = datetime.combine(slot.date, slot.end)
        return b_start < s_end and s_start < b_end

    def overlaps_booking(self, other: "Booking") -> bool:
        if self.date != other.date:
            return False
        a_start = datetime.combine(self.date, self.start)
        a_end = a_start + timedelta(minutes=max(1, self.duration_min))
        b_start = datetime.combine(other.date, other.start)
        b_end = b_start + timedelta(minutes=max(1, other.duration_min))
        return a_start < b_end and b_start < a_end


@dataclass(frozen=True)
class Button:
    """Кнопка под сообщением: callback_data или ссылка."""

    text: str
    data: str = ""
    url: str = ""


@dataclass
class Outgoing:
    """Одно сообщение бота с inline-кнопками."""

    text: str
    buttons: list[list[Button]] = field(default_factory=list)


@dataclass
class Reply:
    """Ответ на сообщение или нажатие кнопки."""

    messages: list[Outgoing] = field(default_factory=list)
    toast: str = ""


@dataclass
class BookingResult:
    """Результат атомарной операции с записью."""

    status: str
    booking: Booking | None = None
    existing: Booking | None = None
    previous: Booking | None = None


def clean_cell(value: object) -> str:
    return clean_text(value)


ID_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def new_booking_id(existing_ids: set[str]) -> str:
    """Короткий номер записи без похожих символов (I/O/0/1)."""
    for _ in range(50):
        candidate = "".join(secrets.choice(ID_ALPHABET) for _ in range(6))
        if candidate not in existing_ids:
            return candidate
    raise RuntimeError("Не удалось сгенерировать уникальный номер записи")


def append_comment(existing: str, addition: str) -> str:
    existing = (existing or "").strip()
    addition = (addition or "").strip()
    if not existing:
        return addition
    if not addition:
        return existing
    return f"{existing}; {addition}"[:500]
