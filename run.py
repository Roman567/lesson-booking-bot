#!/usr/bin/env python3
"""Запуск бота записи учеников и расписания.

Команды:
  python run.py web            — локальное веб-демо (чат + мини-таблица)
  python run.py telegram       — Telegram-бот (long polling)
  python run.py init-sheet     — создать листы и шапки в Google Таблице
  python run.py check          — проверить настройки и доступы
  python run.py reset-demo     — очистить локальную демо-базу
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

try:
    from dotenv import load_dotenv

    load_dotenv(BASE_DIR / ".env")
except ImportError:  # python-dotenv не обязателен, если переменные заданы в окружении
    pass

import requests  # noqa: E402

from bot_zapisi.config import Config  # noqa: E402
from bot_zapisi.conversation import BookingBot  # noqa: E402
from bot_zapisi.google_client import GoogleSheetsError  # noqa: E402
from bot_zapisi.google_store import GoogleSheetsStore  # noqa: E402
from bot_zapisi.store import create_store  # noqa: E402
from bot_zapisi.telegram_bot import (  # noqa: E402
    TelegramClient,
    TelegramError,
    TelegramRunner,
    make_admin_notifier,
)
from bot_zapisi.web_app import create_web_app  # noqa: E402

log = logging.getLogger("run")


def setup_logging(verbose: bool = False) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def cmd_web(args, config: Config) -> int:
    config.web_host = args.host or config.web_host
    config.web_port = args.port or config.web_port
    store = create_store(config, backend=args.backend)
    app = create_web_app(config, store)
    url = f"http://{config.web_host}:{config.web_port}"
    print()
    print(f"  Веб-демо бота записи: {url}")
    print(f"  Хранилище: {'Google Таблицы' if store.mode == 'google' else 'локальная таблица (SQLite)'}")
    print("  Откройте ссылку в браузере. Остановить сервер — Ctrl+C.")
    print()
    app.run(
        host=config.web_host,
        port=config.web_port,
        debug=False,
        threaded=True,
        use_reloader=False,
    )
    return 0


def cmd_telegram(args, config: Config) -> int:
    if not config.telegram_bot_token:
        print(
            "Не указан TELEGRAM_BOT_TOKEN.\n"
            "Создайте бота в @BotFather, скопируйте токен в .env и запустите снова.\n"
            "Без токена можно проверить логику в веб-демо: python run.py web"
        )
        return 2

    store = create_store(config)
    client = TelegramClient(config.telegram_bot_token)
    notify_admin = make_admin_notifier(client, config.admin_chat_id)
    bot = BookingBot(config, store, notify_admin=notify_admin)
    if config.admin_chat_id:
        log.info("Уведомления администратору: chat_id=%s", config.admin_chat_id)
    runner = TelegramRunner(client, bot, admin_chat_id=config.admin_chat_id)
    try:
        runner.run()
    except KeyboardInterrupt:
        print("\nБот остановлен.")
    return 0


def cmd_init_sheet(args, config: Config) -> int:
    if not config.google_configured:
        print(
            "Google Таблица не настроена.\n"
            "Укажите в .env GOOGLE_SPREADSHEET_ID и GOOGLE_CREDENTIALS_FILE, затем повторите:\n"
            "  python run.py init-sheet"
        )
        return 2

    store = GoogleSheetsStore(config)
    store.ensure_schema()
    seeded = store.seed_demo(force=args.reset)
    email = store.client.service_account_email
    print(f"Таблица: {config.google_spreadsheet_id}")
    print(f"Сервисный аккаунт: {email}")
    print("Листы и шапки готовы: «Расписание», «Исключения», «Записи».")
    if args.reset:
        print("Данные на трёх листах очищены и заменены учебным расписанием «Маяк».")
    elif seeded:
        print("Лист «Расписание» заполнен учебным расписанием «Маяк» (12 строк).")
        print("Замените его на своё расписание или отредактируйте строки в таблице.")
    else:
        print("Лист «Расписание» уже заполнен — данные не тронуты. Для перезаписи: --reset")
    return 0


def cmd_check(args, config: Config) -> int:
    print("Проверка настроек бота записи\n")
    print(f"Центр: {config.center_name}")
    print(f"Часовой пояс: {config.timezone}")
    print(f"Режим хранения: {config.resolved_storage_mode()} (STORAGE_MODE={config.storage_mode})")
    print(f"Локальная база: {config.db_path}")

    ok = True
    print()
    if config.google_configured:
        try:
            store = GoogleSheetsStore(config)
            store.ensure_schema()
            templates, exceptions, bookings = store.snapshot()
            print("Google Таблицы: ОК")
            print(f"  spreadsheet_id: {config.google_spreadsheet_id}")
            print(f"  сервисный аккаунт: {store.client.service_account_email}")
            print(
                f"  шаблонов расписания: {len(templates)}, исключений: {len(exceptions)}, "
                f"записей: {len(bookings)}"
            )
            if not templates:
                print("  ВНИМАНИЕ: лист «Расписание» пуст — запустите python run.py init-sheet.")
        except GoogleSheetsError as exc:
            ok = False
            print(f"Google Таблицы: ОШИБКА\n  {exc}")
    else:
        print(
            "Google Таблицы: не настроены (буду работать локально).\n"
            "  Для подключения заполните GOOGLE_SPREADSHEET_ID и GOOGLE_CREDENTIALS_FILE в .env."
        )
        store = create_store(config, backend="local")
        templates, exceptions, bookings = store.snapshot()
        print(
            f"  локально: шаблонов {len(templates)}, исключений {len(exceptions)}, записей {len(bookings)}"
        )

    print()
    if config.telegram_bot_token:
        try:
            resp = requests.get(
                f"https://api.telegram.org/bot{config.telegram_bot_token}/getMe", timeout=10
            )
            payload = resp.json()
            if payload.get("ok"):
                me = payload.get("result") or {}
                print(f"Telegram: ОК · бот @{me.get('username', '?')}")
            else:
                ok = False
                print(f"Telegram: ОШИБКА · {payload.get('description', 'неверный токен')}")
        except (requests.RequestException, ValueError) as exc:
            ok = False
            print(f"Telegram: ОШИБКА связи · {exc}")
    else:
        print("Telegram: токен не указан (доступно только веб-демо: python run.py web)")

    if config.admin_chat_id:
        print(f"Уведомления администратору: включены (chat_id={config.admin_chat_id})")
    else:
        print("Уведомления администратору: выключены (ADMIN_CHAT_ID не задан)")

    print()
    print("Итог:", "всё готово к запуску." if ok else "есть ошибки — смотрите выше.")
    return 0 if ok else 1


def cmd_reset_demo(args, config: Config) -> int:
    if not args.yes:
        print(
            "Будут удалены локальная база записей, профили и состояния диалогов:\n"
            f"  {config.db_path}\n"
            "Google Таблица не затрагивается. Для подтверждения запустите:\n"
            "  python run.py reset-demo --yes"
        )
        return 2
    removed = []
    for suffix in ("", "-wal", "-shm"):
        path = Path(str(config.db_path) + suffix)
        if path.exists():
            path.unlink()
            removed.append(str(path))
    print("Локальная демо-база очищена." if removed else "Локальная демо-база уже была пуста.")
    print("При следующем запуске демо-расписание загрузится заново.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Бот записи учеников и расписания (Telegram + Google Таблицы / локальное демо)"
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="подробные логи")
    sub = parser.add_subparsers(dest="command", required=True)

    web = sub.add_parser("web", help="локальное веб-демо (чат + мини-таблица)")
    web.add_argument("--host", default=None, help="хост (по умолчанию 127.0.0.1)")
    web.add_argument("--port", type=int, default=None, help="порт (по умолчанию 8080)")
    web.add_argument(
        "--backend",
        choices=("local", "google"),
        default="local",
        help="хранилище веб-демо: local (безопасно, по умолчанию) или google",
    )
    web.set_defaults(func=cmd_web)

    telegram = sub.add_parser("telegram", help="запустить Telegram-бота (long polling)")
    telegram.set_defaults(func=cmd_telegram)

    init_sheet = sub.add_parser("init-sheet", help="создать листы и шапки в Google Таблице")
    init_sheet.add_argument(
        "--reset",
        action="store_true",
        help="ОПАСНО: очистить данные на листах и записать учебное расписание заново",
    )
    init_sheet.set_defaults(func=cmd_init_sheet)

    check = sub.add_parser("check", help="проверить настройки, доступ к таблице и токен")
    check.set_defaults(func=cmd_check)

    reset = sub.add_parser("reset-demo", help="очистить локальную демо-базу")
    reset.add_argument("--yes", action="store_true", help="подтвердить очистку")
    reset.set_defaults(func=cmd_reset_demo)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    setup_logging(args.verbose)
    config = Config.from_env()
    try:
        return int(args.func(args, config) or 0)
    except GoogleSheetsError as exc:
        print(f"Ошибка Google Таблиц: {exc}", file=sys.stderr)
        return 1
    except TelegramError as exc:
        print(f"Ошибка Telegram: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
