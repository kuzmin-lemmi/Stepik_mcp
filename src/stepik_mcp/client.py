"""Минимальный клиент Stepik API.

Чтение идёт через GET. Пишущие методы (post, put, upload) вызывает только
publish.py после проверки списка разрешённых курсов и плана публикации.
"""

import base64
import http.client
import json
import os
import re
import threading
import time
import uuid
import urllib.error
import urllib.parse
import urllib.request

BASE_URL = os.environ.get("STEPIK_BASE_URL", "https://stepik.org").rstrip("/")
TIMEOUT = int(os.environ.get("STEPIK_TIMEOUT", "15"))
WRITE_TIMEOUT = int(os.environ.get("STEPIK_WRITE_TIMEOUT", str(max(TIMEOUT, 30))))
RETRIES = max(1, int(os.environ.get("STEPIK_RETRIES", "3")))
RETRY_BACKOFF = float(os.environ.get("STEPIK_RETRY_BACKOFF", "0.5"))
RETRYABLE_STATUSES = {429, 500, 502, 503, 504}
TRANSIENT_ERRORS = (TimeoutError, urllib.error.URLError, http.client.HTTPException, OSError)

# Ограничение на число id в одном запросе: Stepik отбивает слишком длинный заголовок.
IDS_CHUNK = 20


class StepikError(Exception):
    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


