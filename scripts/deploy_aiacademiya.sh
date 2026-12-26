#!/usr/bin/env bash
# Деплой публичного демо «Бот записи» (статичный фронтенд + PHP API) на хостинг с SSH и PHP 8.
#
# Использование:
#   BOT_DEPLOY_HOST="user@host" \
#   BOT_REMOTE_SITE="/var/www/site/demo/book-lesson" \
#   BOT_REMOTE_DATA="/var/www/data/book-lesson-demo-data" \
#   BOT_PUBLIC_URL="https://example.ru/demo/book-lesson/" \
#   ./scripts/deploy_aiacademiya.sh
#
# Обязательные переменные:
#   BOT_DEPLOY_HOST — SSH-алиас или user@host
#   BOT_REMOTE_SITE — папка демо в веб-корне
#   BOT_REMOTE_DATA — каталог данных вне веб-корня
#   BOT_PUBLIC_URL  — публичный URL демо со слэшем в конце
# Необязательные:
#   CENTER_NAME, CENTER_CONTACT, CENTER_ADDRESS, BOT_ADMIN_KEY
#   GOOGLE_SPREADSHEET_ID — ID Google Таблицы (или .deploy/book-lesson-google.json)
#                            если задан и есть credentials/service_account.json,
#                            демо и Telegram-бот работают с Google Таблицей.
#
# На сервере: статика + PHP API в BOT_REMOTE_SITE, база — вне веб-корня в BOT_REMOTE_DATA.
# Ключ администратора для страницы настроек Telegram хранится локально в
# .deploy/book-lesson-admin-key.txt (в веб-корень не попадает, кроме config.php).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HOST="${BOT_DEPLOY_HOST:?Укажите BOT_DEPLOY_HOST — SSH-алиас или user@host}"
REMOTE_SITE="${BOT_REMOTE_SITE:?Укажите BOT_REMOTE_SITE — папку демо в веб-корне}"
REMOTE_DATA="${BOT_REMOTE_DATA:?Укажите BOT_REMOTE_DATA — каталог данных вне веб-корня}"
PUBLIC_URL="${BOT_PUBLIC_URL:?Укажите BOT_PUBLIC_URL — публичный URL демо со слэшем в конце}"

CENTER_NAME="${CENTER_NAME:-Центр «Маяк»}"
CENTER_CONTACT="${CENTER_CONTACT:-@mayak_admin}"
CENTER_ADDRESS="${CENTER_ADDRESS:-Москва, ул. Лесная, 7 (вход со двора)}"

mkdir -p "$ROOT/.deploy"
chmod 700 "$ROOT/.deploy"
ADMIN_KEY_FILE="$ROOT/.deploy/book-lesson-admin-key.txt"
if [ -n "${BOT_ADMIN_KEY:-}" ]; then
  ADMIN_KEY="$BOT_ADMIN_KEY"
elif [ -s "$ADMIN_KEY_FILE" ]; then
  ADMIN_KEY="$(tr -d '[:space:]' < "$ADMIN_KEY_FILE")"
else
  ADMIN_KEY="$(python3 -c 'import secrets; print(secrets.token_hex(24))')"
fi
printf '%s\n' "$ADMIN_KEY" > "$ADMIN_KEY_FILE"
chmod 600 "$ADMIN_KEY_FILE"

# Google Таблицы (опционально): ID из окружения или .deploy/book-lesson-google.json
GOOGLE_SPREADSHEET_ID="${GOOGLE_SPREADSHEET_ID:-}"
if [ -z "$GOOGLE_SPREADSHEET_ID" ] && [ -f "$ROOT/.deploy/book-lesson-google.json" ]; then
  GOOGLE_SPREADSHEET_ID="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("spreadsheet_id",""))' "$ROOT/.deploy/book-lesson-google.json")"
fi
GOOGLE_CREDENTIALS_LOCAL="$ROOT/credentials/service_account.json"
GOOGLE_CREDENTIALS_REMOTE=""
if [ -n "$GOOGLE_SPREADSHEET_ID" ] && [ -s "$GOOGLE_CREDENTIALS_LOCAL" ]; then
  GOOGLE_CREDENTIALS_REMOTE="$REMOTE_DATA/google-service-account.json"
fi

BUILD="$ROOT/.deploy-build"
rm -rf "$BUILD"
mkdir -p "$BUILD/fonts"
cp -R "$ROOT/web/fonts/." "$BUILD/fonts/"
cp "$ROOT/web/styles.css" "$ROOT/web/app.js" "$BUILD/"
cp "$ROOT/hosting/bot/api.php" "$ROOT/hosting/bot/bot_core.php" "$ROOT/hosting/bot/bot_google.php" "$ROOT/hosting/bot/admin.php" "$ROOT/hosting/bot/.htaccess" "$BUILD/"

