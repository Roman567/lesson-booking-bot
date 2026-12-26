from __future__ import annotations

import base64
import json
import re
import tempfile
import unittest
from datetime import date, time
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from tests.helpers import (
    FIXED_NOW,
    FixedClock,
    all_buttons,
    choose_slot,
    confirm,
    enter_contact,
    find_button,
    make_config,
    open_subject,
    pick_slot,
    reply_text,
    slot_buttons,
)
from bot_zapisi.conversation import BookingBot, RESERVED_PHRASE
from bot_zapisi.google_client import GoogleSheetsClient, GoogleSheetsError, a1, col_letter
from bot_zapisi.google_store import (
    BOOKINGS_SHEET,
    EXCEPTIONS_SHEET,
    HEADERS_BOOKINGS,
    HEADERS_EXCEPTIONS,
    HEADERS_SCHEDULE,
    SCHEDULE_SHEET,
    GoogleSheetsStore,
    booking_to_row,
)
from bot_zapisi.models import (
    ACTIVE_STATUS,
    CANCELLED_STATUS,
    Booking,
    ExceptionWindow,
    Slot,
)
from bot_zapisi.schedule import generate_candidates, is_slot_free

A1_RE = re.compile(r"^'((?:[^']|'')+)'!([A-Z]+)(\d+):([A-Z]+)(\d+)$")


def _col_to_num(letters: str) -> int:
    number = 0
    for ch in letters:
        number = number * 26 + (ord(ch) - 64)
    return number


def _num_to_col(number: int) -> str:
    return col_letter(number)


class FakeGoogleClient:
    """In-memory замена GoogleSheetsClient: те же методы, без сети."""

    def __init__(self):
        self.sheets: dict[str, list[list[str]]] = {}
        self.calls: list[tuple] = []

    # ---- A1 ----
    def _parse(self, range_: str):
        match = A1_RE.match(range_)
        if not match:
            raise AssertionError(f"FakeGoogleClient: не разобрать диапазон {range_!r}")
        title = match.group(1).replace("''", "'")
        return (
            title,
            _col_to_num(match.group(2)),
            int(match.group(3)),
            _col_to_num(match.group(4)),
            int(match.group(5)),
        )

    @staticmethod
    def _pad_row(row: list[str], cols: int) -> list[str]:
        if len(row) < cols:
            row.extend([""] * (cols - len(row)))
        return row

    def _trim(self, sheet: list[list[str]]) -> None:
        while len(sheet) > 1 and all(c == "" for c in sheet[-1]):
            sheet.pop()

    def _ensure_cell(self, title: str, row: int, col: int) -> None:
        if title not in self.sheets:
            self.sheets[title] = []
        rows = self.sheets[title]
        while len(rows) < row:
            rows.append([])
        for r in rows:
            if len(r) < col:
                r.extend([""] * (col - len(r)))

    # ---- API ----
    def ensure_schema(self, headers_by_sheet: dict[str, list[str]]) -> None:
        self.calls.append(("ensure_schema", tuple(headers_by_sheet)))
        for title, headers in headers_by_sheet.items():
            if title not in self.sheets or not self.sheets[title]:
                self.sheets[title] = [list(headers)]
            elif not any(str(c).strip() for c in self.sheets[title][0]):
                self.sheets[title][0] = list(headers)

    def get_values(self, range_: str) -> list[list[str]]:
        self.calls.append(("get_values", range_))
        title, c1, r1, c2, r2 = self._parse(range_)
        rows = self.sheets.get(title, [])
        out: list[list[str]] = []
        for row in rows[r1 - 1 : r2]:
            cells = list(row[:c2])
            if len(cells) < c2:
                cells += [""] * (c2 - len(cells))
            cells = cells[c1 - 1 : c2]
            # как Google: убираем пустые клетки в конце строки
            while cells and cells[-1] == "":
                cells.pop()
            out.append(cells)
        # как Google: убираем пустые строки в конце ответа
        while out and not any(str(c).strip() for c in out[-1]):
            out.pop()
        return out

    def batch_get(self, ranges: list[str]) -> list[list[list[str]]]:
        self.calls.append(("batch_get", tuple(ranges)))
        return [self.get_values(r) for r in ranges]

    def update_values(self, range_: str, values: list[list[str]]) -> dict:
        self.calls.append(("update_values", range_, [list(r) for r in values]))
        title, c1, r1, c2, r2 = self._parse(range_)
        for i, row in enumerate(values):
            row_index = r1 + i
            for j, value in enumerate(row):
                col_index = c1 + j
                if col_index > c2:
                    break
                self._ensure_cell(title, row_index, col_index)
                self.sheets[title][row_index - 1][col_index - 1] = "" if value is None else str(value)
        return {}

    def append_values(self, range_: str, values: list[list[str]]) -> dict:
        self.calls.append(("append_values", range_, [list(r) for r in values]))
        title, _c1, _r1, _c2, _r2 = self._parse(range_)
        if title not in self.sheets:
            self.sheets[title] = []
        sheet = self.sheets[title]
        self._trim(sheet)
        for row in values:
            sheet.append(["" if v is None else str(v) for v in row])
        return {"updates": {"updatedRows": len(values)}}

    def clear_values(self, range_: str) -> dict:
        self.calls.append(("clear_values", range_))
        title, c1, r1, c2, r2 = self._parse(range_)
        sheet = self.sheets.get(title, [])
        for row_index in range(r1, min(r2, len(sheet)) + 1):
            row = sheet[row_index - 1]
            for col_index in range(c1, min(c2, len(row)) + 1):
                row[col_index - 1] = ""
        if title in self.sheets:
            self._trim(self.sheets[title])
        return {}

    # ---- helpers для тестов ----
    def rows(self, title: str) -> list[list[str]]:
        return [list(r) for r in self.sheets.get(title, [])]


