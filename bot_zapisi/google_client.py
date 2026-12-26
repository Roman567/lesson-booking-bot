"""Минимальный клиент Google Sheets API v4 без тяжёлых SDK.

Авторизация — сервисный аккаунт (JWT RS256 → OAuth2 access token).
Чтение — FORMATTED_VALUE, запись — RAW (строки не превращаются в формулы и числа).
"""
from __future__ import annotations

import base64
import json
import logging
import time as time_module
from pathlib import Path
from urllib.parse import quote

import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets"
DEFAULT_TOKEN_URI = "https://oauth2.googleapis.com/token"
DEFAULT_API_BASE = "https://sheets.googleapis.com/v4/spreadsheets"

log = logging.getLogger(__name__)


class GoogleSheetsError(RuntimeError):
    """Ошибка доступа к Google Таблице с понятным текстом для человека."""


def col_letter(number: int) -> str:
    """1 → A, 14 → N, 27 → AA."""
    if number < 1:
        raise ValueError("Номер колонки начинается с 1")
    result = ""
    while number:
        number, rem = divmod(number - 1, 26)
        result = chr(65 + rem) + result
    return result


def a1(title: str, cells: str) -> str:
    safe_title = str(title).replace("'", "''")
    return f"'{safe_title}'!{cells}"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _quote_range(range_: str) -> str:
    return quote(range_, safe="")


