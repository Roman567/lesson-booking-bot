from __future__ import annotations

import tempfile
import unittest
from datetime import date, time

from tests.helpers import (
    FIXED_NOW,
    all_buttons,
    book_completely,
    choose_slot,
    confirm,
    enter_contact,
    find_button,
    has_button,
    make_bot,
    open_subject,
    pick_slot,
    reply_text,
    slot_buttons,
)
from bot_zapisi.conversation import RESERVED_PHRASE
from bot_zapisi.models import ExceptionWindow, Outgoing, Reply


class BotTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg, self.store, self.clock, self.events, self.bot = make_bot(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def active(self):
        return [b for b in self.store.list_bookings() if b.is_active]


class StartAndMenuTests(BotTestCase):
    def test_start_and_subject_flow(self):
        r = self.bot.handle_message("A", "/start", first_name="Иван")
        text = reply_text(r)
        self.assertIn("Здравствуйте, Иван!", text)
        self.assertIn("бот записи (Центр «Маяк»)", text)
        self.assertEqual(
            [b.text for b in all_buttons(r)],
            ["Записаться на занятие", "Свободное время", "Мои записи", "Вопросы и контакты"],
        )

        r = self.bot.handle_callback("A", "m:book")
        self.assertIn("Шаг 1 из 3. Выберите предмет", reply_text(r))
        subjects = [b.text for b in all_buttons(r) if b.data.startswith("subj:")]
        self.assertEqual(subjects, ["Английский язык", "Математика", "Физика"])

        r = open_subject(self.bot, "A", "Математика")
        text = reply_text(r)
        self.assertIn("Свободное время · Математика", text)
        self.assertIn("1. 25.12, пт, 15:00–16:00 — Анна Петрова (офлайн, 1 500 ₽)", text)
        self.assertNotIn("Физика", text)
        labels = [b.text for b in slot_buttons(r)]
        self.assertEqual(len(labels), self.cfg.slot_page_size)
        self.assertEqual(labels[0], "25.12, пт · 15:00 · Анна П.")
        self.assertTrue(has_button(r, prefix="subj:", text_contains="Ещё →"))
        self.assertTrue(has_button(r, prefix="m:book", text_contains="Другой предмет"))

    def test_free_mode_and_pagination(self):
        r = self.bot.handle_callback("A", "m:free")
        self.assertIn("Свободное время\nВыберите предмет", reply_text(r))

        self.tmp2 = tempfile.TemporaryDirectory()
        _cfg, _store, _clock, _events, bot = make_bot(self.tmp2.name, config_overrides={"slot_page_size": 2})
        try:
            r = open_subject(bot, "A", "Математика")
            first_labels = [b.text for b in slot_buttons(r)]
            self.assertEqual(first_labels, ["25.12, пт · 15:00 · Анна П.", "25.12, пт · 16:00 · Анна П."])
            self.assertFalse(has_button(r, text_contains="← Назад"))
            next_btn = find_button(r, text_contains="Ещё →")
            self.assertEqual(next_btn.data.count(":"), 2)
            r2 = bot.handle_callback("A", next_btn.data)
            second_labels = [b.text for b in slot_buttons(r2)]
            self.assertEqual(second_labels, ["25.12, пт · 17:00 · Анна П.", "25.12, пт · 18:00 · Анна П."])
            back_btn = find_button(r2, text_contains="← Назад")
            r3 = bot.handle_callback("A", back_btn.data)
            self.assertEqual([b.text for b in slot_buttons(r3)], first_labels)
            self.assertIn("2. 25.12, пт, 16:00–17:00 — Анна Петрова", reply_text(r))
        finally:
            self.tmp2.cleanup()

    def test_text_intents_help_and_commands(self):
        r = self.bot.handle_message("A", "Хочу записаться на занятие")
        self.assertIn("Шаг 1 из 3. Выберите предмет", reply_text(r))
        r = self.bot.handle_message("A", "Какие свободные окна есть?")
        self.assertIn("Свободное время\nВыберите предмет", reply_text(r))
        r = self.bot.handle_message("A", "Мои записи")
        self.assertIn("У вас пока нет активных записей", reply_text(r))
        r = self.bot.handle_message("A", "Сколько стоит занятие?")
        self.assertIn("Стоимость занятия указана в карточке", reply_text(r))
        self.assertIn("@mayak_admin", reply_text(r))
        r = self.bot.handle_message("A", "Где вы находитесь?")
        self.assertIn("Москва, ул. Лесная, 7", reply_text(r))
        r = self.bot.handle_message("A", "Привет, как дела?")
        self.assertIn("Выберите, что нужно", reply_text(r))
        r = self.bot.handle_message("A", "/help")
        self.assertIn("Как записаться", reply_text(r))
        r = self.bot.handle_message("A", "/whoami")
        self.assertIn("A", reply_text(r))
        r = self.bot.handle_message("A", "/unknown")
        self.assertIn("Не знаю такой команды", reply_text(r))
        r = self.bot.handle_callback("A", "wat:is:this")
        self.assertEqual(r.toast, "Кнопка устарела")
        self.assertIn("Кнопка устарела", reply_text(r))

    def test_empty_schedule(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            cfg, store, clock, events, bot = make_bot(tmp.name, templates=[])
            r = bot.handle_callback("A", "m:book")
            self.assertIn("нет доступных занятий", reply_text(r))
            self.assertIn("@mayak_admin", reply_text(r))
            r = bot.handle_callback("A", "slot:deadbeef00")
            self.assertIn("Это время уже недоступно", reply_text(r))
            self.assertIn("нет доступных занятий", reply_text(r))
        finally:
            tmp.cleanup()

    def test_cancel_while_entering_name(self):
        _, r = choose_slot(self.bot, "A", "Математика", "25.12, пт · 15:00 · Анна")
        self.assertIn("Как вас зовут", reply_text(r))
        r = self.bot.handle_message("A", "отмена")
        self.assertIn("отменил", reply_text(r))
        self.assertEqual(self.store.get_session("A")["state"], "idle")
        self.assertEqual(self.active(), [])
        r = self.bot.handle_callback("A", "m:my")
        self.assertIn("нет активных записей", reply_text(r))


class BookingFlowTests(BotTestCase):
    def test_full_new_booking_flow_and_validation(self):
        slot_btn, r = choose_slot(self.bot, "A", "Математика", "25.12, пт · 15:00 · Анна")
        self.assertIn("Как вас зовут", reply_text(r))
        self.assertIn("Стоимость: 1 500 ₽", reply_text(r))
        self.assertEqual(self.active(), [])  # до подтверждения запись не создаётся

        r = self.bot.handle_message("A", "12345")
        self.assertIn("Пожалуйста, напишите имя и фамилию", reply_text(r))
        self.assertEqual(self.store.get_session("A")["state"], "ask_name")

        r = self.bot.handle_message("A", "  Иван   Иванов ")
        self.assertIn("Приятно познакомиться, Иван Иванов!", reply_text(r))
        self.assertIn("телефон", reply_text(r).lower())
        self.assertEqual(self.store.get_session("A")["state"], "ask_phone")

        r = self.bot.handle_message("A", "123")
        self.assertIn("Не похоже на номер телефона", reply_text(r))
        self.assertEqual(self.store.get_session("A")["state"], "ask_phone")

        r = self.bot.handle_message("A", "8 (999) 123-45-67")
        text = reply_text(r)
        self.assertIn("Проверьте данные записи", text)
        self.assertIn("Когда: 25.12.2026, пт, 15:00–16:00 (60 мин)", text)
        self.assertIn("Формат: офлайн", text)
        self.assertIn("Стоимость: 1 500 ₽", text)
        self.assertIn("Ученик: Иван Иванов", text)
        self.assertIn("Телефон: +7 999 123-45-67", text)
        confirm_btn = find_button(r, prefix="confirm:")
        self.assertEqual(self.active(), [])

        r = self.bot.handle_callback("A", confirm_btn.data)
        text = reply_text(r)
        self.assertIn("Вы записаны!", text)
        self.assertIn("25.12.2026, пт, 15:00–16:00", text)
        self.assertIn("Педагог: Анна Петрова", text)
        self.assertEqual(r.toast, "Запись оформлена")

        bookings = self.store.list_bookings()
        self.assertEqual(len(bookings), 1)
        b = bookings[0]
        self.assertEqual(b.subject, "Математика")
        self.assertEqual(b.teacher, "Анна Петрова")
        self.assertEqual((b.date, b.start, b.duration_min), (date(2026, 12, 25), time(15, 0), 60))
        self.assertEqual(b.format, "офлайн")
        self.assertEqual(b.student_name, "Иван Иванов")
        self.assertEqual(b.phone, "+79991234567")
        self.assertEqual(b.chat_id, "A")
        self.assertEqual(b.status, "подтверждена")
        self.assertEqual(b.created_at, "2026-12-24 12:00:00")
        self.assertIn(b.id, text)

        self.assertEqual(len(self.events), 1)
        self.assertIn("Новая запись", self.events[0])
        self.assertIn("Иван Иванов", self.events[0])
        self.assertEqual(self.store.get_session("A")["state"], "idle")
        self.assertEqual(self.store.get_session("A")["data"], {})
        profile = self.store.get_profile("A")
        self.assertEqual(profile, {"name": "Иван Иванов", "phone": "+79991234567"})

        # Повторное нажатие «Подтвердить» не создаёт дубль и не говорит «зарезервировано».
        r2 = self.bot.handle_callback("A", confirm_btn.data)
        self.assertIn("Вы уже записаны", reply_text(r2))
        self.assertNotIn("зарезервировано", reply_text(r2).lower())
        self.assertEqual(len(self.store.list_bookings()), 1)

        # Профиль сохранён: следующая запись сразу показывает подтверждение.
        _, r3 = choose_slot(self.bot, "A", "Математика", "25.12, пт · 17:00 · Анна")
        text3 = reply_text(r3)
        self.assertIn("Проверьте данные записи", text3)
        self.assertIn("Ученик: Иван Иванов", text3)
        self.assertNotIn("Как вас зовут", text3)
        r4 = confirm(r3, self.bot, "A")
        self.assertIn("Вы записаны!", reply_text(r4))
        self.assertEqual(len(self.active()), 2)

    def test_contact_phone_from_telegram(self):
        _, r = choose_slot(self.bot, "A", "Математика", "25.12, пт · 16:00 · Анна")
        self.bot.handle_message("A", "Мария Иванова")
        r = self.bot.handle_message("A", "", contact_phone="+79991112233")
        self.assertIn("Проверьте данные записи", reply_text(r))
        self.assertIn("+7 999 111-22-33", reply_text(r))
        r = confirm(r, self.bot, "A")
        self.assertIn("Вы записаны!", reply_text(r))
        self.assertEqual(self.active()[0].phone, "+79991112233")

    def test_busy_at_confirm_exact_phrase_and_alternatives(self):
        # A доходит до подтверждения, но ещё не подтверждает.
        slot_btn, r = choose_slot(self.bot, "A", "Математика", "25.12, пт · 16:00 · Анна")
        r = enter_contact(self.bot, "A", "Иван Иванов", "+7 999 123-45-67")
        confirm_btn = find_button(r, prefix="confirm:")
        self.assertIn("25.12.2026, пт, 16:00–17:00", reply_text(r))
        self.assertEqual(self.active(), [])

        # B успевает записаться на это же время.
        r_b, _ = book_completely(self.bot, "B", "Математика", "25.12, пт · 16:00 · Анна", "Пётр Петров", "+7 999 765-43-21")
        self.assertIn("Вы записаны!", reply_text(r_b))
        self.assertEqual(len(self.active()), 1)

        # A подтверждает — время уже занято.
        r_a = self.bot.handle_callback("A", confirm_btn.data)
        text = reply_text(r_a)
        self.assertTrue(text.startswith(RESERVED_PHRASE), text)
        self.assertIn("Время педагога зарезервировано.", text)
        self.assertEqual(r_a.toast, "Время педагога зарезервировано")
        self.assertIn("Предлагаю другое время по предмету «Математика»", text)
        alts = slot_buttons(r_a)
        self.assertEqual([b.text for b in alts], [
            "25.12, пт · 15:00 · Анна П.",
            "25.12, пт · 17:00 · Анна П.",
            "25.12, пт · 18:00 · Анна П.",
        ])
        self.assertFalse(any("16:00" in b.text for b in alts))
        self.assertFalse(any(b.text == slot_btn.text for b in alts))

        # A всё ещё без записи, B — активен.
        a_active = [b for b in self.active() if b.chat_id == "A"]
        self.assertEqual(a_active, [])
        b_active = [b for b in self.active() if b.chat_id == "B"]
        self.assertEqual(len(b_active), 1)
        self.assertEqual(b_active[0].start, time(16, 0))

        # A выбирает предложенную альтернативу: профиль уже сохранён → подтверждение → успех.
        r_alt = self.bot.handle_callback("A", alts[0].data)
        self.assertIn("Проверьте данные записи", reply_text(r_alt))
        self.assertIn("Ученик: Иван Иванов", reply_text(r_alt))
        self.assertIn("15:00–16:00", reply_text(r_alt))
        self.assertNotIn("Как вас зовут", reply_text(r_alt))
        r_ok = confirm(r_alt, self.bot, "A")
        self.assertIn("Вы записаны!", reply_text(r_ok))

        active = self.active()
        self.assertEqual(len(active), 2)
        a_booking = next(b for b in active if b.chat_id == "A")
        self.assertEqual(a_booking.start, time(15, 0))
        self.assertEqual(a_booking.student_name, "Иван Иванов")
        self.assertEqual(a_booking.teacher, "Анна Петрова")
        self.assertEqual(len(self.events), 2)

    def test_busy_while_entering_phone_rechecks_before_confirmation(self):
        # A выбрал 16:00 и вводит имя; телефон ещё не ввёл.
        slot_btn, r = choose_slot(self.bot, "A", "Математика", "25.12, пт · 16:00 · Анна")
        self.assertIn("Как вас зовут", reply_text(r))
        r = self.bot.handle_message("A", "Иван Иванов")
        self.assertIn("телефон", reply_text(r).lower())

        # B занимает время, пока A печатает телефон.
        r_b, _ = book_completely(self.bot, "B", "Математика", "25.12, пт · 16:00 · Анна")
        self.assertIn("Вы записаны!", reply_text(r_b))

        # A отправляет телефон — бот перепроверяет слот и не показывает подтверждение.
        r_a = self.bot.handle_message("A", "+7 999 123-45-67")
        text = reply_text(r_a)
        self.assertTrue(text.startswith(RESERVED_PHRASE), text)
        self.assertIn("Предлагаю другое время", text)
        self.assertIn("25.12, пт · 17:00 · Анна П.", [b.text for b in slot_buttons(r_a)])
        self.assertFalse(has_button(r_a, prefix="confirm:"))
        self.assertEqual([b for b in self.active() if b.chat_id == "A"], [])
        # Профиль A сохранён: выбор альтернативы сразу даёт подтверждение.
        alt = find_button(r_a, prefix="slot:", text_contains="17:00")
        r_alt = self.bot.handle_callback("A", alt.data)
        self.assertIn("Проверьте данные записи", reply_text(r_alt))
        self.assertIn("Ученик: Иван Иванов", reply_text(r_alt))
        self.assertNotIn("Как вас зовут", reply_text(r_alt))
        _ = slot_btn

    def test_busy_at_selection_from_stale_list(self):
        # A открыл список, но не выбрал время.
        listing = open_subject(self.bot, "A", "Математика")
        slot_btn = pick_slot(listing, "25.12, пт · 16:00 · Анна")

        # B занимает это время.
        r_b, _ = book_completely(self.bot, "B", "Математика", "25.12, пт · 16:00 · Анна")
        self.assertIn("Вы записаны!", reply_text(r_b))

        # A нажимает старую кнопку.
        r_a = self.bot.handle_callback("A", slot_btn.data)
        text = reply_text(r_a)
        self.assertTrue(text.startswith(RESERVED_PHRASE), text)
        self.assertIn("Предлагаю другое время", text)
        self.assertFalse(has_button(r_a, prefix="confirm:"))
        self.assertEqual(len(slot_buttons(r_a)), 3)
        self.assertEqual(len(self.active()), 1)

        # В новом списке занятого времени уже нет.
        fresh = open_subject(self.bot, "A", "Математика")
        labels = [b.text for b in slot_buttons(fresh)]
        self.assertNotIn("25.12, пт · 16:00 · Анна П.", labels)
        self.assertIn("25.12, пт · 15:00 · Анна П.", labels)
        self.assertNotIn("16:00–17:00 — Анна Петрова", reply_text(fresh))

    def test_no_alternatives_message_when_subject_fully_busy(self):
        # Только один слот в расписании: занимаем его и пробуем подтвердить его же из другой вкладки.
        tmp = tempfile.TemporaryDirectory()
        try:
            from tests.helpers import TEST_TEMPLATES

            only_math = [t for t in TEST_TEMPLATES if t.id == "math-elena-sat"]  # Елена, Сб 10:00–12:00 (2 слота)
            # Горизонт 2 дня: только ближайшая суббота 26.12, без следующей недели.
            _cfg, _store, _clock, _events, bot = make_bot(
                tmp.name, templates=only_math, config_overrides={"horizon_days": 2}
            )
            r_b, _ = book_completely(bot, "B", "Математика", "26.12, сб · 10:00 · Елена В.")
            self.assertIn("Вы записаны!", reply_text(r_b))
            # Осталось только 11:00; A выбирает его, а B успевает занять 11:00? B уже занят 10:00,
            # поэтому смоделируем третьего ученика C.
            r_a = open_subject(bot, "A", "Математика")
            slot11 = pick_slot(r_a, "26.12, сб · 11:00 · Елена В.")
            r_c, _ = book_completely(bot, "C", "Математика", "26.12, сб · 11:00 · Елена В.")
            self.assertIn("Вы записаны!", reply_text(r_c))
            r_a = bot.handle_callback("A", slot11.data)
            text = reply_text(r_a)
            self.assertTrue(text.startswith(RESERVED_PHRASE), text)
            self.assertIn("Свободных окон по предмету «Математика»", text)
            self.assertFalse(slot_buttons(r_a))
            self.assertIn("@mayak_admin", text)
        finally:
            tmp.cleanup()

    def test_exception_added_after_confirmation_shown(self):
        _, r = choose_slot(self.bot, "A", "Математика", "25.12, пт · 16:00 · Анна")
        r = enter_contact(self.bot, "A")
        confirm_btn = find_button(r, prefix="confirm:")

        # Администратор внёс исключение в Google Таблицу / локальную таблицу.
        self.store.add_exception(
            ExceptionWindow(date=date(2026, 12, 25), start=time(16, 0), end=time(16, 0),
                            teacher="Анна Петрова", reason="педсовет")
        )
        r = self.bot.handle_callback("A", confirm_btn.data)
        text = reply_text(r)
        self.assertTrue(text.startswith(RESERVED_PHRASE), text)
        self.assertIn("Предлагаю другое время", text)
        self.assertEqual(self.active(), [])

        # В свежем списке слота 16:00 уже нет.
        fresh = open_subject(self.bot, "A", "Математика")
        self.assertNotIn("25.12, пт · 16:00 · Анна П.", [b.text for b in slot_buttons(fresh)])

    def test_student_cannot_book_two_lessons_same_time(self):
        r, slot_btn = book_completely(self.bot, "A", "Математика", "25.12, пт · 16:00 · Анна")
        self.assertIn("Вы записаны!", reply_text(r))

        # Тот же ученик пытается записаться к другому педагогу на то же время.
        r2 = choose_slot(self.bot, "A", "Физика", "25.12, пт · 16:00 · Игорь С.")
        self.assertIsInstance(r2, tuple)
        assert isinstance(r2, tuple)
        _, reply2 = r2
        text2 = reply_text(reply2)
        self.assertIn("У вас уже есть запись на это время", text2)
        self.assertIn("Математика", text2)
        self.assertNotIn("зарезервировано", text2.lower())
        self.assertEqual(len(self.active()), 1)

        # Повторное нажатие на свой же слот (старая кнопка) → «Вы уже записаны».
        r3 = self.bot.handle_callback("A", slot_btn.data)
        self.assertIn("Вы уже записаны на это время", reply_text(r3))
        self.assertEqual(len(self.active()), 1)

    def test_no_templates_for_subject_token(self):
        listing = open_subject(self.bot, "A", "Математика")
        btn = pick_slot(listing, "25.12, пт · 15:00 · Анна")
        self.store.replace_templates([])
        r = self.bot.handle_callback("A", btn.data)
        self.assertIn("Это время уже недоступно", reply_text(r))
        self.assertIn("нет доступных занятий", reply_text(r))


class MyBookingsTests(BotTestCase):
    def test_my_bookings_cancel_and_ownership(self):
        r, _ = book_completely(self.bot, "A", "Математика", "25.12, пт · 15:00 · Анна")
        self.assertIn("Вы записаны!", reply_text(r))
        booking = self.active()[0]

        r_my = self.bot.handle_message("A", "/my")
        text = reply_text(r_my)
        self.assertIn(f"Запись №{booking.id}", text)
        self.assertIn("Перенести", [b.text for b in all_buttons(r_my)])
        self.assertIn("Отменить", [b.text for b in all_buttons(r_my)])

        r_other = self.bot.handle_message("B", "/my")
        self.assertIn("нет активных записей", reply_text(r_other))

        # Чужой ученик не может отменить запись A.
        r_foreign = self.bot.handle_callback("B", f"cancelyes:{booking.id}")
        self.assertIn("Запись не найдена", reply_text(r_foreign))
        self.assertTrue(self.store.get_booking(booking.id).is_active)

        # A отменяет в два шага.
        r_ask = self.bot.handle_callback("A", f"cancel:{booking.id}")
        self.assertIn("Отменить это занятие?", reply_text(r_ask))
        self.assertTrue(has_button(r_ask, prefix=f"cancelyes:{booking.id}"))
        r_cancel = self.bot.handle_callback("A", f"cancelyes:{booking.id}")
        self.assertIn("Запись отменена. Время снова свободно.", reply_text(r_cancel))
        saved = self.store.get_booking(booking.id)
        self.assertEqual(saved.status, "отменена")
        self.assertIn("Отменена учеником", saved.comment)
        self.assertIn("Отмена записи", self.events[-1])

        # Повторная отмена
        r_again = self.bot.handle_callback("A", f"cancelyes:{booking.id}")
        self.assertIn("уже отменена или перенесена", reply_text(r_again))

        # У A нет активных записей, а время снова доступно для B.
        r_my2 = self.bot.handle_callback("A", "m:my")
        self.assertIn("нет активных записей", reply_text(r_my2))
        r_b, _ = book_completely(self.bot, "B", "Математика", "25.12, пт · 15:00 · Анна", "Пётр Петров", "+7 999 000-00-02")
        self.assertIn("Вы записаны!", reply_text(r_b))
        self.assertEqual([b.chat_id for b in self.active()], ["B"])

    def test_reschedule_success(self):
        r, _ = book_completely(self.bot, "A", "Математика", "25.12, пт · 15:00 · Анна")
        old = self.active()[0]

        r_move = self.bot.handle_callback("A", f"move:{old.id}")
        text = reply_text(r_move)
        self.assertIn(f"Перенос записи №{old.id}", text)
        self.assertIn("Сейчас: 25.12.2026, пт, 15:00–16:00 · Математика · Анна Петрова", text)
        labels = [b.text for b in slot_buttons(r_move)]
        self.assertNotIn("25.12, пт · 15:00 · Анна П.", labels)  # своё же время не предлагаем
        self.assertIn("25.12, пт · 16:00 · Анна П.", labels)

        # Выбираем 25.12 17:00 у Анны.
        target = pick_slot(r_move, "25.12, пт · 17:00 · Анна")
        r_confirm = self.bot.handle_callback("A", target.data)
        text_c = reply_text(r_confirm)
        self.assertIn("Подтвердите перенос записи", text_c)
        self.assertIn("Было: 25.12.2026, пт, 15:00–16:00", text_c)
        self.assertIn("25.12.2026, пт, 17:00–18:00", text_c)
        self.assertIn("Ученик: Иван Иванов", text_c)
        confirm_btn = find_button(r_confirm, prefix="confirm:")
        # до подтверждения старая запись ещё активна, новая не создана
        self.assertEqual(len(self.store.list_bookings()), 1)
        self.assertTrue(self.store.get_booking(old.id).is_active)

        r_done = self.bot.handle_callback("A", confirm_btn.data)
        text_d = reply_text(r_done)
        self.assertTrue(text_d.startswith("Занятие перенесено."), text_d)
        self.assertIn("Было: 25.12.2026, пт, 15:00–16:00", text_d)
        self.assertIn("25.12.2026, пт, 17:00–18:00", text_d)
        self.assertEqual(r_done.toast, "Занятие перенесено")

        prev = self.store.get_booking(old.id)
        active = self.active()
        self.assertEqual(len(active), 1)
        new = active[0]
        self.assertNotEqual(new.id, old.id)
        self.assertEqual((new.date, new.start, new.duration_min), (date(2026, 12, 25), time(17, 0), 60))
        self.assertEqual(new.student_name, "Иван Иванов")
        self.assertEqual(new.phone, "+79991234567")
        self.assertIn(old.id, new.comment)
        self.assertEqual(prev.status, "перенесена")
        self.assertIn(new.id, prev.comment)
        self.assertIn("Перенос записи", self.events[-1])
        self.assertIn(f"№{old.id} → №{new.id}", self.events[-1])

        # «Мои записи» показывает только новую запись.
        r_my = self.bot.handle_callback("A", "m:my")
        self.assertIn(new.id, reply_text(r_my))
        self.assertNotIn(old.id, reply_text(r_my))

        # Освободившееся 25.12 15:00 снова доступно другому ученику.
        listing = open_subject(self.bot, "C", "Математика")
        self.assertIn("25.12, пт · 15:00 · Анна П.", [b.text for b in slot_buttons(listing)])
        r_c, _ = book_completely(self.bot, "C", "Математика", "25.12, пт · 15:00 · Анна", "Мария", "+7 999 000-00-03")
        self.assertIn("Вы записаны!", reply_text(r_c))
        self.assertEqual(len(self.active()), 2)

        # Повторное нажатие старой кнопки подтверждения переноса не создаёт дублей.
        r_again = self.bot.handle_callback("A", confirm_btn.data)
        self.assertIn("Вы уже записаны", reply_text(r_again))
        self.assertEqual(len(self.active()), 2)

    def test_reschedule_conflict_preserves_old_booking_and_then_succeeds(self):
        r, _ = book_completely(self.bot, "A", "Математика", "25.12, пт · 15:00 · Анна")
        old = self.active()[0]

        r_move = self.bot.handle_callback("A", f"move:{old.id}")
        target = pick_slot(r_move, "25.12, пт · 17:00 · Анна")
        r_confirm = self.bot.handle_callback("A", target.data)
        self.assertIn("Подтвердите перенос", reply_text(r_confirm))
        confirm_btn = find_button(r_confirm, prefix="confirm:")

        # B занимает 17:00, пока A не подтвердил перенос.
        r_b, _ = book_completely(self.bot, "B", "Математика", "25.12, пт · 17:00 · Анна", "Пётр Петров", "+7 999 000-00-02")
        self.assertIn("Вы записаны!", reply_text(r_b))
        b_booking = next(b for b in self.active() if b.chat_id == "B")
        events_before = len(self.events)

        r_fail = self.bot.handle_callback("A", confirm_btn.data)
        text_fail = reply_text(r_fail)
        self.assertTrue(text_fail.startswith(RESERVED_PHRASE), text_fail)
        self.assertIn(f"Текущая запись №{old.id} сохранена", text_fail)
        self.assertIn("Предлагаю другое время по предмету «Математика»", text_fail)
        self.assertEqual(r_fail.toast, "Время педагога зарезервировано")
        alts = slot_buttons(r_fail)
        self.assertEqual([b.text for b in alts], [
            "25.12, пт · 16:00 · Анна П.",
            "25.12, пт · 18:00 · Анна П.",
            "26.12, сб · 10:00 · Анна П.",
        ])
        # Старая запись на месте, B активен, событий о переносе нет.
        old_after_fail = self.store.get_booking(old.id)
        self.assertTrue(old_after_fail.is_active)
        self.assertNotIn("Перенесена", old_after_fail.comment)
        self.assertTrue(self.store.get_booking(b_booking.id).is_active)
        self.assertEqual(len(self.active()), 2)
        self.assertEqual(len(self.events), events_before)

        # A выбирает предложенную альтернативу 16:00 и успешно переносится.
        r_alt = self.bot.handle_callback("A", alts[0].data)
        self.assertIn("Подтвердите перенос записи", reply_text(r_alt))
        self.assertIn("16:00–17:00", reply_text(r_alt))
        r_ok = confirm(r_alt, self.bot, "A")
        self.assertIn("Занятие перенесено.", reply_text(r_ok))
        prev = self.store.get_booking(old.id)
        self.assertEqual(prev.status, "перенесена")
        active = self.active()
        self.assertEqual(len(active), 2)
        a_new = next(b for b in active if b.chat_id == "A")
        self.assertEqual(a_new.start, time(16, 0))
        self.assertIn(old.id, a_new.comment)
        self.assertEqual(self.store.get_booking(b_booking.id).status, "подтверждена")
        self.assertEqual(self.store.get_booking(b_booking.id).start, time(17, 0))

    def test_reschedule_student_overlap_and_wrong_chat(self):
        # Отдельный бот с длинной страницей, чтобы нужные слоты были на первом экране.
        tmp = tempfile.TemporaryDirectory()
        try:
            cfg, store, clock, events, bot = make_bot(
                tmp.name, config_overrides={"slot_page_size": 12}
            )
            # A: Математика 26.12 11:00 (Анна) и Английский 26.12 12:00 (Мария).
            r1, _ = book_completely(bot, "A", "Математика", "26.12, сб · 11:00 · Анна")
            self.assertIn("Вы записаны!", reply_text(r1))
            r2, _ = book_completely(bot, "A", "Английский язык", "26.12, сб · 12:00 · Мария Л.")
            self.assertIn("Вы записаны!", reply_text(r2))
            active_a = sorted([b for b in store.list_bookings() if b.is_active], key=lambda b: b.start)
            math_b, eng_b = active_a
            self.assertEqual((math_b.start, eng_b.start), (time(11, 0), time(12, 0)))

            # A хочет перенести Математику на 26.12 12:00 к Анне: у Анны 12:00 свободно,
            # но у A уже есть Английский в 12:00 → student_busy, старая запись сохраняется.
            r_move = bot.handle_callback("A", f"move:{math_b.id}")
            target = pick_slot(r_move, "26.12, сб · 12:00 · Анна")
            r_busy = bot.handle_callback("A", target.data)
            text = reply_text(r_busy)
            self.assertIn("У вас уже есть другая запись на это время", text)
            self.assertIn(eng_b.id, text)
            self.assertIn(f"Текущая запись №{math_b.id} сохранена", text)
            self.assertEqual(len([b for b in store.list_bookings() if b.is_active]), 2)

            # Чужой не может инициировать перенос.
            r_foreign = bot.handle_callback("B", f"move:{math_b.id}")
            self.assertIn("Запись не найдена или уже неактивна", reply_text(r_foreign))
        finally:
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
