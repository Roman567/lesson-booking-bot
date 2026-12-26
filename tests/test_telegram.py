from __future__ import annotations

import tempfile
import unittest

from tests.helpers import all_buttons, make_bot, pick_slot, open_subject, reply_text
from bot_zapisi.models import Button, Outgoing
from bot_zapisi.telegram_bot import (
    TelegramClient,
    TelegramError,
    TelegramRunner,
    make_admin_notifier,
)


class FakeTelegramClient:
    def __init__(self):
        self.sent: list[tuple] = []
        self.answered: list[tuple] = []
        self.commands: list = []

    def send_text(self, chat_id, text):
        self.sent.append(("text", chat_id, text))

    def send_outgoing(self, chat_id, outgoing: Outgoing):
        self.sent.append(("outgoing", chat_id, outgoing))

    def answer_callback(self, callback_id, text="", alert=False):
        self.answered.append((callback_id, text, alert))

    def set_commands(self):
        self.commands.append(True)

    def get_me(self):
        return {"username": "mayak_booking_bot"}


class TelegramAdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg, self.store, self.clock, self.events, self.bot = make_bot(self.tmp.name)
        self.tg = FakeTelegramClient()
        self.runner = TelegramRunner(self.tg, self.bot)

    def tearDown(self):
        self.tmp.cleanup()

    def _message_update(self, chat_id, text, first_name="Иван"):
        return {
            "update_id": 1,
            "message": {
                "chat": {"id": chat_id},
                "from": {"id": chat_id, "first_name": first_name},
                "text": text,
            },
        }

    def _callback_update(self, chat_id, data, callback_id="cq1"):
        return {
            "update_id": 2,
            "callback_query": {
                "id": callback_id,
                "from": {"id": chat_id},
                "message": {"chat": {"id": chat_id}},
                "data": data,
            },
        }

    def test_message_and_callback_updates(self):
        self.runner.handle_update(self._message_update(101, "/start", "Иван"))
        self.assertEqual(len(self.tg.sent), 1)
        kind, chat_id, outgoing = self.tg.sent[-1]
        self.assertEqual((kind, chat_id), ("outgoing", 101))
        self.assertIn("Здравствуйте, Иван!", outgoing.text)
        book_btn = next(b for row in outgoing.buttons for b in row if b.data == "m:book")

        self.runner.handle_update(self._callback_update(101, book_btn.data, "cq-book"))
        self.assertEqual(self.tg.answered[-1], ("cq-book", "", False))
        self.assertIn("Шаг 1 из 3", self.tg.sent[-1][2].text)

        # Ошибка/устаревшая кнопка → toast в answerCallbackQuery.
        self.runner.handle_update(self._callback_update(101, "unknown", "cq-old"))
        self.assertEqual(self.tg.answered[-1], ("cq-old", "Кнопка устарела", False))
        self.assertIn("Кнопка устарела", self.tg.sent[-1][2].text)

    def test_callback_without_message_uses_from_id(self):
        update = {
            "update_id": 3,
            "callback_query": {"id": "cq2", "from": {"id": 202}, "data": "m:help"},
        }
        self.runner.handle_update(update)
        self.assertEqual(self.tg.sent[-1][1], 202)
        self.assertIn("Как записаться", self.tg.sent[-1][2].text)

    def test_contact_phone_from_message_payload(self):
        # A выбирает слот и вводит имя.
        listing = open_subject(self.bot, "101", "Математика")
        slot = pick_slot(listing, "25.12, пт · 15:00 · Анна")
        self.bot.handle_callback("101", slot.data)
        self.runner.handle_update(self._message_update(101, "Иван Иванов"))
        update = {
            "update_id": 4,
            "message": {
                "chat": {"id": 101},
                "from": {"id": 101, "first_name": "Иван"},
                "contact": {"phone_number": "+79991234567"},
            },
        }
        self.runner.handle_update(update)
        text = self.tg.sent[-1][2].text
        self.assertIn("Проверьте данные записи", text)
        self.assertIn("+7 999 123-45-67", text)

    def test_empty_message_gets_menu(self):
        self.runner.handle_update({"update_id": 5, "message": {"chat": {"id": 303}, "from": {"id": 303}}})
        self.assertIn("Выберите действие", self.tg.sent[-1][2].text)


class TelegramClientTests(unittest.TestCase):
    class StubResponse:
        def __init__(self, payload, status=200):
            self._payload = payload
            self.status_code = status
            self.text = str(payload)

        def json(self):
            return self._payload

    class StubHTTP:
        def __init__(self, handler):
            self.handler = handler
            self.calls = []

        def post(self, url, json=None, timeout=None):
            self.calls.append((url, json, timeout))
            return self.handler(url, json)

    def test_send_outgoing_builds_inline_keyboard_and_keeps_token_out_of_errors(self):
        def handler(url, payload):
            if url.endswith("/sendMessage"):
                return self.StubResponse({"ok": True, "result": {"message_id": 1}})
            if url.endswith("/getMe"):
                return self.StubResponse({"ok": False, "error_code": 401, "description": "Unauthorized"})
            raise AssertionError(url)

        http = self.StubHTTP(handler)
        client = TelegramClient("123456:SECRET-TOKEN", http=http)
        outgoing = Outgoing(
            "Привет",
            [[Button("Записаться", "m:book")], [Button("Написать", url="https://t.me/mayak_admin")]],
        )
        client.send_outgoing(555, outgoing)
        url, payload, timeout = http.calls[0]
        self.assertEqual(url, "https://api.telegram.org/bot123456:SECRET-TOKEN/sendMessage")
        self.assertEqual(payload["chat_id"], 555)
        self.assertEqual(payload["text"], "Привет")
        kb = payload["reply_markup"]["inline_keyboard"]
        self.assertEqual(kb[0][0], {"text": "Записаться", "callback_data": "m:book"})
        self.assertEqual(kb[1][0], {"text": "Написать", "url": "https://t.me/mayak_admin"})
        self.assertIs(payload["disable_web_page_preview"], True)

        with self.assertRaises(TelegramError) as ctx:
            client.get_me()
        self.assertEqual(ctx.exception.code, 401)
        self.assertNotIn("SECRET-TOKEN", str(ctx.exception))

    def test_network_error_sanitizes_token(self):
        import requests

        class FailingHTTP:
            def post(self, url, json=None, timeout=None):
                raise requests.ConnectionError(f"Max retries exceeded with url: {url}")

        client = TelegramClient("999:TOP-SECRET", http=FailingHTTP())
        with self.assertRaises(TelegramError) as ctx:
            client.send_text(1, "привет")
        self.assertNotIn("TOP-SECRET", str(ctx.exception))
        self.assertIn("***", str(ctx.exception))

    def test_admin_notifier(self):
        calls = []

        class Client:
            def send_text(self, chat_id, text):
                calls.append((chat_id, text))

        notify = make_admin_notifier(Client(), "777")
        assert notify is not None
        notify("Новая запись")
        self.assertEqual(calls, [("777", "Уведомление бота записи\n\nНовая запись")])
        self.assertIsNone(make_admin_notifier(Client(), ""))


if __name__ == "__main__":
    unittest.main()
