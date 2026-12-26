from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests.helpers import FIXED_NOW, TEST_TEMPLATES, FixedClock, make_config
from bot_zapisi.conversation import RESERVED_PHRASE
from bot_zapisi.sqlite_store import SQLiteStore
from bot_zapisi.web_app import create_web_app


def flatten_buttons(reply_json: dict) -> list[dict]:
    return [b for msg in reply_json["messages"] for row in msg["buttons"] for b in row]


def find_button(reply_json: dict, prefix: str | None = None, text_contains: str | None = None) -> dict:
    for button in flatten_buttons(reply_json):
        if prefix and not (button.get("data") or "").startswith(prefix):
            continue
        if text_contains and text_contains not in button["text"]:
            continue
        return button
    raise AssertionError(
        f"Кнопка не найдена: prefix={prefix!r}, text={text_contains!r}; "
        f"доступны {[b['text'] for b in flatten_buttons(reply_json)]}"
    )


class WebAppTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = make_config(self.tmp.name, seed_demo=True)
        self.store = SQLiteStore(self.cfg.db_path, self.cfg.timezone)
        self.store.replace_templates(TEST_TEMPLATES)
        self.store.replace_exceptions([])
        self.app = create_web_app(self.cfg, self.store)
        self.bot = self.app.extensions["booking_bot"]
        self.bot._now_fn = FixedClock(FIXED_NOW)
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    # ---- API-помощники ----
    def message(self, chat: str, text: str) -> dict:
        resp = self.client.post("/api/message", json={"chat_id": chat, "text": text})
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        return resp.get_json()

    def callback(self, chat: str, data: str) -> dict:
        resp = self.client.post("/api/callback", json={"chat_id": chat, "data": data})
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        return resp.get_json()

    def overview(self) -> dict:
        resp = self.client.get("/api/overview")
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        return resp.get_json()

    def open_subject(self, chat: str, subject: str) -> dict:
        r = self.callback(chat, "m:book")
        btn = next(b for b in flatten_buttons(r) if b.get("data", "").startswith("subj:") and b["text"] == subject)
        return self.callback(chat, btn["data"])

    def test_page_and_initial_overview(self):
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn("Центр «Маяк»", html)
        self.assertIn("Второй ученик", html)
        self.assertIn("бот записи", html.lower())
        self.assertIn('src="app.js"', html)
        self.assertIn('href="styles.css"', html)
        for path in (
            "/styles.css",
            "/app.js",
            "/fonts/golos-text-400-700-cyrillic.woff2",
        ):
            static_resp = self.client.get(path)
            self.assertEqual(static_resp.status_code, 200)
            static_resp.close()

        ov = self.overview()
        self.assertEqual(ov["mode"], "local")
        self.assertEqual(ov["center_name"], "Центр «Маяк»")
        # 5 шаблонов × 2 недели: Анна Пт 4×2 + Сб 4×2 + Елена Сб 2×2 + Физика 2×2 + Английский 2×2 = 28
        self.assertEqual(ov["stats"]["free"], 28)
        self.assertEqual(ov["stats"]["active"], 0)
        self.assertEqual(ov["stats"]["teachers"], 4)
        self.assertEqual(ov["stats"]["subjects"], 3)
        self.assertEqual(ov["bookings"], [])
        self.assertEqual(ov["events"], [])

    def test_two_students_race_via_api_and_overview(self):
        # A: /start → m:book → Математика → слот 25.12 16:00 → имя → телефон → подтверждение (пока не подтверждает)
        start = self.message("A", "/start")
        self.assertIn("Здравствуйте!", start["messages"][0]["text"])
        self.assertEqual(find_button(start, prefix="m:book")["text"], "Записаться на занятие")

        listing_a = self.open_subject("A", "Математика")
        self.assertIn("Свободное время · Математика", listing_a["messages"][0]["text"])
        slot16_a = find_button(listing_a, prefix="slot:", text_contains="25.12, пт · 16:00 · Анна")
        ask_name = self.callback("A", slot16_a["data"])
        self.assertIn("Как вас зовут", ask_name["messages"][0]["text"])
        self.assertIn("телефон", self.message("A", "Иван Иванов")["messages"][0]["text"].lower())
        confirmation = self.message("A", "+7 999 123-45-67")
        self.assertIn("Проверьте данные записи", confirmation["messages"][0]["text"])
        confirm_a = find_button(confirmation, prefix="confirm:")
        self.assertEqual(self.overview()["stats"]["active"], 0)

        # B: тот же слот, полный цикл.
        listing_b = self.open_subject("B", "Математика")
        slot16_b = find_button(listing_b, prefix="slot:", text_contains="25.12, пт · 16:00 · Анна")
        self.assertEqual(slot16_a["data"], slot16_b["data"])
        self.callback("B", slot16_b["data"])
        self.message("B", "Пётр Петров")
        confirmation_b = self.message("B", "+7 999 765-43-21")
        done_b = self.callback("B", find_button(confirmation_b, prefix="confirm:")["data"])
        self.assertIn("Вы записаны!", done_b["messages"][0]["text"])
        self.assertEqual(done_b["toast"], "Запись оформлена")

        ov = self.overview()
        self.assertEqual(ov["stats"]["active"], 1)
        self.assertEqual(len(ov["bookings"]), 1)
        row = ov["bookings"][0]
        self.assertEqual(row["student"], "Пётр Петров")
        self.assertEqual(row["status"], "подтверждена")
        self.assertEqual(row["status_key"], "active")
        self.assertEqual(row["teacher"], "Анна Петрова")
        self.assertEqual(row["subject"], "Математика")
        self.assertEqual(row["time"], "16:00–17:00")
        self.assertEqual(row["date"], "25.12.2026, пт")
        self.assertEqual(len(ov["events"]), 1)
        self.assertIn("Новая запись", ov["events"][0]["text"])
        self.assertIn("Пётр Петров", ov["events"][0]["text"])

        # A подтверждает — занято.
        fail_a = self.callback("A", confirm_a["data"])
        self.assertTrue(fail_a["messages"][0]["text"].startswith(RESERVED_PHRASE), fail_a)
        self.assertEqual(fail_a["toast"], "Время педагога зарезервировано")
        alts = [b for b in flatten_buttons(fail_a) if b.get("data", "").startswith("slot:")]
        self.assertEqual([b["text"] for b in alts], [
            "25.12, пт · 15:00 · Анна П.",
            "25.12, пт · 17:00 · Анна П.",
            "25.12, пт · 18:00 · Анна П.",
        ])
        self.assertEqual(self.overview()["stats"]["active"], 1)

        # A выбирает альтернативу 15:00 → подтверждение → успех.
        alt_confirm = self.callback("A", alts[0]["data"])
        self.assertIn("Проверьте данные записи", alt_confirm["messages"][0]["text"])
        self.assertIn("15:00–16:00", alt_confirm["messages"][0]["text"])
        done_a = self.callback("A", find_button(alt_confirm, prefix="confirm:")["data"])
        self.assertIn("Вы записаны!", done_a["messages"][0]["text"])

        ov = self.overview()
        self.assertEqual(ov["stats"]["active"], 2)
        self.assertEqual(ov["stats"]["free"], 26)
        # Новые записи сверху: A (15:00) добавлен последним.
        self.assertEqual([r["student"] for r in ov["bookings"]], ["Иван Иванов", "Пётр Петров"])
        self.assertEqual(ov["bookings"][0]["time"], "15:00–16:00")
        self.assertEqual(len(ov["events"]), 2)

        # «Мои записи» для каждого ученика показывает только его запись.
        my_a = self.callback("A", "m:my")
        self.assertIn("Иван Иванов", my_a["messages"][0]["text"])
        cancel_btn = find_button(my_a, prefix="cancel:")
        my_b = self.callback("B", "m:my")
        self.assertIn("Пётр Петров", my_b["messages"][0]["text"])
        self.assertNotIn("Иван Иванов", my_b["messages"][0]["text"])

        # A отменяет свою запись.
        ask_cancel = self.callback("A", cancel_btn["data"])
        self.assertIn("Отменить это занятие?", ask_cancel["messages"][0]["text"])
        cancelled = self.callback("A", find_button(ask_cancel, prefix="cancelyes:")["data"])
        self.assertIn("Запись отменена", cancelled["messages"][0]["text"])

        ov = self.overview()
        self.assertEqual(ov["stats"]["active"], 1)
        self.assertEqual(ov["stats"]["free"], 27)
        self.assertEqual(len(ov["bookings"]), 2)  # история сохраняется
        statuses = {r["student"]: r["status_key"] for r in ov["bookings"]}
        self.assertEqual(statuses["Иван Иванов"], "cancelled")
        self.assertEqual(statuses["Пётр Петров"], "active")
        self.assertEqual(len(ov["events"]), 3)
        self.assertIn("Отмена записи", ov["events"][0]["text"])

    def test_api_validation_and_errors(self):
        self.assertEqual(self.client.post("/api/message", json={"text": "привет"}).status_code, 400)
        self.assertEqual(self.client.post("/api/message", json={"chat_id": "", "text": "привет"}).status_code, 400)
        self.assertEqual(self.client.post("/api/callback", json={"data": "m:book"}).status_code, 400)
        self.assertEqual(self.client.post("/api/callback", json={"chat_id": "A"}).status_code, 200)
        resp = self.client.get("/api/overview")
        self.assertEqual(resp.headers.get("Cache-Control"), "no-store")

    def test_free_text_and_help_api(self):
        r = self.message("C", "Хочу записаться")
        self.assertIn("Шаг 1 из 3. Выберите предмет", r["messages"][0]["text"])
        r = self.message("C", "Сколько стоит?")
        self.assertIn("Стоимость занятия указана", r["messages"][0]["text"])
        r = self.message("C", "Где вы находитесь?")
        self.assertIn("Москва, ул. Лесная, 7", r["messages"][0]["text"])
        r = self.message("C", "/whoami")
        self.assertIn("C", r["messages"][0]["text"])
        r = self.message("C", "/my")
        self.assertIn("нет активных записей", r["messages"][0]["text"])


if __name__ == "__main__":
    unittest.main()
