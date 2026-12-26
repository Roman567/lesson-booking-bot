from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime, time, timedelta
from pathlib import Path

from tests.helpers import FIXED_NOW, MSK, TEST_TEMPLATES, make_config
from bot_zapisi.demo_data import DEMO_TEMPLATES
from bot_zapisi.models import (
    ACTIVE_STATUS,
    CANCELLED_STATUS,
    RESCHEDULED_STATUS,
    Booking,
    ExceptionWindow,
    Template,
)
from bot_zapisi.schedule import (
    alternatives_for,
    find_student_conflict,
    free_slots,
    free_slots_for_subject,
    generate_candidates,
    is_slot_free,
    slot_by_token,
    teacher_conflict,
)
from bot_zapisi.sqlite_store import SQLiteStore
from bot_zapisi.timeutil import (
    format_date_long,
    format_date_short,
    format_phone,
    normalize_name,
    normalize_phone,
    parse_date,
    parse_time,
    parse_weekday,
)


def booking(teacher="Анна Петрова", subject="Математика", day=date(2026, 12, 25), start=time(16, 0), status=ACTIVE_STATUS, chat="1", duration=60, id_="B1"):
    return Booking(
        id=id_, created_at="2026-12-24 12:00:00", date=day, start=start,
        duration_min=duration, teacher=teacher, subject=subject, format="офлайн",
        student_name="Иван", phone="+79991234567", chat_id=chat, status=status,
    )


class TimeParsingTests(unittest.TestCase):
    def test_parse_date(self):
        self.assertEqual(parse_date("25.12.2026"), date(2026, 12, 25))
        self.assertEqual(parse_date("2026-12-25"), date(2026, 12, 25))
        self.assertEqual(parse_date("25/12/2026"), date(2026, 12, 25))
        self.assertEqual(parse_date("2026-12-25 00:00:00"), date(2026, 12, 25))
        serial = (date(2026, 12, 25) - date(1899, 12, 30)).days
        self.assertEqual(parse_date(serial), date(2026, 12, 25))
        self.assertIsNone(parse_date(""))
        self.assertIsNone(parse_date("не дата"))

    def test_parse_time(self):
        self.assertEqual(parse_time("15:00"), time(15, 0))
        self.assertEqual(parse_time("9:30"), time(9, 30))
        self.assertEqual(parse_time("15:00:00"), time(15, 0))
        self.assertEqual(parse_time("15.00"), time(15, 0))
        self.assertEqual(parse_time(0.625), time(15, 0))
        self.assertIsNone(parse_time("25:00"))
        self.assertIsNone(parse_time(""))

    def test_weekdays(self):
        self.assertEqual(parse_weekday("Пн"), 0)
        self.assertEqual(parse_weekday("понедельник"), 0)
        self.assertEqual(parse_weekday("Вс"), 6)
        self.assertEqual(parse_weekday("Sat"), 5)
        self.assertEqual(parse_weekday("5"), 4)  # 5 = пятница
        self.assertIsNone(parse_weekday("праздник"))

    def test_phone_and_name(self):
        self.assertEqual(normalize_phone("8 (999) 123-45-67"), "+79991234567")
        self.assertEqual(normalize_phone("999 123 45 67"), "+79991234567")
        self.assertEqual(normalize_phone("+7 999 123 45 67"), "+79991234567")
        self.assertEqual(normalize_phone("+1 202 555 0123"), "+12025550123")
        self.assertIsNone(normalize_phone("12345"))
        self.assertIsNone(normalize_phone(""))
        self.assertEqual(format_phone("+79991234567"), "+7 999 123-45-67")
        self.assertIsNone(normalize_name("12345"))
        self.assertIsNone(normalize_name(""))
        self.assertEqual(normalize_name("  Иван   Иванов  "), "Иван Иванов")

    def test_human_dates(self):
        self.assertEqual(format_date_short(date(2026, 12, 25)), "25.12, пт")
        self.assertEqual(format_date_long(date(2026, 12, 25)), "25 декабря, пт")


