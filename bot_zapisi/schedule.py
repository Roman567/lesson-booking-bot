"""Генерация слотов, проверка занятости и подбор альтернатив.

Чистые функции без ввода-вывода: их используют и бот, и тесты.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from .models import Booking, ExceptionWindow, Slot, Template
from .timeutil import normalize_key


def generate_candidates(
    templates: list[Template],
    now: datetime,
    horizon_days: int = 14,
    min_lead_minutes: int = 60,
) -> list[Slot]:
    """Все будущие слоты по шаблонам расписания, без учёта записей и исключений.

    now — timezone-aware текущее время в часовом поясе центра.
    Слот попадает в список, если стартует не раньше now + min_lead_minutes
    и не позже конца горизонта (today + horizon_days).
    """
    tz = now.tzinfo
    lead = now + timedelta(minutes=max(0, min_lead_minutes))
    last_day = now.date() + timedelta(days=max(0, horizon_days))
    slots: list[Slot] = []

    for offset in range(max(0, horizon_days) + 1):
        day = now.date() + timedelta(days=offset)
        if day > last_day:
            break
        for tpl in templates:
            if not tpl.is_active or tpl.weekday != day.weekday():
                continue
            duration = tpl.duration_min if 5 <= tpl.duration_min <= 600 else 60
            try:
                cur = datetime.combine(day, tpl.start, tzinfo=tz)
                day_end = datetime.combine(day, tpl.end, tzinfo=tz)
            except (TypeError, ValueError):
                continue
            if day_end <= cur:
                continue  # через полночь не поддерживаем: конец должен быть позже начала
            step = timedelta(minutes=duration)
            while cur + step <= day_end:
                slot_end = cur + step
                if cur >= lead:
                    slots.append(
                        Slot(
                            template_id=tpl.id,
                            teacher=tpl.teacher,
                            subject=tpl.subject,
                            date=day,
                            start=cur.time().replace(second=0, microsecond=0),
                            end=slot_end.time().replace(second=0, microsecond=0),
                            duration_min=duration,
                            format=tpl.format,
                            price=tpl.price,
                        )
                    )
                cur = slot_end

    slots.sort(key=lambda s: (s.date, s.start, normalize_key(s.subject), normalize_key(s.teacher)))
    return slots


def teacher_conflict(
    slot: Slot,
    bookings: list[Booking],
    exceptions: list[ExceptionWindow],
    ignore_booking_id: str | None = None,
) -> Booking | ExceptionWindow | None:
    """Занят ли педагог в это время (активная запись или исключение)."""
    for booking in bookings:
        if not booking.is_active or booking.id == ignore_booking_id:
            continue
        if booking.teacher_key == slot.teacher_key and booking.overlaps_slot(slot):
            return booking
    for window in exceptions:
        if window.blocks(slot):
            return window
    return None


def find_student_conflict(
    slot: Slot,
    chat_id: str,
    bookings: list[Booking],
    ignore_booking_id: str | None = None,
) -> Booking | None:
    """Есть ли у этого ученика другая активная запись, пересекающаяся по времени."""
    chat = str(chat_id)
    for booking in bookings:
        if not booking.is_active or booking.id == ignore_booking_id:
            continue
        if str(booking.chat_id) == chat and booking.overlaps_slot(slot):
            return booking
    return None


def same_booking_conflict(
    slot: Slot,
    chat_id: str,
    bookings: list[Booking],
    ignore_booking_id: str | None = None,
) -> Booking | None:
    """Ученик уже записан к этому же педагогу на это же (пересекающееся) время."""
    chat = str(chat_id)
    for booking in bookings:
        if not booking.is_active or booking.id == ignore_booking_id:
            continue
        if (
            str(booking.chat_id) == chat
            and booking.teacher_key == slot.teacher_key
            and booking.overlaps_slot(slot)
        ):
            return booking
    return None


def is_slot_free(
    slot: Slot,
    bookings: list[Booking],
    exceptions: list[ExceptionWindow],
) -> bool:
    return teacher_conflict(slot, bookings, exceptions) is None


def free_slots(
    candidates: list[Slot],
    bookings: list[Booking],
    exceptions: list[ExceptionWindow],
) -> list[Slot]:
    return [slot for slot in candidates if is_slot_free(slot, bookings, exceptions)]


def free_slots_for_subject(
    candidates: list[Slot],
    bookings: list[Booking],
    exceptions: list[ExceptionWindow],
    subject: str,
) -> list[Slot]:
    key = normalize_key(subject)
    return [
        slot
        for slot in candidates
        if slot.subject_key == key and is_slot_free(slot, bookings, exceptions)
    ]


def alternatives_for(
    busy_slot: Slot,
    available: list[Slot],
    limit: int = 3,
) -> list[Slot]:
    """Ближайшие свободные окна по тому же предмету.

    Сначала — тот же педагог, затем другие педагоги этого предмета.
    Внутри группы — по близости к занятому времени, затем по хронологии.
    """
    limit = max(0, limit)
    if limit == 0:
        return []
    subject_key = busy_slot.subject_key
    pool = [s for s in available if s.subject_key == subject_key and s.token != busy_slot.token]

    def distance(slot: Slot) -> tuple[int, datetime]:
        a = datetime.combine(busy_slot.date, busy_slot.start)
        b = datetime.combine(slot.date, slot.start)
        return (abs(int((b - a).total_seconds())), b)

    same_teacher = sorted(
        (s for s in pool if s.teacher_key == busy_slot.teacher_key),
        key=distance,
    )
    same_subject = sorted(
        (s for s in pool if s.teacher_key != busy_slot.teacher_key),
        key=distance,
    )
    return (same_teacher + same_subject)[:limit]


def slot_by_token(
    candidates: list[Slot],
    token: str,
) -> Slot | None:
    token = (token or "").strip()
    for slot in candidates:
        if slot.token == token:
            return slot
    return None


def distance_score(busy_slot: Slot, other: Slot) -> int:
    a = datetime.combine(busy_slot.date, busy_slot.start)
    b = datetime.combine(other.date, other.start)
    return abs(int((b - a).total_seconds()))
