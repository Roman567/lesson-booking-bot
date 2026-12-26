"""Telegram-адаптер: long polling, отправка сообщений и inline-кнопок.

Без внешних Telegram-библиотек: только Bot API через requests.
"""
from __future__ import annotations

import logging
import time
from typing import Callable

import requests

from .conversation import BookingBot
from .models import Outgoing

log = logging.getLogger(__name__)

BOT_COMMANDS = [
    {"command": "start", "description": "Главное меню"},
    {"command": "book", "description": "Записаться на занятие"},
    {"command": "free", "description": "Свободное время"},
    {"command": "my", "description": "Мои записи"},
    {"command": "help", "description": "Помощь и контакты"},
    {"command": "cancel", "description": "Отменить действие"},
]


class TelegramError(RuntimeError):
    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


class TelegramClient:
    def __init__(
        self,
        token: str,
        http: requests.Session | None = None,
        api_base: str = "https://api.telegram.org",
    ):
        token = (token or "").strip()
        if not token:
            raise TelegramError("Не указан TELEGRAM_BOT_TOKEN.")
        self.token = token
        self.api_base = api_base.rstrip("/")
        self._http = http or requests.Session()

    def call(self, method: str, payload: dict | None = None, timeout: float = 35) -> object:
        url = f"{self.api_base}/bot{self.token}/{method}"
        try:
            resp = self._http.post(url, json=payload or {}, timeout=timeout)
        except requests.RequestException as exc:
            # В тексте исключения requests может быть URL с токеном — не светим его в логах.
            safe_message = str(exc).replace(self.token, "***")
            raise TelegramError(f"Нет связи с Telegram: {safe_message}") from exc
        try:
            data = resp.json()
        except ValueError:
            data = {}
        if not isinstance(data, dict):
            data = {}
        if not data.get("ok"):
            code = data.get("error_code") or resp.status_code
            description = data.get("description") or resp.text[:300] or "неизвестная ошибка"
            raise TelegramError(f"Telegram API {method}: {description}", code=int(code) if code else None)
        return data.get("result")

    def send_text(self, chat_id: str | int, text: str) -> None:
        self.call(
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": (text or "")[:4096],
                "disable_web_page_preview": True,
            },
        )

    def send_outgoing(self, chat_id: str | int, outgoing: Outgoing) -> None:
        payload: dict = {
            "chat_id": chat_id,
            "text": outgoing.text[:4096],
            "disable_web_page_preview": True,
        }
        if outgoing.buttons:
            keyboard = []
            for row in outgoing.buttons:
                kb_row = []
                for button in row:
                    if button.url:
                        kb_row.append({"text": button.text, "url": button.url})
                    elif button.data:
                        kb_row.append({"text": button.text, "callback_data": button.data})
                if kb_row:
                    keyboard.append(kb_row)
            if keyboard:
                payload["reply_markup"] = {"inline_keyboard": keyboard}
        self.call("sendMessage", payload)

    def answer_callback(self, callback_query_id: str, text: str = "", alert: bool = False) -> None:
        payload: dict = {"callback_query_id": callback_query_id}
        if text:
            payload["text"] = text[:200]
            payload["show_alert"] = alert
        self.call("answerCallbackQuery", payload, timeout=10)

    def set_commands(self) -> None:
        self.call("setMyCommands", {"commands": BOT_COMMANDS}, timeout=15)

    def get_me(self) -> dict:
        result = self.call("getMe", timeout=15)
        return result if isinstance(result, dict) else {}


def make_admin_notifier(client: TelegramClient, admin_chat_id: str) -> Callable[[str], None] | None:
    admin_chat_id = (admin_chat_id or "").strip()
    if not admin_chat_id:
        return None

    def notify(text: str) -> None:
        try:
            client.send_text(admin_chat_id, f"Уведомление бота записи\n\n{text}")
        except TelegramError as exc:
            log.warning("Не удалось отправить уведомление администратору: %s", exc)

    return notify