class StepikClient:
    """Минимальный клиент Stepik API."""

    def __init__(self, client_id, client_secret, base_url=BASE_URL):
        self.client_id = client_id
        self.client_secret = client_secret
        self.base_url = base_url
        self._token = None
        self._expires_at = 0.0
        self._token_lock = threading.Lock()

    # -- авторизация -------------------------------------------------------

    def _fetch_token(self):
        creds = f"{self.client_id}:{self.client_secret}".encode()
        req = urllib.request.Request(
            f"{self.base_url}/oauth2/token/",
            data=b"grant_type=client_credentials",
            headers={
                "Authorization": "Basic " + base64.b64encode(creds).decode(),
                "Content-Type": "application/x-www-form-urlencoded",
            },
            method="POST",
        )
        payload = None
        for attempt in range(1, RETRIES + 1):
            try:
                with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                    payload = json.loads(resp.read().decode())
                break
            except urllib.error.HTTPError as exc:
                if exc.code in RETRYABLE_STATUSES and attempt < RETRIES:
                    time.sleep(RETRY_BACKOFF * attempt)
                    continue
                raise StepikError(
                    f"Stepik отклонил client_credentials ({exc.code}). "
                    "Проверь CLIENT_ID/CLIENT_SECRET и что у приложения "
                    "Client type = Confidential, Grant type = Client credentials.",
                    status=401,
                ) from exc
            except TRANSIENT_ERRORS as exc:
                if attempt < RETRIES:
                    time.sleep(RETRY_BACKOFF * attempt)
                    continue
                reason = getattr(exc, "reason", None) or str(exc) or type(exc).__name__
                raise StepikError(f"Не достучаться до Stepik: {reason}") from exc

        self._token = payload["access_token"]
        # Обновляемся заранее, чтобы не поймать протухший токен на середине обхода.
        self._expires_at = time.time() + int(payload.get("expires_in", 36000)) - 300

    def token(self):
        with self._token_lock:
            if not self._token or time.time() >= self._expires_at:
                self._fetch_token()
            return self._token

    # -- запросы -----------------------------------------------------------

    def get(self, endpoint, **params):
        """Один GET. Возвращает распарсенный JSON целиком (с meta)."""
        query = []
        for key, value in params.items():
            if value is None:
                continue
            if isinstance(value, (list, tuple)):
                query.extend((f"{key}[]", str(item)) for item in value)
            else:
                query.append((key, str(value)))
        url = f"{self.base_url}/api/{endpoint}"
        if query:
            url += "?" + urllib.parse.urlencode(query)

        return self._request(url, endpoint)

    def _request(self, url, endpoint, method="GET", data=None, content_type=None):
        # Повторяем только идемпотентные GET: повтор POST/PUT после таймаута мог бы создать дубль.
        attempts = RETRIES if method == "GET" else 1
        timeout = TIMEOUT if method == "GET" else WRITE_TIMEOUT

        for attempt in range(1, attempts + 1):
            headers = {"Authorization": "Bearer " + self.token()}
            if content_type:
                headers["Content-Type"] = content_type
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    body = resp.read().decode()
                    return json.loads(body) if body else {}
            except urllib.error.HTTPError as exc:
                if method == "GET" and exc.code in RETRYABLE_STATUSES and attempt < attempts:
                    time.sleep(RETRY_BACKOFF * attempt)
                    continue
                if exc.code == 403:
                    raise StepikError(
                        f"403 на {endpoint}. Скорее всего у аккаунта, которому "
                        "принадлежит OAuth-приложение, нет авторских прав на этот курс.",
                        status=403,
                    ) from exc
                detail = ""
                if method != "GET":
                    # Текст ошибки валидации помогает понять, какое поле не понравилось Stepik.
                    detail = ": " + exc.read().decode(errors="replace")[:300]
                status = exc.code if exc.code in (400, 401, 403, 404, 409, 429) else 502
                raise StepikError(f"Stepik вернул {exc.code} на {method} {endpoint}{detail}", status=status) from exc
            except TRANSIENT_ERRORS as exc:
                if attempt < attempts:
                    time.sleep(RETRY_BACKOFF * attempt)
                    continue
                reason = getattr(exc, "reason", None) or str(exc) or type(exc).__name__
                hint = "" if method == "GET" else " (проверь состояние на Stepik перед повтором)"
                raise StepikError(f"Сеть до Stepik ({method} {endpoint}): {reason}{hint}", status=502) from exc

    # -- запись (только через publish.py) -----------------------------------

    def post(self, endpoint, payload):
        data = json.dumps(payload).encode()
        return self._request(f"{self.base_url}/api/{endpoint}", endpoint, "POST", data, "application/json")

    def delete(self, endpoint):
        return self._request(f"{self.base_url}/api/{endpoint}", endpoint, "DELETE")

    def put(self, endpoint, payload):
        data = json.dumps(payload).encode()
        return self._request(f"{self.base_url}/api/{endpoint}", endpoint, "PUT", data, "application/json")

    def upload(self, endpoint, fields, filename, content, mime, method="POST", file_field="file"):
        """multipart/form-data: обычные поля и один файл в поле file_field."""
        boundary = "stepik-" + uuid.uuid4().hex
        parts = []
        for name, value in fields.items():
            parts.append(
                f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
            )
        safe_name = re.sub(r'["\r\n]', "_", filename)
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; filename="{safe_name}"\r\n'
            f"Content-Type: {mime}\r\n\r\n".encode() + content + b"\r\n"
        )
        parts.append(f"--{boundary}--\r\n".encode())
        return self._request(
            f"{self.base_url}/api/{endpoint}", endpoint, method, b"".join(parts),
            f"multipart/form-data; boundary={boundary}",
        )

    def collect(self, endpoint, key=None, max_pages=50, **params):
        """GET с проходом по всем страницам. Возвращает плоский список объектов."""
        key = key or endpoint
        out = []
        page = 1
        while page <= max_pages:
            payload = self.get(endpoint, page=page, **params)
            out.extend(payload.get(key, []))
            if not payload.get("meta", {}).get("has_next"):
                break
            page += 1
        return out

    def by_ids(self, endpoint, ids, key=None):
        """Батч-запрос по списку id. Пагинации в запросах с ids[] нет."""
        key = key or endpoint
        ids = [i for i in ids if i]
        out = []
        for start in range(0, len(ids), IDS_CHUNK):
            chunk = ids[start:start + IDS_CHUNK]
            out.extend(self.get(endpoint, ids=chunk).get(key, []))
        return out


# --------------------------------------------------------------------------
# Общие помощники
# --------------------------------------------------------------------------

def first_value(obj, *names):
    """Return the first non-None field from a dict."""
    if not isinstance(obj, dict):
        return None
    for name in names:
        if name in obj and obj[name] is not None:
            return obj[name]
    return None


def collect_limited(client, endpoint, key=None, max_items=1000, max_pages=50, **params):
    """Paginated GET with a hard item cap so a tool call cannot explode in size."""
    key = key or endpoint
    out = []
    page = 1
    truncated = False
    while page <= max_pages:
        payload = client.get(endpoint, page=page, **params)
        batch = payload.get(key, []) or []
        room = max(max_items - len(out), 0)
        if room <= 0:
            truncated = True
            break
        out.extend(batch[:room])
        if len(batch) > room:
            truncated = True
            break
        meta = payload.get("meta", {}) or {}
        if not meta.get("has_next"):
            break
        page += 1
    if page > max_pages:
        truncated = True
    return out, truncated
