"""Automatic Telegram API app registration on my.telegram.org.

The user signs in with the Telegram account's phone number; Telegram delivers
the confirmation code inside its own apps, not by SMS.  Once signed in, this
service reuses an app that already exists on the account or creates a generated
one, then stores the resulting ``api_id``/``api_hash`` keyed by the phone
number.  Later requests for the same phone return the saved pair without
contacting Telegram again.

The generated app title/short name/description are internal bookkeeping only:
they are saved in SQLite but never returned to the browser.
"""

from __future__ import annotations

import asyncio
import html as html_module
import re
import secrets
import time
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx
import structlog

from app.channel_tool.service import ToolError, mask_phone, normalize_phone

logger = structlog.get_logger(__name__)

BASE_URL = "https://my.telegram.org"
_PENDING_TTL = 600.0
_MAX_PENDING = 24
_RETRYABLE_ERRORS = frozenset(
    {"TELEGRAM_APP_CODE_INVALID", "TELEGRAM_APP_NETWORK"}
)
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36"
)
_BASE_HEADERS = {
    "User-Agent": _USER_AGENT,
    "Accept-Language": "en-US,en;q=0.9",
}
_PAGE_HEADERS = {
    **_BASE_HEADERS,
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/avif,image/webp,image/apng,*/*;q=0.8"
    ),
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "same-origin",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
}
_AJAX_HEADERS = {
    **_BASE_HEADERS,
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
    "Origin": BASE_URL,
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-origin",
    "X-Requested-With": "fetch",
}
_ID_PATTERN = re.compile(r"\b(\d{4,12})\b")
_HASH_PATTERN = re.compile(r"\b([0-9a-fA-F]{32})\b")
_SPAN_PATTERN = re.compile(
    r'<span[^>]*class=["\'][^"\']*uneditable-input[^"\']*["\'][^>]*>'
    r"(.*?)</span>",
    re.S | re.I,
)


@dataclass
class _PendingLogin:
    client: httpx.AsyncClient
    phone: str
    random_hash: str
    created_at: float
    phase: str = "code_sent"
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


def parse_form_hash(html: str) -> str | None:
    """Extract the hidden ``hash`` form token from an apps page."""
    for pattern in (
        r'<input[^>]*\bname=["\']hash["\'][^>]*\bvalue=["\']([^"\']+)["\']',
        r'<input[^>]*\bvalue=["\']([^"\']+)["\'][^>]*\bname=["\']hash["\']',
    ):
        match = re.search(pattern, html, re.I)
        if match:
            return html_module.unescape(match.group(1))
    match = re.search(
        r'["\']hash["\']\s*[:=]\s*["\']([A-Za-z0-9_-]{8,})["\']', html
    )
    return match.group(1) if match else None


def _label_markers(field: str) -> tuple[str, ...]:
    return tuple(
        f"{attr}={quote}{field}{quote}"
        for attr in ("for", "id", "name")
        for quote in ('"', "'", "")
    )


def _find_near(
    html: str, markers: tuple[str, ...], pattern: re.Pattern[str], window: int
) -> str | None:
    lower = html.lower()
    for marker in markers:
        needle = marker.lower()
        start = 0
        while True:
            index = lower.find(needle, start)
            if index < 0:
                break
            match = pattern.search(html[index : index + window])
            if match:
                return match.group(1)
            start = index + len(needle)
    return None


def _find_hash_near(
    html: str,
    markers: tuple[str, ...],
    window: int,
    exclude: str,
) -> str | None:
    lower = html.lower()
    for marker in markers:
        needle = marker.lower()
        start = 0
        while True:
            index = lower.find(needle, start)
            if index < 0:
                break
            for match in _HASH_PATTERN.finditer(html[index : index + window]):
                value = match.group(1).lower()
                # The form's CSRF ``hash`` is also 32 hex characters; never
                # mistake it for the API hash when the real value is masked.
                if value != exclude:
                    return value
            start = index + len(needle)
    return None


def _data_value_credentials(
    html: str, form_hash: str
) -> tuple[int, str] | None:
    """Fallback for the masked hash: current pages keep it in ``data-value``."""
    values: list[tuple[str, str, int]] = []
    for match in re.finditer(r'data-value=["\']([^"\']*)["\']', html, re.I):
        raw = html_module.unescape(match.group(1)).strip()
        if re.fullmatch(r"[0-9a-fA-F]{32}", raw):
            if raw.lower() != form_hash:
                values.append(("hash", raw.lower(), match.start()))
        elif re.fullmatch(r"\d{4,12}", raw):
            values.append(("id", raw, match.start()))
    hashes = [item for item in values if item[0] == "hash"]
    ids = [item for item in values if item[0] == "id"]
    if not hashes or not ids:
        return None
    if len(hashes) == 1:
        api_hash = hashes[0][1]
        closest_id = min(ids, key=lambda item: abs(item[2] - hashes[0][2]))
        return int(closest_id[1]), api_hash
    best: tuple[int, int, str] | None = None
    for hash_item in hashes:
        for id_item in ids:
            distance = abs(hash_item[2] - id_item[2])
            if best is None or distance < best[0]:
                best = (distance, int(id_item[1]), hash_item[1])
    if best is not None and best[0] < 3000:
        return best[1], best[2]
    return None


def parse_api_credentials(html: str) -> tuple[int, str] | None:
    """Read api_id/api_hash from the my.telegram.org apps page.

    Several layouts have shipped over time, so check the old uneditable spans,
    then the current ``for="app_id"`` labels, and finally JSON-ish page data.
    """
    span_values = []
    for block in _SPAN_PATTERN.findall(html):
        text = html_module.unescape(re.sub(r"<[^>]+>", "", block)).strip()
        span_values.append(text)
    span_id = next(
        (value for value in span_values if re.fullmatch(r"\d{4,12}", value)),
        None,
    )
    span_hash = next(
        (value for value in span_values if re.fullmatch(r"[0-9a-fA-F]{32}", value)),
        None,
    )
    if span_id and span_hash:
        return int(span_id), span_hash.lower()

    form_hash = (parse_form_hash(html) or "").lower()
    api_id = _find_near(
        html,
        _label_markers("app_id") + _label_markers("api_id"),
        _ID_PATTERN,
        700,
    )
    api_hash = _find_hash_near(
        html,
        _label_markers("app_hash") + _label_markers("api_hash"),
        700,
        form_hash,
    )
    if not api_id or not api_hash:
        data_values = _data_value_credentials(html, form_hash)
        if data_values is not None:
            return data_values
        api_id = api_id or _find_near(html, ("api_id", "app_id"), _ID_PATTERN, 1200)
        api_hash = api_hash or _find_hash_near(
            html, ("api_hash", "app_hash"), 1200, form_hash
        )
    if api_id and api_hash:
        return int(api_id), api_hash.lower()
    return None


def _public_site_url(value: str) -> str:
    text = (value or "").strip()
    try:
        parsed = urlsplit(text)
    except ValueError:
        return ""
    host = (parsed.hostname or "").strip(".")
    if parsed.scheme != "https" or not host or "." not in host:
        return ""
    if re.fullmatch(r"[\d.]+", host) or host == "localhost":
        return ""
    return text


def generate_app_info(public_url: str = "") -> dict[str, str]:
    """Build registration fields that satisfy my.telegram.org validation."""
    suffix = secrets.token_hex(4)
    site_url = _public_site_url(public_url)
    return {
        "app_title": f"adstg {suffix}",
        "app_shortname": f"adstg{suffix}",
        "app_url": site_url,
        "app_platform": "desktop",
        "app_desc": "adstg",
    }


def _json_body(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return None


def _error_text(response: httpx.Response, data: Any) -> str:
    if isinstance(data, dict):
        for key in ("error", "text", "message"):
            value = data.get(key)
            if value:
                return str(value)
    if isinstance(data, str):
        return data
    text = re.sub(r"<script.*?</script>", " ", response.text, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = " ".join(html_module.unescape(text).split())
    return text[:300]


def _is_login_page(response: httpx.Response) -> bool:
    path = response.url.path.rstrip("/")
    return path == "/auth" or 'id="my_send_form"' in response.text


class TelegramAppService:
    """Log in to my.telegram.org and obtain per-phone API credentials."""

    def __init__(
        self,
        settings: Any,
        store: Any,
        *,
        base_url: str = BASE_URL,
        transport: httpx.AsyncBaseTransport | None = None,
        settle_delay: float = 0.8,
    ) -> None:
        self._settings = settings
        self._store = store
        self._base_url = base_url.rstrip("/")
        self._transport = transport
        self._settle_delay = settle_delay
        self._pending: dict[str, _PendingLogin] = {}

    async def close(self) -> None:
        pending = list(self._pending.values())
        self._pending.clear()
        for item in pending:
            with suppress(Exception):
                await item.client.aclose()

    async def cancel(self, attempt_id: str) -> bool:
        pending = self._pending.pop(attempt_id, None)
        if pending is None:
            return False
        async with pending.lock:
            with suppress(Exception):
                await pending.client.aclose()
        return True

    async def status(self, attempt_id: str) -> dict[str, Any] | None:
        pending = self._pending.get(attempt_id)
        if pending is None:
            return None
        return {
            "phase": pending.phase,
            "phone_masked": mask_phone(pending.phone),
        }

    def _proxy(self) -> str | None:
        if self._transport is not None:
            return None
        for attr in ("telegram_app_proxy", "telegram_proxy"):
            value = str(getattr(self._settings, attr, "") or "").strip()
            if value:
                return value
        return None

    def _new_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=httpx.Timeout(30.0),
            proxy=self._proxy(),
            transport=self._transport,
            follow_redirects=True,
            headers=_BASE_HEADERS,
        )

    async def _prune(self) -> None:
        now = time.monotonic()
        for attempt_id, pending in list(self._pending.items()):
            if pending.lock.locked():
                continue
            if now - pending.created_at <= _PENDING_TTL:
                continue
            self._pending.pop(attempt_id, None)
            with suppress(Exception):
                await pending.client.aclose()

    async def _lookup(self, phone: str) -> dict[str, Any] | None:
        if self._store is None:
            raise ToolError(
                "TELEGRAM_APP_STORE_UNAVAILABLE",
                "本机数据库尚未初始化，无法保存或读取 API 凭据",
                status=503,
            )
        record = await self._store.get_telegram_api_app(phone)
        if record is not None and record.get("api_id") and record.get("api_hash"):
            return record
        # Accounts added through the normal login flow already keep their own
        # api_id/api_hash; reuse those instead of creating a second app.
        return await self._store.get_account_by_phone(phone)

    async def start(self, phone: str) -> dict[str, Any]:
        """Return a saved app for this phone, or send a Telegram login code."""
        clean_phone = normalize_phone(phone)
        existing = await self._lookup(clean_phone)
        if existing is not None and existing.get("api_id") and existing.get("api_hash"):
            return {
                "status": "existing",
                "api_id": int(existing["api_id"]),
                "api_hash": str(existing["api_hash"]),
                "phone_masked": mask_phone(clean_phone),
            }

        await self._prune()
        client = self._new_client()
        try:
            await client.get(
                f"{self._base_url}/auth",
                headers={**_PAGE_HEADERS, "Referer": f"{self._base_url}/"},
            )
            response = await client.post(
                f"{self._base_url}/auth/send_password",
                data={"phone": clean_phone},
                headers={**_AJAX_HEADERS, "Referer": f"{self._base_url}/auth"},
            )
        except httpx.HTTPError as exc:
            await client.aclose()
            logger.warning(
                "telegram_app_send_code_failed",
                error_type=type(exc).__name__,
            )
            raise ToolError(
                "TELEGRAM_APP_NETWORK",
                "无法连接 my.telegram.org，请检查服务器网络或代理后重试",
                status=502,
            ) from None

        data = _json_body(response)
        random_hash = ""
        if isinstance(data, dict):
            random_hash = str(data.get("random_hash") or "").strip()
        if not random_hash:
            await client.aclose()
            message = _error_text(response, data)
            lowered = message.lower()
            if "too many" in lowered or "flood" in lowered:
                raise ToolError(
                    "TELEGRAM_APP_FLOOD",
                    "验证码发送过于频繁，请稍后再试",
                    status=429,
                )
            if "banned" in lowered:
                raise ToolError(
                    "TELEGRAM_APP_PHONE_BLOCKED",
                    "该手机号被 Telegram 限制登录，无法注册 API 应用",
                    status=403,
                )
            raise ToolError(
                "TELEGRAM_APP_SEND_FAILED",
                f"发送 Telegram 验证码失败：{message or '未知错误'}",
                status=502,
            )

        for attempt_id, pending in list(self._pending.items()):
            if pending.phone == clean_phone and not pending.lock.locked():
                self._pending.pop(attempt_id, None)
                with suppress(Exception):
                    await pending.client.aclose()

        attempt_id = secrets.token_urlsafe(18)
        self._pending[attempt_id] = _PendingLogin(
            client=client,
            phone=clean_phone,
            random_hash=random_hash,
            created_at=time.monotonic(),
        )
        while len(self._pending) > _MAX_PENDING:
            oldest = min(
                self._pending,
                key=lambda key: self._pending[key].created_at,
            )
            stale = self._pending.pop(oldest)
            with suppress(Exception):
                await stale.client.aclose()
        return {
            "status": "code_sent",
            "attempt_id": attempt_id,
            "phone_masked": mask_phone(clean_phone),
        }

    async def verify(self, attempt_id: str, code: str) -> dict[str, Any]:
        """Submit the Telegram code, then reuse or create an API app."""
        await self._prune()
        pending = self._pending.get(attempt_id)
        if pending is None:
            raise ToolError(
                "TELEGRAM_APP_EXPIRED",
                "验证已过期，请重新获取验证码",
                status=409,
            )

        async with pending.lock:
            if self._pending.get(attempt_id) is not pending:
                raise ToolError(
                    "TELEGRAM_APP_EXPIRED",
                    "验证已过期，请重新获取验证码",
                    status=409,
                )
            pending.phase = "logging_in"
            try:
                api_id, api_hash, reused, app_info = await self._login_and_create(
                    pending, code.strip()
                )
            except ToolError as exc:
                if exc.code not in _RETRYABLE_ERRORS:
                    self._pending.pop(attempt_id, None)
                    with suppress(Exception):
                        await pending.client.aclose()
                raise

            pending.phase = "saving"
            saved = True
            try:
                if self._store is None:
                    saved = False
                else:
                    await self._store.upsert_telegram_api_app(
                        phone_number=pending.phone,
                        api_id=api_id,
                        api_hash=api_hash,
                        **app_info,
                    )
            except Exception as exc:  # noqa: BLE001 - credentials still usable
                saved = False
                logger.error(
                    "telegram_app_save_failed",
                    error_type=type(exc).__name__,
                )

            pending.phase = "done"
            self._pending.pop(attempt_id, None)
            with suppress(Exception):
                await pending.client.aclose()
            logger.info(
                "telegram_app_credentials_ready",
                reused=reused,
                saved=saved,
            )
            return {
                "status": "registered",
                "api_id": api_id,
                "api_hash": api_hash,
                "reused": reused,
                "saved": saved,
                "phone_masked": mask_phone(pending.phone),
            }

    async def _login_and_create(
        self, pending: _PendingLogin, code: str
    ) -> tuple[int, str, bool, dict[str, str]]:
        try:
            response = await pending.client.post(
                f"{self._base_url}/auth/login",
                data={
                    "phone": pending.phone,
                    "random_hash": pending.random_hash,
                    "password": code,
                    "remember": "0",
                },
                headers={**_AJAX_HEADERS, "Referer": f"{self._base_url}/auth"},
            )
        except httpx.HTTPError as exc:
            logger.warning(
                "telegram_app_login_network_failed",
                error_type=type(exc).__name__,
            )
            raise ToolError(
                "TELEGRAM_APP_NETWORK",
                "连接 my.telegram.org 失败，请稍后重试",
                status=502,
            ) from None

        body = response.text.strip()
        lowered = body.lower()
        if "too many" in lowered or "flood" in lowered:
            raise ToolError(
                "TELEGRAM_APP_FLOOD",
                "尝试次数过多，请稍后再试",
                status=429,
            )
        if "invalid" in lowered or "expired" in lowered:
            raise ToolError(
                "TELEGRAM_APP_CODE_INVALID",
                "验证码不正确或已过期，请重新输入",
                status=400,
            )

        data = _json_body(response)
        logged_in = data is True or bool(pending.client.cookies.get("stel_token"))
        if not logged_in:
            message = _error_text(response, data)
            raise ToolError(
                "TELEGRAM_APP_LOGIN_FAILED",
                f"登录 my.telegram.org 失败：{message or '未知错误'}",
                status=502,
            )

        return await self._reuse_or_create_app(pending.client)

    async def _get_page(self, client: httpx.AsyncClient, path: str) -> httpx.Response:
        try:
            response = await client.get(
                f"{self._base_url}{path}",
                headers={**_PAGE_HEADERS, "Referer": f"{self._base_url}/"},
            )
        except httpx.HTTPError as exc:
            logger.warning(
                "telegram_app_page_failed",
                path=path,
                error_type=type(exc).__name__,
            )
            raise ToolError(
                "TELEGRAM_APP_NETWORK",
                "读取 my.telegram.org 页面失败，请稍后重试",
                status=502,
            ) from None
        if _is_login_page(response):
            raise ToolError(
                "TELEGRAM_APP_LOGIN_FAILED",
                "my.telegram.org 登录未生效，请重新获取验证码",
                status=409,
            )
        return response

    async def _reuse_or_create_app(
        self, client: httpx.AsyncClient
    ) -> tuple[int, str, bool, dict[str, str]]:
        apps_page = await self._get_page(client, "/apps")
        credentials = parse_api_credentials(apps_page.text)
        if credentials is not None:
            return credentials[0], credentials[1], True, {}

        form_hash = parse_form_hash(apps_page.text)
        if not form_hash:
            new_page = await self._get_page(client, "/apps/new")
            credentials = parse_api_credentials(new_page.text)
            if credentials is not None:
                return credentials[0], credentials[1], True, {}
            form_hash = parse_form_hash(new_page.text)
        if not form_hash:
            raise ToolError(
                "TELEGRAM_APP_FORM_UNAVAILABLE",
                "无法打开 my.telegram.org 的应用注册表单，请稍后重试",
                status=502,
            )

        app_info = generate_app_info(
            str(getattr(self._settings, "channel_tool_public_url", "") or "")
        )
        try:
            response = await client.post(
                f"{self._base_url}/apps/create",
                data={"hash": form_hash, **app_info},
                headers={**_AJAX_HEADERS, "Referer": f"{self._base_url}/apps"},
            )
        except httpx.HTTPError as exc:
            logger.warning(
                "telegram_app_create_network_failed",
                error_type=type(exc).__name__,
            )
            raise ToolError(
                "TELEGRAM_APP_NETWORK",
                "提交应用注册请求失败，请稍后重试",
                status=502,
            ) from None

        credentials = parse_api_credentials(response.text)
        if credentials is not None:
            return credentials[0], credentials[1], False, app_info

        data = _json_body(response)
        error = ""
        if isinstance(data, dict):
            error = str(data.get("error") or data.get("text") or "").strip()
        if response.text.strip().lower() in {"error", "false"}:
            error = error or response.text.strip()
        if response.status_code >= 400 or error:
            logger.warning(
                "telegram_app_create_rejected",
                status=response.status_code,
                error=error[:200],
            )
            raise ToolError(
                "TELEGRAM_APP_CREATE_FAILED",
                "Telegram 拒绝了应用注册请求，可能是服务器 IP 被限制；"
                "请稍后重试，或手动在 my.telegram.org 创建应用",
                status=502,
            )

        for _ in range(4):
            if self._settle_delay:
                await asyncio.sleep(self._settle_delay)
            apps_page = await self._get_page(client, "/apps")
            credentials = parse_api_credentials(apps_page.text)
            if credentials is not None:
                return credentials[0], credentials[1], False, app_info
        raise ToolError(
            "TELEGRAM_APP_CREDENTIALS_MISSING",
            "应用注册已提交，但未能读取 API 凭据；请稍后重新尝试",
            status=502,
        )