class SlotGenerationTests(unittest.TestCase):
    def test_generate_candidates_duration_and_lead(self):
        templates = [
            Template("m1", "Анна", "Математика", 0, time(15, 0), time(19, 0), 90),  # Пн
            Template("m2", "Иван", "Физика", 0, time(15, 0), time(19, 0), 60, status="выходной"),
        ]
        # Понедельник 2026-12-28, 12:00 — горизонт 0 дней, лид 60 минут.
        now = datetime(2026, 12, 28, 12, 0, tzinfo=MSK)
        slots = generate_candidates(templates, now, horizon_days=0, min_lead_minutes=60)
        # 15:00–16:30, 16:30–18:00; 18:00–19:30 не влезает; выходной шаблон пропущен.
        self.assertEqual([(s.start, s.end) for s in slots], [(time(15, 0), time(16, 30)), (time(16, 30), time(18, 0))])
        self.assertTrue(all(s.subject == "Математика" for s in slots))

        # Лид 60 минут: в 14:30 слот 15:00 уже нельзя (ровно 30 минут), в 14:00 — можно.
        now2 = datetime(2026, 12, 28, 14, 0, tzinfo=MSK)
        starts = [s.start for s in generate_candidates(templates, now2, 0, 60)]
        self.assertEqual(starts, [time(15, 0), time(16, 30)])
        now3 = datetime(2026, 12, 28, 14, 1, tzinfo=MSK)
        starts3 = [s.start for s in generate_candidates(templates, now3, 0, 60)]
        self.assertEqual(starts3, [time(16, 30)])

    def test_generate_candidates_horizon(self):
        templates = [Template("e", "Мария", "Английский язык", 5, time(10, 0), time(12, 0), 60)]
        # Четверг 24.12, горизонт 2 дня → пятница 25 и суббота 26.
        slots = generate_candidates(templates, FIXED_NOW, horizon_days=2, min_lead_minutes=60)
        self.assertEqual([s.date for s in slots], [date(2026, 12, 26), date(2026, 12, 26)])
        slots1 = generate_candidates(templates, FIXED_NOW, horizon_days=1, min_lead_minutes=60)
        self.assertEqual(slots1, [])

    def test_invalid_template_skipped(self):
        templates = [Template("bad", "Х", "Предмет", 4, time(18, 0), time(15, 0), 60)]
        self.assertEqual(generate_candidates(templates, FIXED_NOW, 14, 60), [])

    def test_demo_templates_have_slots(self):
        slots = generate_candidates(DEMO_TEMPLATES, FIXED_NOW, 14, 60)
        self.assertGreater(len(slots), 30)
        self.assertTrue(all(s.date >= FIXED_NOW.date() for s in slots))