BZ_CENTER_NAME="$CENTER_NAME" \
BZ_CENTER_CONTACT="$CENTER_CONTACT" \
BZ_CENTER_ADDRESS="$CENTER_ADDRESS" \
BZ_REMOTE_DATA="$REMOTE_DATA" \
BZ_PUBLIC_URL="$PUBLIC_URL" \
BZ_ADMIN_KEY="$ADMIN_KEY" \
BZ_GOOGLE_SPREADSHEET_ID="$GOOGLE_SPREADSHEET_ID" \
BZ_GOOGLE_CREDENTIALS_FILE="$GOOGLE_CREDENTIALS_REMOTE" \
python3 - "$ROOT/web/index.html" "$BUILD/index.html" "$BUILD/config.php" <<'PY'
import html
import os
import sys
from pathlib import Path

src, out_html, out_php = sys.argv[1:4]
name = os.environ["BZ_CENTER_NAME"]
contact = os.environ["BZ_CENTER_CONTACT"]
address = os.environ["BZ_CENTER_ADDRESS"]
remote_data = os.environ["BZ_REMOTE_DATA"]
public_url = os.environ["BZ_PUBLIC_URL"]
admin_key = os.environ["BZ_ADMIN_KEY"]
google_spreadsheet_id = os.environ.get("BZ_GOOGLE_SPREADSHEET_ID", "")
google_credentials_file = os.environ.get("BZ_GOOGLE_CREDENTIALS_FILE", "")

tpl = Path(src).read_text(encoding="utf-8")
tpl = tpl.replace("{{ center_name }}", html.escape(name, quote=False))
tpl = tpl.replace("{{ center_contact }}", html.escape(contact, quote=False))
Path(out_html).write_text(tpl, encoding="utf-8")


def php_str(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


php = (
    "<?php\n"
    "// Сгенерировано scripts/deploy_aiacademiya.sh\n"
    "return [\n"
    f"    'center_name' => {php_str(name)},\n"
    f"    'center_contact' => {php_str(contact)},\n"
    f"    'center_address' => {php_str(address)},\n"
    "    'timezone' => 'Europe/Moscow',\n"
    f"    'db_path' => {php_str(remote_data + '/book-lesson.sqlite3')},\n"
    "    'horizon_days' => 14,\n"
    "    'min_lead_minutes' => 60,\n"
    "    'slot_page_size' => 6,\n"
    "    'alternatives_limit' => 3,\n"
    f"    'public_url' => {php_str(public_url)},\n"
    f"    'admin_key' => {php_str(admin_key)},\n"
    f"    'google_spreadsheet_id' => {php_str(google_spreadsheet_id)},\n"
    f"    'google_credentials_file' => {php_str(google_credentials_file)},\n"
    "];\n"
)
Path(out_php).write_text(php, encoding="utf-8")
PY

echo "→ Готовлю каталоги на $HOST"
ssh "$HOST" "mkdir -p '$REMOTE_SITE' '$REMOTE_DATA' && chmod 700 '$REMOTE_DATA'"

echo "→ Загружаю демо в $REMOTE_SITE"
rsync -az --delete "$BUILD/" "$HOST:$REMOTE_SITE/"
ssh "$HOST" "chmod 755 '$REMOTE_SITE' '$REMOTE_SITE/fonts' && chmod 644 '$REMOTE_SITE'/*.html '$REMOTE_SITE'/*.css '$REMOTE_SITE'/*.js '$REMOTE_SITE'/.htaccess '$REMOTE_SITE'/fonts/* && chmod 644 '$REMOTE_SITE'/api.php '$REMOTE_SITE'/bot_core.php '$REMOTE_SITE'/bot_google.php '$REMOTE_SITE'/admin.php && chmod 600 '$REMOTE_SITE'/config.php && chmod 700 '$REMOTE_DATA'"

if [ -n "$GOOGLE_CREDENTIALS_REMOTE" ]; then
  echo "→ Загружаю ключ сервисного аккаунта Google вне веб-корня"
  rsync -az "$GOOGLE_CREDENTIALS_LOCAL" "$HOST:$GOOGLE_CREDENTIALS_REMOTE"
  ssh "$HOST" "chmod 600 '$GOOGLE_CREDENTIALS_REMOTE'"
fi

echo "→ Проверяю API и прогреваю базу"
curl -fsS --max-time 40 "${PUBLIC_URL}api/overview" | python3 -c "import sys,json; d=json.load(sys.stdin); s=d['stats']; print('  режим:', d['mode'], '| свободных окон:', s['free'], '| записей:', s['total'], '| Google:', d.get('sheet_url','—'))"

echo "Готово: ${PUBLIC_URL}"
echo "Настройки Telegram: ${PUBLIC_URL}settings/?key=${ADMIN_KEY}"
if [ -n "$GOOGLE_SPREADSHEET_ID" ]; then
  echo "Google Таблица: https://docs.google.com/spreadsheets/d/${GOOGLE_SPREADSHEET_ID}/edit"
fi