class RacingFakeGoogleClient(FakeGoogleClient):
    """Позволяет вставить чужую строку прямо перед нашим append (имитация гонки)."""

    def __init__(self):
        super().__init__()
        self.before_next_append = None

    def append_values(self, range_: str, values: list[list[str]]) -> dict:
        hook = self.before_next_append
        self.before_next_append = None
        if hook is not None:
            hook(self)
        return super().append_values(range_, values)


def make_google_env(tmp_path, client=None):
    cfg = make_config(tmp_path, storage_mode="google")
    client = client or FakeGoogleClient()
    store = GoogleSheetsStore(cfg, client=client)
    store.ensure_schema()
    return cfg, store, client


def candidate(store: GoogleSheetsStore, teacher: str, day: date, start: time) -> Slot:
    candidates = generate_candidates(store.list_templates(), FIXED_NOW, 14, 60)
    return next(s for s in candidates if s.teacher == teacher and s.date == day and s.start == start)


class GoogleSheetsStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg, self.store, self.client = make_google_env(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_01_schema_and_seed(self):
        self.assertEqual(self.client.sheets[SCHEDULE_SHEET][0], HEADERS_SCHEDULE)
        self.assertEqual(self.client.sheets[EXCEPTIONS_SHEET][0], HEADERS_EXCEPTIONS)
        self.assertEqual(self.client.sheets[BOOKINGS_SHEET][0], HEADERS_BOOKINGS)
        self.assertEqual(set(self.client.sheets), {SCHEDULE_SHEET, EXCEPTIONS_SHEET, BOOKINGS_SHEET})

        self.assertTrue(self.store.seed_demo())
        self.assertFalse(self.store.seed_demo())  # повторно не дублирует
        self.assertEqual(len(self.client.rows(SCHEDULE_SHEET)), 1 + 12)
        templates = self.store.list_templates()
        self.assertEqual(len(templates), 12)
        self.assertIn("math-anna-fri", [t.id for t in templates])
        anna = next(t for t in templates if t.id == "math-anna-fri")
        self.assertEqual((anna.teacher, anna.subject, anna.weekday, anna.start, anna.end),
                         ("Анна Петрова", "Математика", 4, time(15, 0), time(19, 0)))
        self.assertEqual(anna.duration_min, 60)
        self.assertEqual(anna.format, "офлайн")
        self.assertEqual(anna.price, "1 500 ₽")

    def test_02_exceptions_and_manual_booking_parsing(self):
        self.store.seed_demo()
        self.client.update_values(
            a1(EXCEPTIONS_SHEET, "A2:D5"),
            [
                ["25.12.2026", "", "Анна Петрова", "отпуск"],
                ["25.12.2026", "16:00", "Анна Петрова", "точка"],
                ["2026-12-25", "12:00–14:00", "", "обед"],
                ["плохая дата", "12:00", "", ""],
            ],
        )
        exceptions = self.store.list_exceptions()
        self.assertEqual(len(exceptions), 3)
        whole, point, interval = exceptions
        self.assertTrue(whole.whole_day)
        self.assertEqual(whole.teacher, "Анна Петрова")
        self.assertTrue(point.is_point)
        self.assertEqual((point.start, point.end), (time(16, 0), time(16, 0)))
        self.assertEqual((interval.start, interval.end), (time(12, 0), time(14, 0)))
        self.assertEqual(interval.teacher, "")

        # Ручная запись администратора: без ID и с датой в русском формате.
        self.client.append_values(
            a1(BOOKINGS_SHEET, "A1:N1"),
            [["", "24.12.2026 10:00", "25.12.2026", "16:00", "60", "Анна Петрова", "Математика",
              "офлайн", "Ручная запись", "+79990000000", "", "подтверждена", "", "добавил администратор"]],
        )
        bookings = self.store.list_bookings()
        self.assertEqual(len(bookings), 1)
        manual = bookings[0]
        self.assertEqual(manual.id, "ROW2")
        self.assertEqual(manual.row, 2)
        self.assertEqual((manual.date, manual.start, manual.duration_min), (date(2026, 12, 25), time(16, 0), 60))
        self.assertTrue(manual.is_active)
        self.assertEqual(manual.chat_id, "")

        slot16 = candidate(self.store, "Анна Петрова", date(2026, 12, 25), time(16, 0))
        slot17 = candidate(self.store, "Анна Петрова", date(2026, 12, 25), time(17, 0))
        slot15 = candidate(self.store, "Анна Петрова", date(2026, 12, 25), time(15, 0))
        # Пока в исключениях есть «отпуск» на весь день, занят любой слот Анны 25.12.
        for slot in (slot15, slot16, slot17):
            self.assertFalse(is_slot_free(slot, bookings, exceptions))

        # Убираем строку «отпуск» — остаются точка 16:00 и обед 12:00–14:00 (для всех педагогов).
        self.client.update_values(a1(EXCEPTIONS_SHEET, "A2:D2"), [["", "", "", ""]])
        exceptions2 = self.store.list_exceptions()
        self.assertEqual(len(exceptions2), 2)
        self.assertFalse(is_slot_free(slot16, bookings, exceptions2))  # ручная запись 16:00–17:00 и точка 16:00
        self.assertTrue(is_slot_free(slot17, bookings, exceptions2))   # 17:00 свободен
        self.assertTrue(is_slot_free(slot15, bookings, exceptions2))   # 15:00–16:00 не пересекается с обедом 12–14
        # А вот слот 12:00–13:00 у другого педагога в тот же день заблокирован обедом 12:00–14:00.
        other_noon = Slot(
            template_id="x", teacher="Игорь Соколов", subject="Физика", date=date(2026, 12, 25),
            start=time(12, 0), end=time(13, 0), duration_min=60,
        )
        self.assertFalse(is_slot_free(other_noon, [], exceptions2))

    def test_03_atomic_book_reschedule_cancel_in_sheet(self):
        self.store.seed_demo()
        anna15 = candidate(self.store, "Анна Петрова", date(2026, 12, 25), time(15, 0))
        anna17 = candidate(self.store, "Анна Петрова", date(2026, 12, 25), time(17, 0))
        anna18 = candidate(self.store, "Анна Петрова", date(2026, 12, 25), time(18, 0))

        r1 = self.store.atomic_book(anna15, "Иван Иванов", "+79991234567", "A", FIXED_NOW)
        self.assertEqual(r1.status, "booked")
        b1 = r1.booking
        self.assertIsNotNone(b1.row)
        self.assertEqual(b1.row, 2)
        rows = self.client.rows(BOOKINGS_SHEET)
        self.assertEqual(len(rows), 2)  # шапка + 1 запись
        self.assertEqual(rows[1], booking_to_row(b1))
        self.assertEqual(rows[1][0], b1.id)
        self.assertEqual(rows[1][10], "A")
        self.assertEqual(rows[1][11], "подтверждена")
        self.assertEqual(rows[1][9], "+79991234567")

        # Конфликт: другой ученик на то же время.
        r2 = self.store.atomic_book(anna15, "Пётр", "+79990000002", "B", FIXED_NOW)
        self.assertEqual(r2.status, "teacher_busy")
        self.assertEqual(r2.existing.id, b1.id)
        self.assertEqual(len(self.client.rows(BOOKINGS_SHEET)), 2)

        # Успешный перенос: старая строка обновляется, новая добавляется.
        rr = self.store.atomic_reschedule(b1.id, "A", anna18, FIXED_NOW)
        self.assertEqual(rr.status, "booked")
        new_b = rr.booking
        self.assertEqual(len(self.client.rows(BOOKINGS_SHEET)), 3)
        rows = self.client.rows(BOOKINGS_SHEET)
        old_row = next(r for r in rows[1:] if r[0] == b1.id)
        new_row = next(r for r in rows[1:] if r[0] == new_b.id)
        self.assertEqual(old_row[11], "перенесена")
        self.assertIn(new_b.id, old_row[13])
        self.assertEqual(new_row[11], "подтверждена")
        self.assertEqual(new_row[3], "18:00")
        self.assertIn(b1.id, new_row[13])
        self.assertEqual(new_row[8], "Иван Иванов")

        # Неудачный перенос на занятое время ничего не меняет.
        r_b = self.store.atomic_book(anna17, "Пётр", "+79990000002", "B", FIXED_NOW)
        self.assertEqual(r_b.status, "booked")
        rows_before = self.client.rows(BOOKINGS_SHEET)
        fail = self.store.atomic_reschedule(new_b.id, "A", anna17, FIXED_NOW)
        self.assertEqual(fail.status, "teacher_busy")
        self.assertEqual(self.client.rows(BOOKINGS_SHEET), rows_before)
        self.assertTrue(self.store.get_booking(new_b.id).is_active)

        # Отмена обновляет строку, а не добавляет новую.
        cancel = self.store.cancel_booking(new_b.id, "A", FIXED_NOW)
        self.assertEqual(cancel.status, "cancelled")
        self.assertEqual(len(self.client.rows(BOOKINGS_SHEET)), 4)
        row_cancelled = next(r for r in self.client.rows(BOOKINGS_SHEET) if r[0] == new_b.id)
        self.assertEqual(row_cancelled[11], "отменена")
        self.assertIn("Отменена учеником", row_cancelled[13])
        # Чужая отмена
        foreign = self.store.cancel_booking(r_b.booking.id, "A", FIXED_NOW)
        self.assertEqual(foreign.status, "not_found")

    def test_04_post_append_race_guard_cancels_later_row(self):
        self.store.seed_demo()
        racing = RacingFakeGoogleClient()
        store = GoogleSheetsStore(self.cfg, client=racing)
        store.ensure_schema()
        # Перезаполним расписание в новом клиенте (ensure_schema уже создал листы).
        store.seed_demo(force=True)
        slot = candidate(store, "Анна Петрова", date(2026, 12, 25), time(16, 0))

        competitor = Booking(
            id="RIVAL1", created_at="2026-12-24 12:00:00", date=date(2026, 12, 25), start=time(16, 0),
            duration_min=60, teacher="Анна Петрова", subject="Математика", format="офлайн",
            student_name="Пётр", phone="+79990000002", chat_id="B", status=ACTIVE_STATUS,
            updated_at="2026-12-24 12:00:00", comment="",
        )

        def inject_rival(client: RacingFakeGoogleClient):
            # Параллельный процесс успел добавить свою запись раньше нашей.
            FakeGoogleClient.append_values(client, a1(BOOKINGS_SHEET, "A1:N1"), [booking_to_row(competitor)])

        racing.before_next_append = inject_rival
        result = store.atomic_book(slot, "Иван Иванов", "+79991234567", "A", FIXED_NOW)

        self.assertEqual(result.status, "teacher_busy")
        self.assertEqual(result.existing.id, "RIVAL1")
        rows = racing.rows(BOOKINGS_SHEET)
        active = [r for r in rows[1:] if r[11] == "подтверждена"]
        self.assertEqual([r[0] for r in active], ["RIVAL1"])
        ours = next(r for r in rows[1:] if r[8] == "Иван Иванов")
        self.assertEqual(ours[11], "отменена")
        self.assertIn("Автоотмена", ours[13])
        self.assertEqual(len(rows), 3)  # шапка + соперник + наша автоотменённая строка

    def test_05_reschedule_race_rolls_back_old_booking(self):
        race_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(race_tmp.cleanup)
        racing = RacingFakeGoogleClient()
        cfg, store, client = make_google_env(race_tmp.name, client=racing)
        try:
            store.seed_demo(force=True)
            slot15 = candidate(store, "Анна Петрова", date(2026, 12, 25), time(15, 0))
            slot17 = candidate(store, "Анна Петрова", date(2026, 12, 25), time(17, 0))
            first = store.atomic_book(slot15, "Иван Иванов", "+79991234567", "A", FIXED_NOW).booking
            original_rows = racing.rows(BOOKINGS_SHEET)
            original_old_row = next(r for r in original_rows[1:] if r[0] == first.id)

            rival = Booking(
                id="RIVAL2", created_at="2026-12-24 12:00:01", date=date(2026, 12, 25), start=time(17, 0),
                duration_min=60, teacher="Анна Петрова", subject="Математика", format="офлайн",
                student_name="Пётр", phone="+79990000002", chat_id="C", status=ACTIVE_STATUS,
                updated_at="2026-12-24 12:00:01", comment="",
            )

            def inject_rival(client_: RacingFakeGoogleClient):
                FakeGoogleClient.append_values(client_, a1(BOOKINGS_SHEET, "A1:N1"), [booking_to_row(rival)])

            racing.before_next_append = inject_rival
            result = store.atomic_reschedule(first.id, "A", slot17, FIXED_NOW)

            self.assertEqual(result.status, "teacher_busy")
            self.assertEqual(result.existing.id, "RIVAL2")
            rows = racing.rows(BOOKINGS_SHEET)
            active = [r for r in rows[1:] if r[11] == "подтверждена"]
            self.assertEqual(sorted(r[0] for r in active), sorted(["RIVAL2", first.id]))
            old_row = next(r for r in rows[1:] if r[0] == first.id)
            self.assertEqual(old_row[11], "подтверждена")
            self.assertEqual(old_row[13], original_old_row[13])  # комментарий восстановлен
            self.assertEqual(old_row[12], original_old_row[12])
            cancelled_new = next(r for r in rows[1:] if r[0] not in (first.id, "RIVAL2"))
            self.assertEqual(cancelled_new[11], "отменена")
            self.assertIn("Автоотмена", cancelled_new[13])
            self.assertEqual(old_row[3], "15:00")
            # Старая запись по-прежнему занимает 15:00, а 17:00 занят соперником.
            self.assertFalse(is_slot_free(slot15, store.list_bookings(), []))
            self.assertFalse(is_slot_free(slot17, store.list_bookings(), []))
        finally:
            pass

    def test_06_force_reset_clears_bookings_and_keeps_headers(self):
        self.store.seed_demo()
        slot = candidate(self.store, "Анна Петрова", date(2026, 12, 25), time(16, 0))
        self.assertEqual(self.store.atomic_book(slot, "Иван", "+79990000001", "A", FIXED_NOW).status, "booked")
        self.assertEqual(len(self.store.list_bookings()), 1)
        self.assertTrue(self.store.seed_demo(force=True))
        self.assertEqual(len(self.store.list_bookings()), 0)
        self.assertEqual(len(self.store.list_templates()), 12)
        self.assertEqual(self.client.rows(BOOKINGS_SHEET)[0], HEADERS_BOOKINGS)
        self.assertEqual(len(self.client.rows(BOOKINGS_SHEET)), 1)

    def test_07_conversation_with_google_store(self):
        self.store.seed_demo()
        clock = FixedClock(FIXED_NOW)
        events: list[str] = []
        bot = BookingBot(self.cfg, self.store, now_fn=clock, notify_admin=events.append)

        # A бронирует 25.12 15:00.
        slot_btn, r = choose_slot(bot, "A", "Математика", "25.12, пт · 15:00 · Анна")
        r = enter_contact(bot, "A", "Иван Иванов", "+7 999 123-45-67")
        r = confirm(r, bot, "A")
        self.assertIn("Вы записаны!", reply_text(r))
        self.assertEqual(len(self.client.rows(BOOKINGS_SHEET)), 2)
        a_booking = self.store.list_bookings()[0]

        # A выбирает для переноса 25.12 17:00 и видит подтверждение, но пока не подтверждает.
        r_move = bot.handle_callback("A", f"move:{a_booking.id}")
        target = pick_slot(r_move, "25.12, пт · 17:00 · Анна")
        r_conf = bot.handle_callback("A", target.data)
        self.assertIn("Подтвердите перенос записи", reply_text(r_conf))

        # B в это время бронирует 25.12 17:00.
        listing_b = open_subject(bot, "B", "Математика")
        b_slot = pick_slot(listing_b, "25.12, пт · 17:00 · Анна")
        bot.handle_callback("B", b_slot.data)
        bot.handle_message("B", "Пётр Петров")
        r = bot.handle_message("B", "+7 999 000-00-02")
        r = confirm(r, bot, "B")
        self.assertIn("Вы записаны!", reply_text(r))

        # A подтверждает перенос — 17:00 уже занято, старая запись сохраняется.
        r_fail = confirm(r_conf, bot, "A")
        self.assertTrue(reply_text(r_fail).startswith(RESERVED_PHRASE), reply_text(r_fail))
        self.assertIn(f"Текущая запись №{a_booking.id} сохранена", reply_text(r_fail))
        self.assertTrue(self.store.get_booking(a_booking.id).is_active)
        self.assertEqual(len(self.store.list_bookings()), 2)
        self.assertEqual(len(self.client.rows(BOOKINGS_SHEET)), 3)

        # A выбирает альтернативу 16:00 и успешно переносится.
        alts = slot_buttons(r_fail)
        r_alt = bot.handle_callback("A", alts[0].data)
        r_ok = confirm(r_alt, bot, "A")
        self.assertIn("Занятие перенесено.", reply_text(r_ok))
        prev = self.store.get_booking(a_booking.id)
        self.assertEqual(prev.status, "перенесена")
        active = [b for b in self.store.list_bookings() if b.is_active]
        self.assertEqual(len(active), 2)
        self.assertEqual(sorted(b.start.strftime("%H:%M") for b in active), ["16:00", "17:00"])
        rows = self.client.rows(BOOKINGS_SHEET)
        self.assertEqual(len(rows), 4)  # шапка + 2 записи + новая строка переноса
        self.assertEqual(sum(1 for r in rows[1:] if r[11] == "подтверждена"), 2)
        self.assertEqual(sum(1 for r in rows[1:] if r[11] == "перенесена"), 1)
        self.assertIn("Перенос записи", events[-1])
        # В таблице не осталось активных дублей на 16:00/17:00.
        self.assertEqual(len({(r[2], r[3], r[5]) for r in rows[1:] if r[11] == "подтверждена"}), 2)


class StubResponse:
    def __init__(self, status_code=200, payload=None, text=None):
        self.status_code = status_code
        self._payload = payload
        self.text = text if text is not None else json.dumps(payload or {}, ensure_ascii=False)
        self.content = self.text.encode("utf-8")

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class StubHTTP:
    def __init__(self, handler):
        self.handler = handler
        self.requests: list[dict] = []
        self.token_calls = 0

    def post(self, url, data=None, timeout=None, json=None):
        self.requests.append({"method": "POST_TOKEN_OR_JSON", "url": url, "data": data, "timeout": timeout, "json": json})
        if url.endswith("/token"):
            self.token_calls += 1
        return self.handler("POST", url, data, json, None)

    def request(self, method, url, headers=None, params=None, json=None, timeout=None):
        self.requests.append({"method": method, "url": url, "headers": headers, "params": params, "json": json})
        return self.handler(method, url, None, json, params)


class GoogleClientTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.pem = cls.private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        ).decode("ascii")
        cls.creds = {
            "type": "service_account",
            "client_email": "booking-bot@test-project.iam.gserviceaccount.com",
            "private_key": cls.pem,
            "token_uri": "https://oauth2.googleapis.com/token",
        }

    def test_a1_helpers(self):
        self.assertEqual(col_letter(1), "A")
        self.assertEqual(col_letter(14), "N")
        self.assertEqual(col_letter(27), "AA")
        self.assertEqual(a1("Записи", "A1:N5000"), "'Записи'!A1:N5000")
        self.assertEqual(a1("Мой лист", "A1:B2"), "'Мой лист'!A1:B2")

    def test_jwt_token_and_values_get(self):
        def handler(method, url, data, json_body, params):
            if url == "https://oauth2.googleapis.com/token":
                return StubResponse(200, {"access_token": "tok-1", "expires_in": 3600})
            if "/values/" in url and method == "GET":
                return StubResponse(200, {"values": [["ID", "Педагог"], ["p1", "Анна"]]})
            raise AssertionError(f"Неожиданный запрос {method} {url}")

        http = StubHTTP(handler)
        client = GoogleSheetsClient("sheet-id-123", credentials_info=self.creds, session=http)
        self.assertEqual(client.service_account_email, "booking-bot@test-project.iam.gserviceaccount.com")
        rows = client.get_values(a1("Расписание", "A1:J5000"))
        self.assertEqual(rows, [["ID", "Педагог"], ["p1", "Анна"]])
        self.assertEqual(http.token_calls, 1)

        # Проверяем JWT: подпись, claims, scope, aud.
        token_req = http.requests[0]
        self.assertEqual(token_req["url"], "https://oauth2.googleapis.com/token")
        self.assertEqual(token_req["data"]["grant_type"], "urn:ietf:params:oauth:grant-type:jwt-bearer")
        assertion = token_req["data"]["assertion"]
        header_b64, claims_b64, sig_b64 = assertion.split(".")
        claims = json.loads(base64.urlsafe_b64decode(claims_b64 + "=="))
        self.assertEqual(claims["iss"], "booking-bot@test-project.iam.gserviceaccount.com")
        self.assertEqual(claims["scope"], "https://www.googleapis.com/auth/spreadsheets")
        self.assertEqual(claims["aud"], "https://oauth2.googleapis.com/token")
        self.assertGreater(claims["exp"], claims["iat"])
        signature = base64.urlsafe_b64decode(sig_b64 + "==")
        self.private_key.public_key().verify(
            signature, f"{header_b64}.{claims_b64}".encode("ascii"), padding.PKCS1v15(), hashes.SHA256()
        )

        req = http.requests[1]
        self.assertEqual(req["method"], "GET")
        self.assertIn("https://sheets.googleapis.com/v4/spreadsheets/sheet-id-123/values/", req["url"])
        self.assertIn("%D0%A0%D0%B0%D1%81%D0%BF%D0%B8%D1%81%D0%B0%D0%BD%D0%B8%D0%B5", req["url"])  # «Расписание»
        self.assertEqual(req["headers"]["Authorization"], "Bearer tok-1")
        self.assertEqual(req["params"], {"valueRenderOption": "FORMATTED_VALUE"})

        # Второй запрос использует закэшированный токен.
        client.get_values(a1("Расписание", "A1:J5000"))
        self.assertEqual(http.token_calls, 1)

    def test_batch_get_append_update_clear_urls(self):
        calls = []

        def handler(method, url, data, json_body, params):
            calls.append((method, url, params, json_body))
            if url.endswith("/token"):
                return StubResponse(200, {"access_token": "tok-2", "expires_in": 3600})
            if url.endswith(":batchGet"):
                return StubResponse(200, {"valueRanges": [
                    {"range": "a", "values": [["h1"], ["v1"]]},
                    {"range": "b"},  # нет values — пустой список
                ]})
            if url.endswith(":append"):
                return StubResponse(200, {"updates": {"updatedRows": 1}})
            if url.endswith(":clear"):
                return StubResponse(200, {})
            if method == "PUT":
                return StubResponse(200, {"updatedRows": 1})
            if method == "GET" and "/values/" not in url and url.endswith("/sheet-id"):
                return StubResponse(200, {"sheets": [{"properties": {"title": "Расписание"}}]})
            raise AssertionError(f"Неожиданный запрос {method} {url}")

        http = StubHTTP(handler)
        client = GoogleSheetsClient("sheet-id", credentials_info=self.creds, session=http)
        result = client.batch_get(["'Расписание'!A1:J5000", "'Записи'!A1:N5000"])
        self.assertEqual(result, [[["h1"], ["v1"]], []])
        batch_call = next(c for c in calls if c[1].endswith(":batchGet"))
        self.assertIn(("ranges", "'Расписание'!A1:J5000"), batch_call[2])
        self.assertIn(("ranges", "'Записи'!A1:N5000"), batch_call[2])

        client.append_values(a1("Записи", "A1:N1"), [["A", "B"]])
        append_call = next(c for c in calls if c[1].endswith(":append"))
        self.assertEqual(append_call[0], "POST")
        self.assertEqual(append_call[2]["valueInputOption"], "RAW")
        self.assertEqual(append_call[2]["insertDataOption"], "INSERT_ROWS")
        self.assertEqual(append_call[3], {"values": [["A", "B"]]})

        client.update_values(a1("Записи", "A2:N2"), [["C"]])
        update_call = next(c for c in calls if c[0] == "PUT")
        self.assertEqual(update_call[2], {"valueInputOption": "RAW", "includeValuesInResponse": "false"})

        client.clear_values(a1("Записи", "A2:N5000"))
        clear_call = next(c for c in calls if c[1].endswith(":clear"))
        self.assertEqual(clear_call[0], "POST")

        self.assertEqual(client.get_sheet_titles(), ["Расписание"])

    def test_errors_are_human_readable_and_401_retries(self):
        state = {"api_calls": 0, "token_calls": 0}

        def handler(method, url, data, json_body, params):
            if url.endswith("/token"):
                state["token_calls"] += 1
                return StubResponse(200, {"access_token": f"tok-{state['token_calls']}", "expires_in": 3600})
            state["api_calls"] += 1
            if state["api_calls"] == 1:
                return StubResponse(401, {"error": {"message": "Invalid Credentials"}})
            if state["api_calls"] == 2:
                return StubResponse(403, {"error": {"message": "The caller does not have permission"}})
            if state["api_calls"] == 3:
                return StubResponse(404, {"error": {"message": "Requested entity was not found."}})
            raise AssertionError("сюда не должны доходить")

        client = GoogleSheetsClient("sheet-id", credentials_info=self.creds, session=StubHTTP(handler))
        # 401 → сброс токена и повтор → 403 с подсказкой про сервисный аккаунт.
        with self.assertRaises(GoogleSheetsError) as ctx:
            client.get_values("'Записи'!A1:N10")
        message = str(ctx.exception)
        self.assertIn("403", message)
        self.assertIn("booking-bot@test-project.iam.gserviceaccount.com", message)
        self.assertEqual(state["token_calls"], 2)  # первый токен + повторный после 401

        with self.assertRaises(GoogleSheetsError) as ctx2:
            client.get_values("'Записи'!A1:N10")
        self.assertIn("404", str(ctx2.exception))
        self.assertIn("booking-bot@test-project.iam.gserviceaccount.com", str(ctx2.exception))

    def test_bad_credentials_file(self):
        with self.assertRaises(GoogleSheetsError) as ctx:
            GoogleSheetsClient("sheet", credentials_file="/nonexistent/creds.json")
        self.assertIn("не найден", str(ctx.exception))
        with self.assertRaises(GoogleSheetsError):
            GoogleSheetsClient("sheet", credentials_info={"type": "authorized_user"})
        with self.assertRaises(GoogleSheetsError):
            GoogleSheetsClient("", credentials_info=self.creds)


if __name__ == "__main__":
    unittest.main()