class ConflictTests(unittest.TestCase):
    def setUp(self):
        self.templates = TEST_TEMPLATES
        self.candidates = generate_candidates(self.templates, FIXED_NOW, 14, 60)
        self.anna_fri_16 = next(
            s for s in self.candidates
            if s.teacher == "Анна Петрова" and s.date == date(2026, 12, 25) and s.start == time(16, 0)
        )

    def test_booking_blocks_same_teacher_and_time(self):
        b = booking(start=time(16, 0))
        self.assertFalse(is_slot_free(self.anna_fri_16, [b], []))
        self.assertIsInstance(teacher_conflict(self.anna_fri_16, [b], []), Booking)
        # отменённая запись не блокирует
        self.assertTrue(is_slot_free(self.anna_fri_16, [booking(status=CANCELLED_STATUS)], []))
        self.assertTrue(is_slot_free(self.anna_fri_16, [booking(status=RESCHEDULED_STATUS)], []))
        # другой педагог и другое время свободны
        self.assertTrue(is_slot_free(self.anna_fri_16, [booking(teacher="Игорь Соколов")], []))
        self.assertTrue(is_slot_free(self.anna_fri_16, [booking(start=time(15, 0))], []))
        # пересечение по времени (45 минут)
        self.assertFalse(is_slot_free(self.anna_fri_16, [booking(start=time(15, 30), duration=45)], []))
        self.assertTrue(is_slot_free(self.anna_fri_16, [booking(start=time(15, 0), duration=60)], []))

    def test_exceptions(self):
        whole_day = ExceptionWindow(date=date(2026, 12, 25), teacher="Анна Петрова", reason="отпуск")
        self.assertFalse(is_slot_free(self.anna_fri_16, [], [whole_day]))
        other_teacher = ExceptionWindow(date=date(2026, 12, 25), teacher="Игорь Соколов")
        self.assertTrue(is_slot_free(self.anna_fri_16, [], [other_teacher]))
        all_teachers = ExceptionWindow(date=date(2026, 12, 25), teacher="")
        self.assertFalse(is_slot_free(self.anna_fri_16, [], [all_teachers]))
        other_day = ExceptionWindow(date=date(2026, 12, 26))
        self.assertTrue(is_slot_free(self.anna_fri_16, [], [other_day]))
        # точка 16:00 блокирует слот 16:00–17:00, но не 15:00–16:00
        point = ExceptionWindow(date=date(2026, 12, 25), start=time(16, 0), end=time(16, 0), teacher="Анна Петрова")
        self.assertFalse(is_slot_free(self.anna_fri_16, [], [point]))
        slot_15 = next(s for s in self.candidates if s.teacher == "Анна Петрова" and s.date == date(2026, 12, 25) and s.start == time(15, 0))
        self.assertTrue(is_slot_free(slot_15, [], [point]))
        # интервал 15:30–16:30 блокирует слот 16:00, но не 17:00
        interval = ExceptionWindow(date=date(2026, 12, 25), start=time(15, 30), end=time(16, 30), teacher="Анна Петрова")
        self.assertFalse(is_slot_free(self.anna_fri_16, [], [interval]))
        slot_17 = next(s for s in self.candidates if s.teacher == "Анна Петрова" and s.date == date(2026, 12, 25) and s.start == time(17, 0))
        self.assertTrue(is_slot_free(slot_17, [], [interval]))

    def test_student_conflict(self):
        b = booking(teacher="Анна Петрова", start=time(16, 0), chat="A")
        self.assertIsNotNone(find_student_conflict(self.anna_fri_16, "A", [b]))
        self.assertIsNone(find_student_conflict(self.anna_fri_16, "B", [b]))

    def test_free_slots_for_subject_and_alternatives(self):
        b = booking(start=time(16, 0), chat="B", id_="B1")
        available = free_slots(self.candidates, [b], [])
        self.assertNotIn(self.anna_fri_16.token, [s.token for s in available])
        math = free_slots_for_subject(self.candidates, [b], [], "Математика")
        self.assertTrue(all(s.subject == "Математика" for s in math))
        self.assertNotIn(self.anna_fri_16.token, [s.token for s in math])
        # За первые два дня: 25.12 — 15:00, 17:00, 18:00 у Анны; 26.12 — 10:00, 11:00, 12:00, 13:00
        # у Анны и 10:00, 11:00 у Елены. Всего 9; за 14 дней — 19 (две учебные недели без одного занятого слота).
        first_week = [s for s in math if s.date <= date(2026, 12, 26)]
        self.assertEqual(len(first_week), 9)
        self.assertEqual(len(math), 19)

        alts = alternatives_for(self.anna_fri_16, available, limit=3)
        self.assertEqual(len(alts), 3)
        # Сначала тот же педагог: 15:00 и 17:00 равноудалены (раньше по времени — 15:00), затем 18:00.
        self.assertEqual([(s.date, s.start, s.teacher) for s in alts], [
            (date(2026, 12, 25), time(15, 0), "Анна Петрова"),
            (date(2026, 12, 25), time(17, 0), "Анна Петрова"),
            (date(2026, 12, 25), time(18, 0), "Анна Петрова"),
        ])
        # Все оставшиеся окна Анны (15) идут раньше окон другого педагога по тому же предмету (4).
        alts_all = alternatives_for(self.anna_fri_16, available, limit=30)
        self.assertEqual(len(alts_all), 19)
        self.assertEqual([s.teacher for s in alts_all[:15]], ["Анна Петрова"] * 15)
        self.assertEqual({s.teacher for s in alts_all[15:]}, {"Елена Волкова"})
        self.assertTrue(all(s.subject == "Математика" for s in alts))
        # Занятый слот не предлагается, даже если он остался в списке available.
        alts_with_busy = alternatives_for(self.anna_fri_16, available + [self.anna_fri_16], limit=6)
        self.assertNotIn(self.anna_fri_16.token, [s.token for s in alts_with_busy])

    def test_alternatives_empty_when_no_same_subject(self):
        only_slot = [self.anna_fri_16]
        b = booking(start=time(16, 0), chat="B")
        # свободных других слотов по предмету нет
        self.assertEqual(alternatives_for(self.anna_fri_16, [], 3), [])
        # другой предмет не предлагаем
        other = [s for s in self.candidates if s.subject == "Физика"]
        self.assertEqual(alternatives_for(self.anna_fri_16, other, 3), [])
        _ = (only_slot, b)

    def test_slot_by_token(self):
        self.assertEqual(slot_by_token(self.candidates, self.anna_fri_16.token), self.anna_fri_16)
        self.assertIsNone(slot_by_token(self.candidates, "nope"))


class SQLiteAtomicTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = make_config(self.tmp.name)
        self.store = SQLiteStore(self.cfg.db_path, self.cfg.timezone)
        self.store.replace_templates(TEST_TEMPLATES)
        self.candidates = generate_candidates(TEST_TEMPLATES, FIXED_NOW, 14, 60)
        self.now = FIXED_NOW

    def tearDown(self):
        self.tmp.cleanup()

    def slot(self, teacher, start, day=date(2026, 12, 25)):
        return next(
            s for s in self.candidates
            if s.teacher == teacher and s.date == day and s.start == start
        )

    def test_atomic_book_and_conflicts(self):
        anna16 = self.slot("Анна Петрова", time(16, 0))
        igor16 = self.slot("Игорь Соколов", time(16, 0))
        anna17 = self.slot("Анна Петрова", time(17, 0))

        r1 = self.store.atomic_book(anna16, "Иван", "+79990000001", "A", self.now)
        self.assertEqual(r1.status, "booked")
        self.assertEqual(r1.booking.status, "подтверждена")
        self.assertRegex(r1.booking.id, r"^[A-Z2-9]{6}$")

        # другой ученик на то же время к тому же педагогу
        r2 = self.store.atomic_book(anna16, "Пётр", "+79990000002", "B", self.now)
        self.assertEqual(r2.status, "teacher_busy")
        self.assertEqual(r2.existing.id, r1.booking.id)

        # тот же ученик повторно на то же время — идемпотентность
        r3 = self.store.atomic_book(anna16, "Иван", "+79990000001", "A", self.now)
        self.assertEqual(r3.status, "already_booked")
        self.assertEqual(r3.booking.id, r1.booking.id)

        # тот же ученик на другое занятие в то же время — student_busy
        r4 = self.store.atomic_book(igor16, "Иван", "+79990000001", "A", self.now)
        self.assertEqual(r4.status, "student_busy")
        self.assertEqual(r4.existing.id, r1.booking.id)

        # другой ученик к другому педагогу в то же время — можно
        r5 = self.store.atomic_book(igor16, "Пётр", "+79990000002", "B", self.now)
        self.assertEqual(r5.status, "booked")

        # после отмены время снова свободно
        c = self.store.cancel_booking(r1.booking.id, "A", self.now)
        self.assertEqual(c.status, "cancelled")
        self.assertEqual(c.booking.status, "отменена")
        self.assertIsNone(c.booking.row)
        # чужую запись отменить нельзя (не раскрываем даже её существование)
        c_foreign = self.store.cancel_booking(r1.booking.id, "B", self.now)
        self.assertEqual(c_foreign.status, "not_found")
        r6 = self.store.atomic_book(anna16, "Мария", "+79990000003", "C", self.now)
        self.assertEqual(r6.status, "booked")
        _ = anna17

    def test_atomic_reschedule(self):
        anna16 = self.slot("Анна Петрова", time(16, 0))
        anna17 = self.slot("Анна Петрова", time(17, 0))
        anna18 = self.slot("Анна Петрова", time(18, 0))
        first = self.store.atomic_book(anna16, "Иван", "+79990000001", "A", self.now).booking
        by_b = self.store.atomic_book(anna17, "Пётр", "+79990000002", "B", self.now).booking

        # перенос на занятое время не проходит, старая запись остаётся активной
        rr = self.store.atomic_reschedule(first.id, "A", anna17, self.now)
        self.assertEqual(rr.status, "teacher_busy")
        old = self.store.get_booking(first.id)
        self.assertTrue(old.is_active)

        # чужой ученик не может перенести запись
        foreign = self.store.atomic_reschedule(first.id, "B", anna18, self.now)
        self.assertEqual(foreign.status, "not_found")

        # успешный перенос
        changed_at = self.now + timedelta(minutes=5)
        ok = self.store.atomic_reschedule(first.id, "A", anna18, changed_at)
        self.assertEqual(ok.status, "booked")
        self.assertEqual(ok.booking.date, date(2026, 12, 25))
        self.assertEqual(ok.booking.start, time(18, 0))
        self.assertIn(first.id, ok.booking.comment)
        self.assertNotEqual(ok.booking.id, first.id)
        prev = self.store.get_booking(first.id)
        self.assertEqual(prev.status, "перенесена")
        self.assertIn(ok.booking.id, prev.comment)
        self.assertEqual(self.store.get_booking(by_b.id).status, "подтверждена")

        # освободившееся время 16:00 снова можно занять
        fresh = self.store.atomic_book(anna16, "Мария", "+79990000003", "C", self.now)
        self.assertEqual(fresh.status, "booked")
        # повторный перенос уже перенесённой записи невозможен
        again = self.store.atomic_reschedule(first.id, "A", anna16, self.now)
        self.assertEqual(again.status, "inactive")

    def test_atomic_book_respects_exception(self):
        anna16 = self.slot("Анна Петрова", time(16, 0))
        self.store.add_exception(
            ExceptionWindow(date=date(2026, 12, 25), start=time(16, 0), end=time(16, 0), teacher="Анна Петрова")
        )
        r = self.store.atomic_book(anna16, "Иван", "+79990000001", "A", self.now)
        self.assertEqual(r.status, "teacher_busy")
        self.assertEqual(self.store.list_bookings(), [])

    def test_double_book_with_two_teachers_same_student(self):
        # Ученик не может записаться к двум педагогам на одно время через разные вызовы.
        anna16 = self.slot("Анна Петрова", time(16, 0))
        igor16 = self.slot("Игорь Соколов", time(16, 0))
        self.assertEqual(self.store.atomic_book(anna16, "Иван", "+79990000001", "A", self.now).status, "booked")
        self.assertEqual(self.store.atomic_book(igor16, "Иван", "+79990000001", "A", self.now).status, "student_busy")
        self.assertEqual(len(self.store.list_bookings(active_only=True)), 1)


if __name__ == "__main__":
    unittest.main()
