"""Разбор дат, времени, дней недели и телефонов + форматирование для учеников."""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta

WEEKDAY_SHORT = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")
WEEKDAY_FULL = (
    "понедельник",
    "вторник",
    "среда",
    "четверг",
    "пятница",
    "суббота",
    "воскресенье",
)

_WEEKDAY_ALIASES: dict[str, int] = {
    "пн": 0, "понедельник": 0, "mon": 0, "monday": 0, "1": 0,
    "вт": 1, "вторник": 1, "tue": 1, "tues": 1, "tuesday": 1, "2": 1,
    "ср": 2, "среда": 2, "wed": 2, "wednesday": 2, "3": 2,
    "чт": 3, "четверг": 3, "thu": 3, "thur": 3, "thursday": 3, "4": 3,
    "пт": 4, "пятница": 4, "fri": 4, "friday": 4, "5": 4,
    "сб": 5, "суббота": 5, "sat": 5, "saturday": 5, "6": 5,
    "вс": 6, "воскресенье": 6, "sun": 6, "sunday": 6, "7": 6,
}

_ACTIVE_STATUSES = {
    "", "работает", "активна", "активен", "активно", "да", "yes", "1", "true", "вкл",
}
_ACTIVE_BOOKING_STATUSES = {
    "подтверждена", "подтвержден", "записан", "записана", "активна", "активен",
}
_INACTIVE_STATUSES = {
    "выходной", "не работает", "нет", "0", "false", "выкл", "архив", "отключено", "отключена",
}


def normalize_key(value: object) -> str:
    """Нижний регистр, ё→е, одиночные пробелы. Для сравнения предметов/педагогов."""
    text = str(value or "").replace("ё", "е").replace("Ё", "Е").lower()
    return " ".join(text.split())


def clean_text(value: object) -> str:
    """Строка без лишних пробелов по краям."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def parse_int(value: object, default: int | None = None) -> int | None:
    text = clean_text(value)
    if not text:
        return default
    match = re.search(r"-?\d+", text)
    if not match:
        return default
    try:
        return int(match.group(0))
    except ValueError:
        return default


def parse_date(value: object) -> date | None:
    """Понимает 2026-12-25, 25.12.2026, 25.12.26, 25/12/2026 и серийный номер Google Sheets."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        # Google Sheets / Excel: дни от 30.12.1899
        if 20000 <= float(value) <= 80000:
            return date(1899, 12, 30) + timedelta(days=int(float(value)))
        return None
    text = clean_text(value)
    if not text:
        return None
    # Отрезаем возможное время: "2026-12-25 00:00:00" или "25.12.2026, 0:00"
    text = re.split(r"[ T]", text, maxsplit=1)[0].strip().rstrip(",")
    for fmt in (
        "%Y-%m-%d", "%d.%m.%Y", "%d.%m.%y", "%Y/%m/%d",
        "%d/%m/%Y", "%d-%m-%Y", "%m/%d/%Y",
    ):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def parse_time(value: object) -> time | None:
    """Понимает 15:00, 15:00:00, 9:00, 15.00 и дробную часть суток (0.625 = 15:00)."""
    if isinstance(value, datetime):
        return value.time().replace(second=0, microsecond=0)
    if isinstance(value, time):
        return value.replace(second=0, microsecond=0)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        frac = float(value)
        if 0 <= frac < 1:
            minutes = int(round(frac * 24 * 60))
            if minutes == 24 * 60:
                minutes = 0
            return time(hour=minutes // 60, minute=minutes % 60)
        if 0 <= frac < 24:
            return time(hour=int(frac), minute=0)
        return None
    text = clean_text(value)
    if not text:
        return None
    # "1899-12-30 15:00:00" — на случай, если Google вернул дату-время строкой
    if " " in text and re.search(r"\d{1,2}:\d{2}", text):
        text = text.split()[-1]
    match = re.fullmatch(r"(\d{1,2})(?::|\.)(\d{2})(?::\d{2})?", text)
    if not match:
        match = re.fullmatch(r"(\d{1,2})", text)
        if match:
            hour = int(match.group(1))
            if 0 <= hour <= 23:
                return time(hour=hour)
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return time(hour=hour, minute=minute)


def parse_weekday(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    text = normalize_key(value)
    return _WEEKDAY_ALIASES.get(text)


def is_active_status(value: object) -> bool:
    text = normalize_key(value)
    if text in _INACTIVE_STATUSES:
        return False
    return text in _ACTIVE_STATUSES


def normalize_booking_status(value: object) -> str:
    return normalize_key(value)


def is_active_booking_status(value: object) -> bool:
    return normalize_booking_status(value) in _ACTIVE_BOOKING_STATUSES


def normalize_phone(raw: object) -> str | None:
    """Возвращает телефон в виде +7XXXXXXXXXX (или +<digits>), если цифр 10–15."""
    digits = re.sub(r"\D", "", str(raw or ""))
    if not (10 <= len(digits) <= 15):
        return None
    if len(digits) == 11 and digits[0] == "8":
        digits = "7" + digits[1:]
    elif len(digits) == 10:
        digits = "7" + digits
    return "+" + digits


def format_phone(phone: str) -> str:
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) == 11 and digits[0] == "7":
        return f"+7 {digits[1:4]} {digits[4:7]}-{digits[7:9]}-{digits[9:11]}"
    if digits:
        return "+" + digits
    return phone or ""


def normalize_name(raw: object) -> str | None:
    name = " ".join(str(raw or "").replace("\n", " ").split())
    if not (2 <= len(name) <= 80):
        return None
    if not re.search(r"[A-Za-zА-Яа-яЁё]", name):
        return None
    if re.fullmatch(r"[\d\s+()\-]+", name):
        return None
    return name


def format_date_short(value: date) -> str:
    return f"{value:%d.%m}, {WEEKDAY_SHORT[value.weekday()]}"


def format_date_full(value: date) -> str:
    return f"{value:%d.%m.%Y}, {WEEKDAY_SHORT[value.weekday()]}"


def format_date_long(value: date) -> str:
    months = (
        "января", "февраля", "марта", "апреля", "мая", "июня",
        "июля", "августа", "сентября", "октября", "ноября", "декабря",
    )
    return f"{value.day} {months[value.month - 1]}, {WEEKDAY_SHORT[value.weekday()]}"


def format_ts(dt: datetime) -> str:
    """Метка времени для таблицы и SQLite."""
    return dt.strftime("%Y-%m-%d %H:%M:%S")