class TelegramRunner:
    def __init__(
        self,
        client: TelegramClient,
        bot: BookingBot,
        poll_timeout: int = 25,
        admin_chat_id: str = "",
    ):
        self.client = client
        self.bot = bot
        self.poll_timeout = poll_timeout
        self.admin_chat_id = admin_chat_id

    def _send_reply_messages(self, chat_id, messages: list[Outgoing]) -> None:
        for outgoing in messages:
            try:
                self.client.send_outgoing(chat_id, outgoing)
            except TelegramError as exc:
                log.error("Не удалось отправить сообщение в чат %s: %s", chat_id, exc)

    def handle_update(self, update: dict) -> None:
        if "callback_query" in update:
            self._handle_callback(update["callback_query"])
        elif "message" in update:
            self._handle_message(update["message"])

    def _handle_callback(self, callback: dict) -> None:
        callback_id = callback.get("id", "")
        message = callback.get("message") or {}
        chat_id = (message.get("chat") or {}).get("id")
        if chat_id is None:
            chat_id = (callback.get("from") or {}).get("id")
        data = callback.get("data") or ""
        if chat_id is None:
            return
        reply = self.bot.handle_callback(chat_id, data)
        try:
            self.client.answer_callback(callback_id, reply.toast)
        except TelegramError as exc:
            log.debug("answerCallbackQuery не прошёл: %s", exc)
        self._send_reply_messages(chat_id, reply.messages)

    def _handle_message(self, message: dict) -> None:
        chat_id = (message.get("chat") or {}).get("id")
        if chat_id is None:
            return
        text = message.get("text") or message.get("caption") or ""
        contact = message.get("contact") or {}
        contact_phone = contact.get("phone_number") if contact else None
        first_name = (message.get("from") or {}).get("first_name") or ""
        try:
            reply = self.bot.handle_message(
                chat_id, text, first_name=first_name, contact_phone=contact_phone
            )
        except Exception:
            log.exception("Ошибка обработки сообщения в чате %s", chat_id)
            try:
                self.client.send_text(
                    chat_id,
                    "Что-то пошло не так. Попробуйте ещё раз или напишите администратору: "
                    f"{self.bot.config.center_contact}",
                )
            except TelegramError:
                pass
            return
        self._send_reply_messages(chat_id, reply.messages)

    def run(self) -> None:
        try:
            self.client.set_commands()
        except TelegramError as exc:
            log.warning("Не удалось установить меню команд: %s", exc)
        try:
            me = self.client.get_me()
            log.info("Бот запущен: @%s", me.get("username", "?"))
        except TelegramError as exc:
            log.error("Не удалось проверить токен бота: %s", exc)
            if exc.code == 401:
                raise SystemExit(1) from exc

        offset: int | None = None
        log.info("Long polling запущен. Нажмите Ctrl+C для остановки.")
        while True:
            payload: dict = {
                "timeout": self.poll_timeout,
                "allowed_updates": ["message", "callback_query"],
            }
            if offset is not None:
                payload["offset"] = offset
            try:
                updates = self.client.call("getUpdates", payload, timeout=self.poll_timeout + 10)
            except TelegramError as exc:
                if exc.code == 401:
                    log.error("Telegram отклонил токен бота (401). Проверьте TELEGRAM_BOT_TOKEN.")
                    raise SystemExit(1) from exc
                if exc.code == 409:
                    log.error(
                        "Конфликт getUpdates (409): этот токен уже использует другой запущенный "
                        "экземпляр бота. Остановите его или перевыпустите токен в BotFather."
                    )
                else:
                    log.warning("Ошибка Telegram при получении обновлений: %s", exc)
                time.sleep(3)
                continue

            if not isinstance(updates, list):
                updates = []
            for update in updates:
                update_id = update.get("update_id")
                if update_id is not None:
                    offset = int(update_id) + 1
                try:
                    self.handle_update(update)
                except Exception:
                    log.exception("Необработанная ошибка в обновлении %s", update_id)
