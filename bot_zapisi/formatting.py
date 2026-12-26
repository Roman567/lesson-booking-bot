"""Форматирование слотов и записей для сообщений ученику."""
from __future__ import annotations

from .models import Booking, Slot
from .timeutil import format_date_full, format_date_short, format_phone


def format_time_range(start, end) -> str:
    return f"{start:%H:%M}–{end:%H:%M}"


def short_teacher(name: str) -> str:
    parts = [p for p in name.split() if p]
    if len(parts) >= 2:
        return f"{parts[0]} {parts[1][0]}."
    return name


def format_slot_button(slot: Slot) -> str:
    return f"{format_date_short(slot.date)} · {slot.start:%H:%M} · {short_teacher(slot.teacher)}"


def format_slot_line(slot: Slot, index: int | None = None) -> str:
    prefix = f"{index}. " if index is not None else ""
    details = []
    if slot.format:
        details.append(slot.format)
    if slot.price:
        details.append(slot.price)
    suffix = f" ({', '.join(details)})" if details else ""
    return (
        f"{prefix}{format_date_short(slot.date)}, "
        f"{format_time_range(slot.start, slot.end)} — {slot.teacher}{suffix}"
    )


def format_slot_card(slot: Slot) -> str:
    lines = [slot.subject, f"Педагог: {slot.teacher}"]
    lines.append(
        f"Когда: {format_date_full(slot.date)}, {format_time_range(slot.start, slot.end)} "
        f"({slot.duration_min} мин)"
    )
    if slot.format:
        lines.append(f"Формат: {slot.format}")
    if slot.price:
        lines.append(f"Стоимость: {slot.price}")
    return "\n".join(lines)


def format_booking_brief(booking: Booking) -> str:
    return (
        f"{format_date_full(booking.date)}, {format_time_range(booking.start, booking.end)} · "
        f"{booking.subject or 'Занятие'} · {booking.teacher}"
    )


def format_booking_card(booking: Booking) -> str:
    lines = [
        f"Запись №{booking.id}",
        booking.subject or "Занятие",
        f"Педагог: {booking.teacher}",
        f"Когда: {format_date_full(booking.date)}, {format_time_range(booking.start, booking.end)}",
    ]
    if booking.format:
        lines.append(f"Формат: {booking.format}")
    if booking.student_name:
        lines.append(f"Ученик: {booking.student_name}")
    if booking.phone:
        lines.append(f"Телефон: {format_phone(booking.phone)}")
    return "\n".join(lines)


def format_slot_brief(slot: Slot) -> str:
    return (
        f"{format_date_full(slot.date)}, {format_time_range(slot.start, slot.end)} · "
        f"{slot.subject} · {slot.teacher}"
    )
