"""Общие помощники тестов: фиксированное время, тестовое расписание, кнопки."""
from __future__ import annotations

import sys
from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bot_zapisi.config import Config
from bot_zapisi.conversation import BookingBot
from bot_zapisi.models import Button, Reply, Template
from bot_zapisi.sqlite_store import SQLiteStore

MSK = ZoneInfo("Europe/Moscow")
# Четверг, 24 декабря 2026, 12:00 по Москве.
FIXED_NOW = datetime(2026, 12, 24, 12, 0, tzinfo=MSK)

# Пятница 25.12.2026 и суббота 26.12.2026.
TEST_TEMPLATES: list[Template] = [
    Template("math-anna-fri", "Анна Петрова", "Математика", 4, time(15, 0), time(19, 0), 60, "офлайн", "1 500 ₽"),
    Template("math-anna-sat", "Анна Петрова", "Математика", 5, time(10, 0), time(14, 0), 60, "офлайн", "1 500 ₽"),
    Template("math-elena-sat", "Елена Волкова", "Математика", 5, time(10, 0), time(12, 0), 60, "офлайн", "1 400 ₽"),
    Template("phys-igor-fri", "Игорь Соколов", "Физика", 4, time(16, 0), time(18, 0), 60, "онлайн", "1 400 ₽"),
    Template("eng-maria-sat", "Мария Лебедева", "Английский язык", 5, time(11, 0), time(13, 0), 60, "онлайн", "1 300 ₽"),
]


class FixedClock:
    def __init__(self, value: datetime = FIXED_NOW):
        self.value = value

    def __call__(self) -> datetime:
        return self.value

    def advance(self, **kwargs) -> datetime:
        self.value = self.value + timedelta(**kwargs)
        return self.value

    def set(self, value: datetime) -> None:
        self.value = value


def make_config(tmp_path, **overrides) -> Config:
    params = dict(
        center_name="Центр «Маяк»",
        center_contact="@mayak_admin",
        center_address="Москва, ул. Лесная, 7 (вход со двора)",
        timezone="Europe/Moscow",
        horizon_days=14,
        min_lead_minutes=60,
        slot_page_size=6,
        alternatives_limit=3,
        data_dir=Path(tmp_path),
        db_path=Path(tmp_path) / "bot.sqlite3",
        web_dir=ROOT / "web",
        seed_demo=False,
        storage_mode="local",
    )
    params.update(overrides)
    return Config(**params)


def make_bot(tmp_path, templates=None, exceptions=None, now=FIXED_NOW, config_overrides=None):
    cfg = make_config(tmp_path, **(config_overrides or {}))
    store = SQLiteStore(cfg.db_path, cfg.timezone)
    store.replace_templates(TEST_TEMPLATES if templates is None else templates)
    store.replace_exceptions(list(exceptions or []))
    clock = FixedClock(now)
    events: list[str] = []
    bot = BookingBot(
        cfg, store, now_fn=clock, notify_admin=lambda text: events.append(text)
    )
    return cfg, store, clock, events, bot


def all_buttons(reply_or_msg) -> list[Button]:
    if isinstance(reply_or_msg, Reply):
        messages = reply_or_msg.messages
    elif isinstance(reply_or_msg, list):
        messages = reply_or_msg
    else:
        messages = [reply_or_msg]
    return [b for m in messages for row in m.buttons for b in row]


def find_button(reply_or_msg, prefix: str | None = None, text_contains: str | None = None) -> Button:
    available = []
    for b in all_buttons(reply_or_msg):
        available.append(f"{b.text!r} ({b.data or b.url})")
        if prefix is not None and not b.data.startswith(prefix):
            continue
        if text_contains is not None and text_contains not in b.text:
            continue
        return b
    raise AssertionError(
        f"Кнопка не найдена (prefix={prefix!r}, text_contains={text_contains!r}). "
        f"Доступны: {available}"
    )


def has_button(reply_or_msg, prefix: str | None = None, text_contains: str | None = None) -> bool:
    for b in all_buttons(reply_or_msg):
        if prefix is not None and not b.data.startswith(prefix):
            continue
        if text_contains is not None and text_contains not in b.text:
            continue
        return True
    return False


def reply_text(reply: Reply) -> str:
    return "\n\n".join(m.text for m in reply.messages)


def slot_buttons(reply: Reply) -> list[Button]:
    return [b for b in all_buttons(reply) if b.data.startswith("slot:")]


def open_subject(bot: BookingBot, chat: str, subject: str = "Математика", menu_action: str = "m:book") -> Reply:
    r = bot.handle_callback(chat, menu_action)
    btn = find_button(r, prefix="subj:", text_contains=subject)
    # точное совпадение текста кнопки с предметом (чтобы «Математика» не путалась с другими)
    for b in all_buttons(r):
        if b.data.startswith("subj:") and b.text == subject:
            btn = b
            break
    return bot.handle_callback(chat, btn.data)


def pick_slot(reply: Reply, label: str) -> Button:
    slots = slot_buttons(reply)
    for b in slots:
        if label in b.text:
            return b
    raise AssertionError(
        f"Слот {label!r} не найден. Доступны: {[b.text for b in slots]}"
    )


def choose_slot(bot: BookingBot, chat: str, subject: str, label: str) -> tuple[Button, Reply]:
    r = open_subject(bot, chat, subject)
    btn = pick_slot(r, label)
    return btn, bot.handle_callback(chat, btn.data)


def enter_contact(bot: BookingBot, chat: str, name: str = "Иван Иванов", phone: str = "+7 999 123-45-67") -> Reply:
    r = bot.handle_message(chat, name)
    assert "телефон" in reply_text(r).lower(), reply_text(r)
    return bot.handle_message(chat, phone)


def confirm(r: Reply, bot: BookingBot, chat: str, prefix: str = "confirm:") -> Reply:
    btn = find_button(r, prefix=prefix)
    return bot.handle_callback(chat, btn.data)


def book_completely(
    bot: BookingBot,
    chat: str,
    subject: str = "Математика",
    label: str = "25.12 · 16:00",
    name: str = "Иван Иванов",
    phone: str = "+7 999 123-45-67",
) -> tuple[Reply, Button]:
    """Полный сценарий записи нового ученика. Возвращает (ответ после подтверждения, кнопка слота)."""
    slot_btn, r = choose_slot(bot, chat, subject, label)
    text = reply_text(r)
    if "Как вас зовут" in text:
        r = enter_contact(bot, chat, name, phone)
    if not has_button(r, prefix="confirm:"):
        return r, slot_btn
    r = confirm(r, bot, chat)
    return r, slot_btn
