"""Локальное веб-демо: чат с ботом и живая мини-таблица «Записи».

Внимание: у веб-демо нет авторизации, оно предназначено только для локального
запуска (127.0.0.1). Не выкладывайте его в открытый доступ как есть.
"""
from __future__ import annotations

import logging
from collections import deque
from datetime import datetime

from flask import Flask, jsonify, render_template, request

from .config import Config
from .conversation import BookingBot
from .formatting import format_phone, format_time_range
from .models import Reply
from .schedule import free_slots, generate_candidates
from .timeutil import format_date_full, format_date_short, normalize_key

log = logging.getLogger(__name__)


def _reply_json(reply: Reply) -> dict:
    return {
        "messages": [
            {
                "text": m.text,
                "buttons": [
                    [
                        {"text": b.text, "data": b.data, "url": b.url}
                        for b in row
                    ]
                    for row in m.buttons
                ],
            }
            for m in reply.messages
        ],
        "toast": reply.toast,
    }


def _status_key(status: str) -> str:
    key = normalize_key(status)
    if key in {"подтверждена", "подтвержден", "записан", "записана", "активна", "активен"}:
        return "active"
    if "отмен" in key:
        return "cancelled"
    if "перенес" in key:
        return "rescheduled"
    return "other"


def create_web_app(config: Config, store) -> Flask:
    events: deque[dict] = deque(maxlen=20)

    def notify_admin(text: str) -> None:
        tz = config.tzinfo
        events.appendleft(
            {
                "time": datetime.now(tz).strftime("%H:%M:%S"),
                "text": text,
            }
        )

    bot = BookingBot(config, store, notify_admin=notify_admin)
    app = Flask(
        __name__,
        static_folder=str(config.web_dir),
        static_url_path="",
        template_folder=str(config.web_dir),
    )
    try:
        app.json.ensure_ascii = False
    except AttributeError:
        app.config["JSON_AS_ASCII"] = False
    app.extensions["booking_bot"] = bot
    app.extensions["demo_events"] = events

    @app.after_request
    def _no_cache_api(response):
        if request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/")
    def index():
        return render_template(
            "index.html",
            center_name=config.center_name,
            center_contact=config.center_contact,
        )

    def _chat_id(payload: dict) -> str:
        chat_id = str(payload.get("chat_id") or "").strip()[:64]
        return chat_id

    @app.post("/api/message")
    def api_message():
        payload = request.get_json(silent=True) or {}
        chat_id = _chat_id(payload)
        if not chat_id:
            return jsonify({"error": "Не передан chat_id"}), 400
        text = str(payload.get("text") or "")[:2000]
        first_name = str(payload.get("first_name") or "")[:40]
        try:
            reply = bot.handle_message(chat_id, text, first_name=first_name)
        except Exception:
            log.exception("Ошибка /api/message для chat_id=%s", chat_id)
            return jsonify({"error": "Внутренняя ошибка бота. Попробуйте ещё раз."}), 500
        return jsonify(_reply_json(reply))

    @app.post("/api/callback")
    def api_callback():
        payload = request.get_json(silent=True) or {}
        chat_id = _chat_id(payload)
        if not chat_id:
            return jsonify({"error": "Не передан chat_id"}), 400
        data = str(payload.get("data") or "")[:200]
        try:
            reply = bot.handle_callback(chat_id, data)
        except Exception:
            log.exception("Ошибка /api/callback для chat_id=%s", chat_id)
            return jsonify({"error": "Внутренняя ошибка бота. Попробуйте ещё раз."}), 500
        return jsonify(_reply_json(reply))

    @app.get("/api/overview")
    def api_overview():
        try:
            templates, exceptions, bookings = store.snapshot()
            now = bot.now()
            candidates = generate_candidates(
                templates, now, config.horizon_days, config.min_lead_minutes
            )
            available = free_slots(candidates, bookings, exceptions)
            active_templates = [t for t in templates if t.is_active]
            teachers = sorted({t.teacher for t in active_templates})
            subjects = sorted({t.subject for t in active_templates})
            active_count = sum(1 for b in bookings if b.is_active)

            rows = []
            for booking in reversed(bookings):  # новые сверху
                rows.append(
                    {
                        "id": booking.id,
                        "date": format_date_full(booking.date),
                        "date_short": format_date_short(booking.date),
                        "time": format_time_range(booking.start, booking.end),
                        "teacher": booking.teacher,
                        "subject": booking.subject,
                        "format": booking.format,
                        "student": booking.student_name,
                        "phone": format_phone(booking.phone),
                        "chat_id": booking.chat_id,
                        "status": booking.status,
                        "status_key": _status_key(booking.status),
                        "created_at": booking.created_at,
                        "comment": booking.comment,
                    }
                )
            events_snapshot = list(events)
        except Exception as exc:
            log.exception("Ошибка /api/overview")
            return jsonify({"error": f"Не удалось прочитать расписание: {exc}"}), 500

        return jsonify(
            {
                "mode": store.mode,
                "center_name": config.center_name,
                "contact": config.center_contact,
                "now": now.strftime("%d.%m.%Y %H:%M"),
                "stats": {
                    "free": len(available),
                    "active": active_count,
                    "teachers": len(teachers),
                    "subjects": len(subjects),
                    "total": len(bookings),
                },
                "subjects": subjects,
                "bookings": rows,
                "events": events_snapshot,
            }
        )

    return app
