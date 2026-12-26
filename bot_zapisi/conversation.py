"""Сценарий диалога бота записи.

Вся логика не зависит от Telegram/веба: на входе chat_id, текст или callback_data,
на выходе — список сообщений с inline-кнопками. Это позволяет тестировать
сценарий напрямую и использовать его и в Telegram, и в веб-демо.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Callable

from .config import Config
from .formatting import (
    format_booking_brief,
    format_booking_card,
    format_slot_button,
    format_slot_card,
    format_slot_line,
)
from .models import (
    Booking,
    Button,
    ExceptionWindow,
    Outgoing,
    Reply,
    Slot,
    Template,
    make_subject_token,
)
from .schedule import (
    alternatives_for,
    find_student_conflict,
    free_slots,
    free_slots_for_subject,
    generate_candidates,
    same_booking_conflict,
    slot_by_token,
    teacher_conflict,
)
from .timeutil import (
    format_phone,
    normalize_key,
    normalize_name,
    normalize_phone,
    parse_int,
)

log = logging.getLogger(__name__)

RESERVED_PHRASE = "Время педагога зарезервировано."


class BookingBot:
    def __init__(
        self,
        config: Config,
        store,
        now_fn: Callable[[], datetime] | None = None,
        notify_admin: Callable[[str], None] | None = None,
    ):
        self.config = config
        self.store = store
        self._now_fn = now_fn
        self._notify_admin = notify_admin

    # ------------------------------------------------------------------ утилиты

    def now(self) -> datetime:
        tz = self.config.tzinfo
        if self._now_fn is None:
            return datetime.now(tz)
        value = self._now_fn()
        if value.tzinfo is None:
            value = value.replace(tzinfo=tz)
        return value.astimezone(tz)

    @staticmethod
    def _new_session(flow: str = "", booking_id: str = "") -> dict:
        data: dict = {}
        if flow:
            data["flow"] = flow
        if booking_id:
            data["booking_id"] = booking_id
        return {"state": "idle", "data": data}

    def _get(self, chat_id: str) -> dict:
        sess = self.store.get_session(chat_id)
        if not isinstance(sess, dict):
            return self._new_session()
        sess.setdefault("state", "idle")
        data = sess.get("data")
        if not isinstance(data, dict):
            data = {}
        sess["data"] = data
        return sess

    def _save(self, chat_id: str, sess: dict) -> None:
        self.store.save_session(chat_id, sess)

    def _notify(self, text: str) -> None:
        if not self._notify_admin:
            return
        try:
            self._notify_admin(text)
        except Exception:  # уведомление администратору не должно ломать запись
            log.exception("Не удалось отправить уведомление администратору")

    @staticmethod
    def _find_owned_active(bookings: list[Booking], booking_id: str, chat: str) -> Booking | None:
        for booking in bookings:
            if booking.id == booking_id and str(booking.chat_id) == chat and booking.is_active:
                return booking
        return None

    @staticmethod
    def _is_cancel_text(text: str) -> bool:
        return normalize_key(text) in {"отмена", "отменить", "назад", "стоп", "cancel", "нет"}

    @staticmethod
    def _subject_map(templates: list[Template]) -> dict[str, str]:
        mapping: dict[str, str] = {}
        for tpl in templates:
            if not tpl.is_active:
                continue
            token = make_subject_token(tpl.subject)
            mapping.setdefault(token, tpl.subject)
        return mapping

    # ------------------------------------------------------------------ тексты и меню

    def _contact_button(self) -> Button | None:
        contact = (self.config.center_contact or "").strip()
        if not contact:
            return None
        if re.fullmatch(r"@[A-Za-z0-9_]{4,32}", contact):
            return Button("Написать администратору", url=f"https://t.me/{contact.lstrip('@')}")
        digits = re.sub(r"\D", "", contact)
        if contact.startswith("+") and 10 <= len(digits) <= 15:
            return Button("Позвонить администратору", url="tel:+" + digits)
        return None

    def _main_out(self, text: str | None = None) -> Outgoing:
        text = text or "Выберите действие:"
        return Outgoing(
            text,
            [
                [Button("Записаться на занятие", "m:book")],
                [Button("Свободное время", "m:free")],
                [Button("Мои записи", "m:my")],
                [Button("Вопросы и контакты", "m:help")],
            ],
        )

    def _help_out(self, low: str = "") -> Outgoing:
        cfg = self.config
        contact_btn = self._contact_button()
        if any(k in low for k in ("адрес", "где ", "где находитесь", "как добраться", "метро", "далеко")):
            text = (
                f"Адрес: {cfg.center_address}\n"
                f"Связь с администратором: {cfg.center_contact}\n\n"
                "Чтобы записаться, нажмите «Записаться на занятие» — покажу свободное время."
            )
            rows = [[Button("Записаться на занятие", "m:book")]]
            if contact_btn:
                rows.append([contact_btn])
            rows.append([Button("В меню", "m:menu")])
            return Outgoing(text, rows)

        if any(k in low for k in ("цен", "стоимост", "сколько стоит", "оплат", "прайс")):
            text = (
                "Стоимость занятия указана в карточке при выборе времени.\n"
                f"Если стоимости нет в расписании — уточните у администратора: {cfg.center_contact}."
            )
            rows = [[Button("Записаться на занятие", "m:book")]]
            if contact_btn:
                rows.append([contact_btn])
            rows.append([Button("В меню", "m:menu")])
            return Outgoing(text, rows)

        text = (
            f"{cfg.center_name} — бот записи на занятия.\n\n"
            "Как записаться:\n"
            "1. Нажмите «Записаться на занятие».\n"
            "2. Выберите предмет и свободное время.\n"
            "3. Укажите имя и телефон и подтвердите запись.\n\n"
            "Если время уже занято, бот предложит другое свободное окно.\n"
            "Перенести или отменить занятие можно в разделе «Мои записи».\n\n"
            f"Адрес: {cfg.center_address}\n"
            f"Связь с администратором: {cfg.center_contact}"
        )
        rows = [[Button("Записаться на занятие", "m:book")], [Button("Мои записи", "m:my")]]
        if contact_btn:
            rows.append([contact_btn])
        rows.append([Button("В меню", "m:menu")])
        return Outgoing(text, rows)

    def _begin_book_out(self, chat: str, free_mode: bool = False) -> Outgoing:
        self._save(chat, self._new_session(flow="book"))
        templates, _exceptions, _bookings = self.store.snapshot()
        map_ = self._subject_map(templates)
        subjects = sorted(map_.items(), key=lambda item: normalize_key(item[1]))
        if not subjects:
            return Outgoing(
                "Сейчас в расписании нет доступных занятий.\n"
                f"Напишите администратору: {self.config.center_contact}.",
                [[Button("В меню", "m:menu")]],
            )
        if free_mode:
            heading = (
                "Свободное время\n"
                "Выберите предмет — покажу ближайшие свободные окна:"
            )
        else:
            heading = "Запись на занятие\nШаг 1 из 3. Выберите предмет:"
        rows = [[Button(subject, f"subj:{token}:0")] for token, subject in subjects]
        rows.append([Button("В меню", "m:menu")])
        return Outgoing(heading, rows)

    # ------------------------------------------------------------------ список окон

    def _slots_messages(self, chat: str, subject_token: str, page: int) -> list[Outgoing]:
        sess = self._get(chat)
        flow = sess["data"].get("flow") or "book"
        templates, exceptions, bookings = self.store.snapshot()
        candidates = generate_candidates(
            templates, self.now(), self.config.horizon_days, self.config.min_lead_minutes
        )

        if flow == "reschedule":
            old = self._find_owned_active(bookings, sess["data"].get("booking_id", ""), chat)
            if old is None:
                self.store.clear_session(chat)
                return [
                    Outgoing(
                        "Запись для переноса не найдена или уже неактивна.",
                        [[Button("Мои записи", "m:my")], [Button("В меню", "m:menu")]],
                    )
                ]
            return self._reschedule_slots_messages(
                chat, old, candidates, bookings, exceptions, page, sess
            )

        subject = self._subject_map(templates).get(subject_token)
        if subject is None:
            return [self._begin_book_out(chat)]

        available = free_slots_for_subject(candidates, bookings, exceptions, subject)
        if not available:
            return [
                Outgoing(
                    f"Свободного времени по предмету «{subject}» на ближайшие "
                    f"{self.config.horizon_days} дн. пока нет.\n"
                    "Попробуйте выбрать другой предмет или напишите администратору: "
                    f"{self.config.center_contact}.",
                    [[Button("Другой предмет", "m:book")], [Button("В меню", "m:menu")]],
                )
            ]

        page_size = self.config.slot_page_size
        pages = max(1, (len(available) + page_size - 1) // page_size)
        page = max(0, min(page, pages - 1))
        chunk = available[page * page_size : (page + 1) * page_size]
        lines = [f"Свободное время · {subject}", ""]
        for i, slot in enumerate(chunk, start=page * page_size + 1):
            lines.append(format_slot_line(slot, i))
        lines.extend(["", "Выберите удобное время:"])

        sess["state"] = "idle"
        sess["data"]["flow"] = "book"
        sess["data"].pop("booking_id", None)
        sess["data"].pop("pending_slot", None)
        sess["data"]["subject_token"] = subject_token
        sess["data"]["page"] = page
        self._save(chat, sess)

        rows = [[Button(format_slot_button(s), f"slot:{s.token}")] for s in chunk]
        nav: list[Button] = []
        if page > 0:
            nav.append(Button("← Назад", f"subj:{subject_token}:{page - 1}"))
        if page < pages - 1:
            nav.append(Button("Ещё →", f"subj:{subject_token}:{page + 1}"))
        if nav:
            rows.append(nav)
        rows.append([Button("Другой предмет", "m:book")])
        rows.append([Button("В меню", "m:menu")])
        return [Outgoing("\n".join(lines), rows)]

    def _reschedule_slots_messages(
        self,
        chat: str,
        old: Booking,
        candidates: list[Slot],
        bookings: list[Booking],
        exceptions: list[ExceptionWindow],
        page: int,
        sess: dict,
    ) -> list[Outgoing]:
        available = [
            s
            for s in free_slots_for_subject(candidates, bookings, exceptions, old.subject)
            if not (s.teacher_key == old.teacher_key and s.date == old.date and s.start == old.start)
        ]
        # Сначала тот же педагог, затем другие педагоги этого предмета; внутри — по времени.
        available.sort(key=lambda s: (s.teacher_key != old.teacher_key, s.date, s.start))

        if not available:
            return [
                Outgoing(
                    f"Свободных окон для переноса по предмету «{old.subject}» на ближайшие "
                    f"{self.config.horizon_days} дн. пока нет.\n"
                    f"Запись №{old.id} остаётся в силе.",
                    [[Button("Мои записи", "m:my")], [Button("В меню", "m:menu")]],
                )
            ]

        page_size = self.config.slot_page_size
        pages = max(1, (len(available) + page_size - 1) // page_size)
        page = max(0, min(page, pages - 1))
        chunk = available[page * page_size : (page + 1) * page_size]
        lines = [
            f"Перенос записи №{old.id}",
            f"Сейчас: {format_booking_brief(old)}",
            "",
            f"Свободное время · {old.subject}",
            "",
        ]
        for i, slot in enumerate(chunk, start=page * page_size + 1):
            lines.append(format_slot_line(slot, i))
        lines.extend(["", "Выберите новое время:"])

        sess["state"] = "idle"
        sess["data"]["flow"] = "reschedule"
        sess["data"]["booking_id"] = old.id
        sess["data"].pop("pending_slot", None)
        self._save(chat, sess)

        token = old.subject_token
        rows = [[Button(format_slot_button(s), f"slot:{s.token}")] for s in chunk]
        nav: list[Button] = []
        if page > 0:
            nav.append(Button("← Назад", f"subj:{token}:{page - 1}"))
        if page < pages - 1:
            nav.append(Button("Ещё →", f"subj:{token}:{page + 1}"))
        if nav:
            rows.append(nav)
        rows.append([Button("Назад к записи", "m:my")])
        rows.append([Button("В меню", "m:menu")])
        return [Outgoing("\n".join(lines), rows)]

    # ------------------------------------------------------------------ «время занято»

    def _reserved_out(
        self,
        chat: str,
        busy_slot: Slot,
        sess: dict,
        preserved_booking: Booking | None = None,
    ) -> Outgoing:
        """Сообщение «Время педагога зарезервировано.» + ближайшие альтернативы."""
        templates, exceptions, bookings = self.store.snapshot()
        candidates = generate_candidates(
            templates, self.now(), self.config.horizon_days, self.config.min_lead_minutes
        )
        available = free_slots(candidates, bookings, exceptions)
        alts = alternatives_for(busy_slot, available, self.config.alternatives_limit)

        lines = [RESERVED_PHRASE, ""]
        if preserved_booking is not None:
            lines.append(
                f"Текущая запись №{preserved_booking.id} сохранена: "
                f"{format_booking_brief(preserved_booking)}."
            )
            lines.append("")
        if alts:
            lines.append(f"Предлагаю другое время по предмету «{busy_slot.subject}»:")
            for i, slot in enumerate(alts, start=1):
                lines.append(format_slot_line(slot, i))
        else:
            lines.append(
                f"Свободных окон по предмету «{busy_slot.subject}» на ближайшие "
                f"{self.config.horizon_days} дн. сейчас нет."
            )
            lines.append(
                f"Попробуйте выбрать другой предмет или напишите администратору: "
                f"{self.config.center_contact}."
            )

        flow = sess["data"].get("flow") or "book"
        sess["state"] = "idle"
        sess["data"].pop("pending_slot", None)
        sess["data"].pop("pending_name", None)
        sess["data"].pop("pending_phone", None)
        self._save(chat, sess)

        rows: list[list[Button]] = [
            [Button(format_slot_button(s), f"slot:{s.token}")] for s in alts
        ]
        if flow == "reschedule":
            rows.append(
                [
                    Button("Другое время", f"subj:{busy_slot.subject_token}:0"),
                    Button("Мои записи", "m:my"),
                ]
            )
        else:
            rows.append(
                [
                    Button("Другое время", f"subj:{busy_slot.subject_token}:0"),
                    Button("В меню", "m:menu"),
                ]
            )
        return Outgoing("\n".join(lines), rows)

    # ------------------------------------------------------------------ выбор слота

    def _confirmation_out(self, slot: Slot, name: str, phone: str) -> Outgoing:
        text = (
            "Проверьте данные записи:\n\n"
            f"{format_slot_card(slot)}\n"
            f"Ученик: {name}\n"
            f"Телефон: {format_phone(phone)}\n\n"
            "Всё верно? Подтвердите запись."
        )
        rows = [
            [Button("Подтвердить запись", f"confirm:{slot.token}")],
            [Button("Выбрать другое время", f"subj:{slot.subject_token}:0")],
            [Button("Отмена", "m:menu")],
        ]
        return Outgoing(text, rows)

    def _select_slot_messages(self, chat: str, token: str) -> list[Outgoing]:
        sess = self._get(chat)
        data = sess["data"]
        flow = data.get("flow") or "book"
        templates, exceptions, bookings = self.store.snapshot()
        candidates = generate_candidates(
            templates, self.now(), self.config.horizon_days, self.config.min_lead_minutes
        )
        slot = slot_by_token(candidates, token)

        # ---------- перенос записи ----------
        if flow == "reschedule":
            old = self._find_owned_active(bookings, data.get("booking_id", ""), chat)
            if old is None:
                self.store.clear_session(chat)
                return [
                    Outgoing(
                        "Запись для переноса не найдена или уже неактивна.",
                        [[Button("Мои записи", "m:my")], [Button("В меню", "m:menu")]],
                    )
                ]
            if slot is None:
                first = Outgoing("Это время уже недоступно. Выберите другое из списка:")
                return [first] + self._reschedule_slots_messages(
                    chat, old, candidates, bookings, exceptions, 0, sess
                )
            if (
                slot.teacher_key == old.teacher_key
                and slot.date == old.date
                and slot.start == old.start
            ):
                first = Outgoing("Это то же самое время — выберите другое:")
                return [first] + self._reschedule_slots_messages(
                    chat, old, candidates, bookings, exceptions, 0, sess
                )

            others = [b for b in bookings if b.id != old.id]
            if teacher_conflict(slot, others, exceptions) is not None:
                return [self._reserved_out(chat, slot, sess, preserved_booking=old)]

            own = find_student_conflict(slot, chat, others)
            if own:
                data.pop("pending_slot", None)
                self._save(chat, sess)
                return [
                    Outgoing(
                        "У вас уже есть другая запись на это время:\n\n"
                        f"{format_booking_card(own)}\n\n"
                        f"Текущая запись №{old.id} сохранена. Выберите другое время для переноса.",
                        [
                            [Button("Другое время", f"subj:{old.subject_token}:0")],
                            [Button("Мои записи", "m:my")],
                        ],
                    )
                ]

            sess["state"] = "idle"
            data.pop("pending_name", None)
            data.pop("pending_phone", None)
            data["pending_slot"] = slot.token
            self._save(chat, sess)
            text = (
                f"Подтвердите перенос записи №{old.id}:\n\n"
                f"Было: {format_booking_brief(old)}\n\n"
                f"Станет:\n{format_slot_card(slot)}\n\n"
                f"Ученик: {old.student_name}\n"
                f"Телефон: {format_phone(old.phone)}"
            )
            rows = [
                [Button("Подтвердить перенос", f"confirm:{slot.token}")],
                [Button("Выбрать другое время", f"subj:{old.subject_token}:0")],
                [Button("Мои записи", "m:my")],
            ]
            return [Outgoing(text, rows)]

        # ---------- новая запись ----------
        if slot is None:
            self.store.clear_session(chat)
            first = Outgoing("Это время уже недоступно или прошло. Выберите другое время:")
            return [first, self._begin_book_out(chat)]

        data["flow"] = "book"
        data.pop("booking_id", None)

        same = same_booking_conflict(slot, chat, bookings)
        if same:
            self.store.clear_session(chat)
            return [
                Outgoing(
                    "Вы уже записаны на это время:\n\n"
                    f"{format_booking_card(same)}",
                    [[Button("Мои записи", "m:my")], [Button("В меню", "m:menu")]],
                )
            ]

        own = find_student_conflict(slot, chat, bookings)
        if own:
            sess["state"] = "idle"
            data.pop("pending_slot", None)
            self._save(chat, sess)
            return [
                Outgoing(
                    "У вас уже есть запись на это время:\n\n"
                    f"{format_booking_card(own)}\n\n"
                    "На два занятия одновременно записаться нельзя. "
                    "Сначала перенесите или отмените существующую запись.",
                    [
                        [Button("Мои записи", "m:my")],
                        [Button("Выбрать другое время", f"subj:{slot.subject_token}:0")],
                        [Button("В меню", "m:menu")],
                    ],
                )
            ]

        if teacher_conflict(slot, bookings, exceptions) is not None:
            return [self._reserved_out(chat, slot, sess)]

        # Слот свободен — фиксируем предварительный выбор (ещё не запись!).
        sess["state"] = "idle"
        data["flow"] = "book"
        data["pending_slot"] = token
        data.pop("pending_name", None)
        data.pop("pending_phone", None)
        self._save(chat, sess)

        profile = self.store.get_profile(chat)
        if profile and profile.get("name") and profile.get("phone"):
            return [self._confirmation_out(slot, profile["name"], profile["phone"])]

        sess["state"] = "ask_name"
        self._save(chat, sess)
        text = (
            f"{format_slot_card(slot)}\n\n"
            "Как вас зовут? Напишите имя и фамилию — сохраню их для записи."
        )
        return [Outgoing(text, [[Button("Отмена", "m:menu")]])]

    # ------------------------------------------------------------------ подтверждение

    def _confirm_messages(self, chat: str, token: str) -> tuple[list[Outgoing], str]:
        sess = self._get(chat)
        data = sess["data"]
        flow = data.get("flow") or "book"
        pending = data.get("pending_slot") or ""
        templates, exceptions, bookings = self.store.snapshot()
        now = self.now()
        candidates = generate_candidates(
            templates, now, self.config.horizon_days, self.config.min_lead_minutes
        )
        slot = slot_by_token(candidates, token)

        if slot is None:
            self.store.clear_session(chat)
            return [
                Outgoing("Это время уже недоступно или прошло. Выберите другое время:"),
                self._begin_book_out(chat),
            ], ""

        # ---------- подтверждение переноса ----------
        if flow == "reschedule":
            old = self._find_owned_active(bookings, data.get("booking_id", ""), chat)
            if old is None:
                self.store.clear_session(chat)
                return [
                    Outgoing(
                        "Запись для переноса не найдена или уже неактивна.",
                        [[Button("Мои записи", "m:my")], [Button("В меню", "m:menu")]],
                    )
                ], ""

            if pending != token:
                active_same = next(
                    (
                        b for b in bookings
                        if b.is_active
                        and str(b.chat_id) == chat
                        and b.id != old.id
                        and b.teacher_key == slot.teacher_key
                        and b.date == slot.date
                        and b.start == slot.start
                    ),
                    None,
                )
                if active_same:
                    self.store.clear_session(chat)
                    return [
                        Outgoing(
                            "Занятие уже перенесено на это время:\n\n"
                            f"{format_booking_card(active_same)}",
                            [[Button("Мои записи", "m:my")], [Button("В меню", "m:menu")]],
                        )
                    ], "Занятие перенесено"
                first = Outgoing("Кнопка уже неактуальна. Выберите время для переноса заново:")
                return [first] + self._reschedule_slots_messages(
                    chat, old, candidates, bookings, exceptions, 0, sess
                ), ""

            result = self.store.atomic_reschedule(old.id, chat, slot, now)

            if result.status == "booked":
                new_b = result.booking
                prev = result.previous or old
                self.store.clear_session(chat)
                text = (
                    "Занятие перенесено.\n\n"
                    f"Было: {format_booking_brief(prev)}\n\n"
                    f"Стало:\n{format_booking_card(new_b)}\n\n"
                    "Если планы изменятся, запись снова можно перенести или отменить "
                    "в разделе «Мои записи»."
                )
                self._notify(
                    f"Перенос записи №{prev.id} → №{new_b.id}\n"
                    f"{format_booking_card(new_b)}\nTelegram ID: {chat}"
                )
                return [
                    Outgoing(
                        text,
                        [[Button("Мои записи", "m:my")], [Button("В меню", "m:menu")]],
                    )
                ], "Занятие перенесено"

            if result.status == "teacher_busy":
                return [
                    self._reserved_out(chat, slot, sess, preserved_booking=old)
                ], "Время педагога зарезервировано"

            if result.status == "student_busy":
                data.pop("pending_slot", None)
                self._save(chat, sess)
                existing = result.existing
                existing_card = format_booking_card(existing) if existing else ""
                return [
                    Outgoing(
                        "У вас уже есть другая запись на это время:\n\n"
                        f"{existing_card}\n\n"
                        f"Текущая запись №{old.id} сохранена. Выберите другое время для переноса.",
                        [
                            [Button("Другое время", f"subj:{old.subject_token}:0")],
                            [Button("Мои записи", "m:my")],
                        ],
                    )
                ], ""

            # Запись уже неактивна: возможно, это повторное нажатие «Подтвердить перенос».
            _t, _e, fresh_bookings = self.store.snapshot()
            active_after = next(
                (
                    b for b in fresh_bookings
                    if b.is_active
                    and str(b.chat_id) == chat
                    and b.id != old.id
                    and old.id in b.comment
                ),
                None,
            )
            if active_after:
                self.store.clear_session(chat)
                return [
                    Outgoing(
                        "Занятие уже перенесено:\n\n"
                        f"{format_booking_card(active_after)}",
                        [[Button("Мои записи", "m:my")], [Button("В меню", "m:menu")]],
                    )
                ], "Занятие перенесено"
            self.store.clear_session(chat)
            return [
                Outgoing(
                    "Эта запись уже неактивна — перенос невозможен.",
                    [[Button("Мои записи", "m:my")], [Button("Записаться", "m:book")]],
                )
            ], ""

        # ---------- подтверждение новой записи ----------
        if pending != token:
            active_same = next(
                (
                    b for b in bookings
                    if b.is_active
                    and str(b.chat_id) == chat
                    and b.teacher_key == slot.teacher_key
                    and b.overlaps_slot(slot)
                ),
                None,
            )
            if active_same:
                self.store.clear_session(chat)
                return [
                    Outgoing(
                        "Вы уже записаны на это время:\n\n"
                        f"{format_booking_card(active_same)}",
                        [[Button("Мои записи", "m:my")], [Button("В меню", "m:menu")]],
                    )
                ], ""
            self.store.clear_session(chat)
            return [
                Outgoing("Кнопка уже неактуальна. Выберите время заново:"),
                self._begin_book_out(chat),
            ], ""

        profile = self.store.get_profile(chat)
        if not (profile and profile.get("name") and profile.get("phone")):
            sess["state"] = "ask_name"
            data["pending_name"] = ""
            self._save(chat, sess)
            return [
                Outgoing(
                    f"{format_slot_card(slot)}\n\n"
                    "Как вас зовут? Напишите имя и фамилию — сохраню их для записи.",
                    [[Button("Отмена", "m:menu")]],
                )
            ], ""

        result = self.store.atomic_book(slot, profile["name"], profile["phone"], chat, now)

        if result.status == "booked":
            booking = result.booking
            self.store.clear_session(chat)
            text = (
                "Вы записаны!\n\n"
                f"{format_booking_card(booking)}\n\n"
                "Если планы изменятся, запись можно перенести или отменить "
                "в разделе «Мои записи»."
            )
            self._notify(
                f"Новая запись №{booking.id}\n"
                f"{format_booking_card(booking)}\nTelegram ID: {chat}"
            )
            return [
                Outgoing(
                    text,
                    [[Button("Мои записи", "m:my")], [Button("В меню", "m:menu")]],
                )
            ], "Запись оформлена"

        if result.status == "teacher_busy":
            return [self._reserved_out(chat, slot, sess)], "Время педагога зарезервировано"

        if result.status == "student_busy":
            data.pop("pending_slot", None)
            self._save(chat, sess)
            existing = result.existing
            existing_card = format_booking_card(existing) if existing else ""
            return [
                Outgoing(
                    "У вас уже есть запись на это время:\n\n"
                    f"{existing_card}\n\n"
                    "На два занятия одновременно записаться нельзя. "
                    "Сначала перенесите или отмените существующую запись.",
                    [
                        [Button("Мои записи", "m:my")],
                        [Button("Выбрать другое время", f"subj:{slot.subject_token}:0")],
                        [Button("В меню", "m:menu")],
                    ],
                )
            ], ""

        if result.status == "already_booked":
            existing = result.booking or result.existing
            self.store.clear_session(chat)
            return [
                Outgoing(
                    "Вы уже записаны на это время:\n\n"
                    f"{format_booking_card(existing)}",
                    [[Button("Мои записи", "m:my")], [Button("В меню", "m:menu")]],
                )
            ], ""

        self.store.clear_session(chat)
        return [self._main_out("Не получилось оформить запись. Попробуйте выбрать время ещё раз:")], ""

    # ------------------------------------------------------------------ мои записи / отмена / перенос

    def _my_messages(self, chat: str) -> list[Outgoing]:
        bookings = [
            b for b in self.store.snapshot()[2]
            if b.is_active and str(b.chat_id) == chat
        ]
        bookings.sort(key=lambda b: (b.date, b.start, b.created_at))
        if not bookings:
            return [
                Outgoing(
                    "У вас пока нет активных записей.",
                    [[Button("Записаться на занятие", "m:book")], [Button("В меню", "m:menu")]],
                )
            ]
        messages: list[Outgoing] = []
        for booking in bookings:
            rows = [
                [Button("Перенести", f"move:{booking.id}"), Button("Отменить", f"cancel:{booking.id}")]
            ]
            messages.append(Outgoing(format_booking_card(booking), rows))
        messages[-1].buttons.append([Button("В меню", "m:menu")])
        return messages

    def _ask_cancel_out(self, chat: str, booking_id: str) -> Outgoing:
        bookings = self.store.snapshot()[2]
        booking = next((b for b in bookings if b.id == booking_id), None)
        if booking is None or str(booking.chat_id) != chat or not booking.is_active:
            return Outgoing(
                "Запись не найдена или уже неактивна.",
                [[Button("Мои записи", "m:my")], [Button("В меню", "m:menu")]],
            )
        text = (
            "Отменить это занятие?\n\n"
            f"{format_booking_card(booking)}\n\n"
            "После отмены время освободится для других учеников."
        )
        rows = [
            [Button("Да, отменить", f"cancelyes:{booking.id}")],
            [Button("Нет, оставить", "m:my")],
        ]
        return Outgoing(text, rows)

    def _cancel_yes_messages(self, chat: str, booking_id: str) -> list[Outgoing]:
        result = self.store.cancel_booking(booking_id, chat, self.now())
        if result.status == "cancelled":
            booking = result.booking
            self._notify(
                f"Отмена записи №{booking.id}\n"
                f"{format_booking_card(booking)}\nTelegram ID: {chat}"
            )
            return [
                Outgoing(
                    "Запись отменена. Время снова свободно.\n\n"
                    f"{format_booking_card(booking)}",
                    [[Button("Записаться на занятие", "m:book")], [Button("В меню", "m:menu")]],
                )
            ]
        if result.status == "inactive":
            return [
                Outgoing(
                    "Эта запись уже отменена или перенесена.",
                    [[Button("Мои записи", "m:my")], [Button("В меню", "m:menu")]],
                )
            ]
        return [
            Outgoing(
                "Запись не найдена.",
                [[Button("Мои записи", "m:my")], [Button("В меню", "m:menu")]],
            )
        ]

    def _move_messages(self, chat: str, booking_id: str) -> list[Outgoing]:
        bookings = self.store.snapshot()[2]
        old = self._find_owned_active(bookings, booking_id, chat)
        if old is None:
            return [
                Outgoing(
                    "Запись не найдена или уже неактивна.",
                    [[Button("Мои записи", "m:my")], [Button("В меню", "m:menu")]],
                )
            ]
        sess = self._new_session(flow="reschedule", booking_id=old.id)
        self._save(chat, sess)
        return self._slots_messages(chat, old.subject_token, 0)

    # ------------------------------------------------------------------ ввод текста

    def _handle_phone_input(self, chat: str, raw_phone: str, from_contact: bool = False) -> Reply:
        sess = self._get(chat)
        if sess.get("state") != "ask_phone":
            if from_contact:
                return Reply(
                    [
                        self._main_out(
                            "Спасибо! Чтобы записаться, выберите занятие и свободное время — "
                            "телефон подставится автоматически."
                        )
                    ]
                )
            return Reply([self._main_out("Сейчас телефон не нужен. Выберите действие:")])

        phone = normalize_phone(raw_phone)
        if not phone:
            return Reply(
                [
                    Outgoing(
                        "Не похоже на номер телефона. Напишите в формате +7 999 123-45-67 "
                        "или нажмите «Отмена».",
                        [[Button("Отмена", "m:menu")]],
                    )
                ]
            )

        data = sess["data"]
        profile = self.store.get_profile(chat) or {}
        name = data.get("pending_name") or profile.get("name") or "Ученик"
        self.store.save_profile(chat, name, phone)

        token = data.get("pending_slot") or ""
        sess["state"] = "idle"
        data["flow"] = "book"
        data.pop("booking_id", None)
        data["pending_slot"] = token
        data.pop("pending_name", None)
        self._save(chat, sess)

        # Повторная проверка выбранного времени: пока ученик вводил данные,
        # слот мог занять другой ученик или администратор.
        return Reply(self._select_slot_messages(chat, token))

    def handle_message(
        self,
        chat_id: str | int,
        text: str | None,
        first_name: str = "",
        contact_phone: str | None = None,
    ) -> Reply:
        chat = str(chat_id)
        text = (text or "").strip()

        if contact_phone is not None and str(contact_phone).strip():
            return self._handle_phone_input(chat, str(contact_phone), from_contact=True)

        if text.startswith("/"):
            cmd = text.split()[0][1:].split("@")[0].lower()
            if cmd == "start":
                self.store.clear_session(chat)
                greeting = f"Здравствуйте, {first_name}!" if first_name else "Здравствуйте!"
                return Reply(
                    [
                        self._main_out(
                            f"{greeting} Это бот записи ({self.config.center_name}).\n\n"
                            "Помогу выбрать свободное время и записаться на занятие, "
                            "а также перенести или отменить запись."
                        )
                    ]
                )
            if cmd in {"book", "zapis", "запись", "записаться"}:
                return Reply([self._begin_book_out(chat)])
            if cmd in {"free", "svobodno", "свободно"}:
                return Reply([self._begin_book_out(chat, free_mode=True)])
            if cmd in {"my", "moi", "мои", "записи"}:
                self.store.clear_session(chat)
                return Reply(self._my_messages(chat))
            if cmd in {"help", "pomosh", "помощь"}:
                self.store.clear_session(chat)
                return Reply([self._help_out()])
            if cmd in {"cancel", "otmena", "отмена"}:
                self.store.clear_session(chat)
                return Reply([self._main_out("Хорошо, действие отменено. Что хотите сделать?")])
            if cmd == "whoami":
                return Reply(
                    [Outgoing(f"Ваш ID для настроек: {chat}", [[Button("В меню", "m:menu")]])]
                )
            return Reply([self._main_out("Не знаю такой команды. Вот что я умею:")])

        if not text:
            return Reply([self._main_out("Я понимаю текст и кнопки. Выберите действие в меню:")])

        sess = self._get(chat)
        state = sess.get("state", "idle")

        if state == "ask_name":
            if self._is_cancel_text(text):
                self.store.clear_session(chat)
                return Reply(
                    [
                        self._main_out(
                            "Хорошо, отменил. Если захотите записаться — выберите время заново."
                        )
                    ]
                )
            name = normalize_name(text)
            if not name:
                return Reply(
                    [
                        Outgoing(
                            "Пожалуйста, напишите имя и фамилию текстом — например, Иван Иванов.",
                            [[Button("Отмена", "m:menu")]],
                        )
                    ]
                )
            sess["data"]["pending_name"] = name
            sess["state"] = "ask_phone"
            self._save(chat, sess)
            return Reply(
                [
                    Outgoing(
                        f"Приятно познакомиться, {name}! Оставьте, пожалуйста, телефон для связи — "
                        "например, +7 999 123-45-67.\n\nМожно просто написать номер сообщением.",
                        [[Button("Отмена", "m:menu")]],
                    )
                ]
            )

        if state == "ask_phone":
            if self._is_cancel_text(text):
                self.store.clear_session(chat)
                return Reply(
                    [
                        self._main_out(
                            "Хорошо, отменил. Если захотите записаться — выберите время заново."
                        )
                    ]
                )
            return self._handle_phone_input(chat, text)

        low = normalize_key(text)
        if self._is_cancel_text(text):
            self.store.clear_session(chat)
            return Reply([self._main_out("Хорошо, действие отменено. Что хотите сделать?")])

        if any(k in low for k in ("мои запис", "моя запись", "перенес", "отмен")):
            self.store.clear_session(chat)
            return Reply(self._my_messages(chat))
        if any(k in low for k in ("свободн", "окошк", "окна", "расписан")):
            return Reply([self._begin_book_out(chat, free_mode=True)])
        if any(k in low for k in ("запис", "забронир", "хочу на", "можно на", "запиши")):
            return Reply([self._begin_book_out(chat)])
        if any(
            k in low
            for k in (
                "помощ", "вопрос", "контакт", "телефон", "адрес", "как добраться",
                "цен", "стоимост", "сколько стоит", "оплат", "прайс", "метро", "где вы",
            )
        ):
            self.store.clear_session(chat)
            return Reply([self._help_out(low)])

        return Reply(
            [
                self._main_out(
                    "Я помогаю записаться на занятие, проверить свободное время, "
                    "перенести или отменить запись. Выберите, что нужно:"
                )
            ]
        )

    # ------------------------------------------------------------------ callback-кнопки

    def handle_callback(self, chat_id: str | int, data: str, first_name: str = "") -> Reply:
        chat = str(chat_id)
        data = (data or "").strip()
        try:
            if data == "m:menu":
                self.store.clear_session(chat)
                return Reply([self._main_out()])
            if data == "m:book":
                return Reply([self._begin_book_out(chat)])
            if data == "m:free":
                return Reply([self._begin_book_out(chat, free_mode=True)])
            if data == "m:my":
                self.store.clear_session(chat)
                return Reply(self._my_messages(chat))
            if data == "m:help":
                self.store.clear_session(chat)
                return Reply([self._help_out()])
            if data.startswith("subj:"):
                parts = data.split(":")
                token = parts[1] if len(parts) > 1 else ""
                page = parse_int(parts[2], 0) if len(parts) > 2 else 0
                return Reply(self._slots_messages(chat, token, page or 0))
            if data.startswith("slot:"):
                return Reply(self._select_slot_messages(chat, data.split(":", 1)[1]))
            if data.startswith("confirm:"):
                messages, toast = self._confirm_messages(chat, data.split(":", 1)[1])
                return Reply(messages, toast)
            if data.startswith("cancel:"):
                return Reply([self._ask_cancel_out(chat, data.split(":", 1)[1])])
            if data.startswith("cancelyes:"):
                return Reply(self._cancel_yes_messages(chat, data.split(":", 1)[1]))
            if data.startswith("move:"):
                return Reply(self._move_messages(chat, data.split(":", 1)[1]))
            return Reply(
                [self._main_out("Кнопка устарела. Вот главное меню:")],
                toast="Кнопка устарела",
            )
        except Exception:
            log.exception("Ошибка обработки кнопки %r для chat_id=%s", data, chat)
            return Reply(
                [
                    self._main_out(
                        "Что-то пошло не так. Попробуйте ещё раз или напишите администратору: "
                        f"{self.config.center_contact}"
                    )
                ]
            )