class GoogleSheetsClient:
    def __init__(
        self,
        spreadsheet_id: str,
        credentials_file: str | Path | None = None,
        credentials_info: dict | None = None,
        session: requests.Session | None = None,
        token_uri: str | None = None,
        api_base: str = DEFAULT_API_BASE,
    ):
        self.spreadsheet_id = (spreadsheet_id or "").strip()
        if not self.spreadsheet_id:
            raise GoogleSheetsError("Не указан GOOGLE_SPREADSHEET_ID.")
        self.api_base = api_base.rstrip("/")
        self._http = session or requests.Session()
        self._credentials = self._load_credentials(credentials_file, credentials_info)
        self.service_account_email = str(self._credentials.get("client_email") or "")
        self._token_uri = token_uri or self._credentials.get("token_uri") or DEFAULT_TOKEN_URI
        self._private_key = self._load_private_key(self._credentials.get("private_key"))
        self._token: str | None = None
        self._token_expiry: float = 0.0

    # ---------- авторизация ----------

    @staticmethod
    def _load_credentials(credentials_file, credentials_info) -> dict:
        if credentials_info is not None:
            info = credentials_info
        else:
            if not credentials_file:
                raise GoogleSheetsError("Не указан файл ключа сервисного аккаунта (GOOGLE_CREDENTIALS_FILE).")
            path = Path(credentials_file)
            if not path.is_file():
                raise GoogleSheetsError(
                    f"Файл ключа сервисного аккаунта не найден: {path}. "
                    "Положите JSON из Google Cloud в credentials/service_account.json."
                )
            try:
                info = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise GoogleSheetsError(f"Не удалось прочитать JSON сервисного аккаунта: {exc}") from exc
        if not isinstance(info, dict) or info.get("type") != "service_account":
            raise GoogleSheetsError("Файл ключа не похож на JSON сервисного аккаунта Google Cloud.")
        if not info.get("client_email") or not info.get("private_key"):
            raise GoogleSheetsError("В JSON сервисного аккаунта нет client_email или private_key.")
        return info

    @staticmethod
    def _load_private_key(pem: str | None):
        if not pem:
            raise GoogleSheetsError("В JSON сервисного аккаунта нет private_key.")
        try:
            return serialization.load_pem_private_key(
                pem.replace("\\n", "\n").encode("utf-8"), password=None
            )
        except Exception as exc:  # cryptography бросает разные типы ошибок
            raise GoogleSheetsError(f"Не удалось разобрать private_key сервисного аккаунта: {exc}") from exc

    def _build_assertion(self) -> str:
        now = int(time_module.time())
        header = {"alg": "RS256", "typ": "JWT"}
        claims = {
            "iss": self.service_account_email,
            "scope": SHEETS_SCOPE,
            "aud": self._token_uri,
            "iat": now,
            "exp": now + 3600,
        }
        signing_input = (
            _b64url(json.dumps(header, separators=(",", ":")).encode("utf-8"))
            + "."
            + _b64url(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
        )
        signature = self._private_key.sign(
            signing_input.encode("ascii"),
            padding.PKCS1v15(),
            hashes.SHA256(),
        )
        return signing_input + "." + _b64url(signature)

    def _access_token(self) -> str:
        if self._token and time_module.time() < self._token_expiry - 60:
            return self._token
        assertion = self._build_assertion()
        try:
            resp = self._http.post(
                self._token_uri,
                data={
                    "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                    "assertion": assertion,
                },
                timeout=30,
            )
        except requests.RequestException as exc:
            raise GoogleSheetsError(f"Нет связи с OAuth2 Google: {exc}") from exc
        if resp.status_code != 200:
            detail = self._error_message(resp)
            raise GoogleSheetsError(f"Google OAuth2 не выдал токен ({resp.status_code}): {detail}")
        try:
            payload = resp.json()
            token = payload["access_token"]
            expires_in = int(payload.get("expires_in", 3600))
        except (ValueError, KeyError, TypeError) as exc:
            raise GoogleSheetsError("Google OAuth2 вернул неожиданный ответ.") from exc
        self._token = token
        self._token_expiry = time_module.time() + expires_in
        return token

    @staticmethod
    def _error_message(resp) -> str:
        try:
            payload = resp.json()
        except ValueError:
            return (resp.text or "").strip()[:300] or "без описания"
        if isinstance(payload, dict):
            err = payload.get("error")
            if isinstance(err, dict):
                return str(err.get("message") or err)
            if isinstance(err, str):
                desc = payload.get("error_description")
                return f"{err}: {desc}" if desc else err
            if payload.get("message"):
                return str(payload["message"])
        return str(payload)[:300]

    # ---------- HTTP-запросы ----------

    def _request(
        self,
        method: str,
        url: str,
        params: dict | list[tuple[str, str]] | None = None,
        json_body: dict | None = None,
        auth_retry: bool = True,
    ) -> dict:
        last_error: Exception | None = None
        for attempt in range(4):
            token = self._access_token()
            headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
            try:
                resp = self._http.request(
                    method, url, headers=headers, params=params, json=json_body, timeout=30
                )
            except requests.RequestException as exc:
                last_error = exc
                if attempt < 3:
                    time_module.sleep(0.5 * (2 ** attempt))
                    continue
                raise GoogleSheetsError(f"Нет связи с Google Sheets: {exc}") from exc

            if resp.status_code == 401 and auth_retry:
                self._token = None
                self._token_expiry = 0.0
                return self._request(method, url, params=params, json_body=json_body, auth_retry=False)

            if resp.status_code in (429, 500, 502, 503, 504) and attempt < 3:
                log.warning("Google Sheets временно недоступен (%s), повтор %s/3", resp.status_code, attempt + 1)
                time_module.sleep(0.5 * (2 ** attempt))
                continue

            if not (200 <= resp.status_code < 300):
                detail = self._error_message(resp)
                hint = ""
                if resp.status_code in (403, 404) and self.service_account_email:
                    hint = (
                        f" Проверьте, что таблица «{self.spreadsheet_id}» доступна "
                        f"для {self.service_account_email} с правом редактирования."
                    )
                raise GoogleSheetsError(f"Google Sheets API ({resp.status_code}): {detail}.{hint}")

            if not getattr(resp, "content", b""):
                return {}
            try:
                return resp.json()
            except ValueError as exc:
                raise GoogleSheetsError("Google Sheets вернул некорректный JSON.") from exc

        raise GoogleSheetsError(f"Не удалось выполнить запрос к Google Sheets: {last_error}")

    # ---------- операции с таблицей ----------

    def _values_url(self, range_: str | None = None, suffix: str = "") -> str:
        base = f"{self.api_base}/{self.spreadsheet_id}/values"
        if range_ is None:
            return base + suffix
        return f"{base}/{_quote_range(range_)}{suffix}"

    def get_values(self, range_: str) -> list[list[str]]:
        data = self._request(
            "GET",
            self._values_url(range_),
            params={"valueRenderOption": "FORMATTED_VALUE"},
        )
        values = data.get("values") or []
        return [[("" if c is None else str(c)) for c in row] for row in values]

    def batch_get(self, ranges: list[str]) -> list[list[list[str]]]:
        if not ranges:
            return []
        params: list[tuple[str, str]] = [("valueRenderOption", "FORMATTED_VALUE")]
        params.extend(("ranges", r) for r in ranges)
        data = self._request(
            "GET",
            self._values_url(suffix=":batchGet"),
            params=params,
        )
        value_ranges = data.get("valueRanges") or []
        result: list[list[list[str]]] = []
        for index in range(len(ranges)):
            vr = value_ranges[index] if index < len(value_ranges) else {}
            rows = vr.get("values") or []
            result.append([[("" if c is None else str(c)) for c in row] for row in rows])
        return result

    def update_values(self, range_: str, values: list[list[str]]) -> dict:
        return self._request(
            "PUT",
            self._values_url(range_),
            params={"valueInputOption": "RAW", "includeValuesInResponse": "false"},
            json_body={"values": values},
        )

    def append_values(self, range_: str, values: list[list[str]]) -> dict:
        return self._request(
            "POST",
            self._values_url(range_, suffix=":append"),
            params={"valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"},
            json_body={"values": values},
        )

    def clear_values(self, range_: str) -> dict:
        return self._request(
            "POST",
            self._values_url(range_, suffix=":clear"),
            json_body={},
        )

    def get_sheet_titles(self) -> list[str]:
        data = self._request(
            "GET",
            f"{self.api_base}/{self.spreadsheet_id}",
            params={"fields": "sheets.properties.title"},
        )
        return [
            str(sheet.get("properties", {}).get("title") or "")
            for sheet in data.get("sheets", [])
        ]

    def add_sheet(self, title: str) -> None:
        self._request(
            "POST",
            f"{self.api_base}/{self.spreadsheet_id}:batchUpdate",
            json_body={"requests": [{"addSheet": {"properties": {"title": title}}}]},
        )

    def ensure_schema(self, headers_by_sheet: dict[str, list[str]]) -> None:
        """Создаёт недостающие листы и шапки. Не трогает существующие данные."""
        existing = set(self.get_sheet_titles())
        for title, headers in headers_by_sheet.items():
            if title not in existing:
                self.add_sheet(title)
                log.info("Создан лист «%s»", title)
            header_range = a1(title, f"A1:{col_letter(len(headers))}1")
            current = self.get_values(header_range)
            header_row = current[0] if current else []
            if not any(str(c).strip() for c in header_row):
                self.update_values(header_range, [headers])
                log.info("Записана шапка листа «%s»", title)
            else:
                current_norm = [str(c).strip().lower().replace("_", " ") for c in header_row]
                expected_norm = [str(c).strip().lower().replace("_", " ") for c in headers]
                if current_norm[: len(headers)] != expected_norm:
                    log.warning(
                        "Шапка листа «%s» отличается от ожидаемой. Бот пишет данные по фиксированному "
                        "порядку колонок — не переставляйте колонки. Ожидается: %s",
                        title,
                        ", ".join(headers),
                    )
