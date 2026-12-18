"""Browser-driven registration of Telegram API apps on my.telegram.org.

Telegram's "Too many attempts" response is difficult to avoid with plain HTTP
form posts, especially from a datacenter address.  This backend drives a real
Chromium instance through the same UI a person uses: enter the phone number,
click Next, type the code received in Telegram, then read an existing app or
fill the create form and click Create.

The browser is kept alive between the two HTTP requests from our web UI so the
login code can be entered.  Pending browsers expire after ten minutes and are
closed when the attempt succeeds, fails, or is cancelled.
"""

from __future__ import annotations

import asyncio
import re
import secrets
import time
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote, urlsplit

import structlog

from app.channel_tool.service import ToolError, mask_phone, normalize_phone
from app.channel_tool.telegram_apps import (
    BASE_URL,
    generate_app_info,
    parse_api_credentials,
)

if TYPE_CHECKING:
    from playwright.async_api import ProxySettings

logger = structlog.get_logger(__name__)

_PENDING_TTL = 600.0
_MAX_PENDING = 3
_RETRYABLE_ERRORS = frozenset(
    {"TELEGRAM_APP_CODE_INVALID", "TELEGRAM_APP_NETWORK"}
)
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36"
)
_APP_CARD_MARKERS = (
    'for="app_id"',
    "for='app_id'",
    'id="app_id"',
    "id='app_id'",
    'for="app_hash"',
    "for='app_hash'",
    'id="app_hash"',
    "id='app_hash'",
    'for="api_id"',
    "for='api_id'",
    'id="api_id"',
    "id='api_id'",
    'for="api_hash"',
    "for='api_hash'",
    'id="api_hash"',
    "id='api_hash'",
)


@dataclass
class _PendingBrowser:
    phone: str
    playwright: Any
    browser: Any
    context: Any
    page: Any
    created_at: float
    phase: str = "code_sent"
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


def _has_app_card(content: str) -> bool:
    lower = content.lower()
    return any(marker in lower for marker in _APP_CARD_MARKERS)


def _map_page_error(
    text: str, *, context: str, fallback: str = ""
) -> ToolError:
    message = " ".join((text or fallback or "").split()).strip()
    lowered = message.lower()
    too_many = "too many" in lowered or "flood" in lowered
    if too_many:
        if context == "create":
            return ToolError(
                "TELEGRAM_APP_CREATE_LIMITED",
                "Telegram 返回「Too many attempts」：应用创建被临时限制，"
                "常见于机房 IP 或短时间内多次尝试。请停止重试并等待 8–24 小时；"
                "同时确认该账号在 my.telegram.org 是否已有应用，"
                "已有则直接使用原有凭据。",
                status=429,
            )
        return ToolError(
            "TELEGRAM_APP_FLOOD",
            "Telegram 返回「Too many attempts」：操作过于频繁，"
            "请停止重试并等待 8–24 小时后只尝试一次。",
            status=429,
        )
    if context == "send":
        return ToolError(
            "TELEGRAM_APP_SEND_FAILED",
            f"发送 Telegram 验证码失败：{message or '页面未进入验证码步骤'}",
            status=502,
        )
    if context == "login":
        if "invalid" in lowered or "expired" in lowered:
            return ToolError(
                "TELEGRAM_APP_CODE_INVALID",
                "验证码不正确或已过期，请重新输入",
                status=400,
            )
        return ToolError(
            "TELEGRAM_APP_LOGIN_FAILED",
            f"登录 my.telegram.org 失败：{message or '登录未完成'}",
            status=502,
        )
    return ToolError(
        "TELEGRAM_APP_CREATE_FAILED",
        f"Telegram 拒绝了应用创建请求：{message or '请求未完成'}。"
        "请确认该账号是否已有应用，或等待后重试。",
        status=502,
    )


class BrowserTelegramAppService:
    """Drive Chromium to register or reuse a my.telegram.org app."""

    def __init__(
        self,
        settings: Any,
        store: Any,
        *,
        base_url: str = BASE_URL,
        headless: bool = True,
    ) -> None:
        self._settings = settings
        self._store = store
        self._base_url = base_url.rstrip("/")
        self._headless = headless
        self._pending: dict[str, _PendingBrowser] = {}
        session_dir = Path(
            str(
                getattr(
                    settings,
                    "channel_tool_session_dir",
                    "data/channel_tool",
                )
            )
        ).expanduser()
        self._diagnostics_dir = session_dir.parent / "diagnostics"
        with suppress(OSError):
            self._diagnostics_dir.mkdir(parents=True, exist_ok=True)

    async def close(self) -> None:
        pending = list(self._pending.values())
        self._pending.clear()
        for item in pending:
            async with item.lock:
                await self._close_browser(item)

    async def _close_browser(self, pending: _PendingBrowser) -> None:
        with suppress(Exception):
            await pending.context.close()
        with suppress(Exception):
            await pending.browser.close()
        with suppress(Exception):
            await pending.playwright.stop()

    async def _prune(self) -> None:
        now = time.monotonic()
        for attempt_id, pending in list(self._pending.items()):
            if pending.lock.locked():
                continue
            if now - pending.created_at <= _PENDING_TTL:
                continue
            self._pending.pop(attempt_id, None)
            async with pending.lock:
                await self._close_browser(pending)

    async def cancel(self, attempt_id: str) -> bool:
        pending = self._pending.pop(attempt_id, None)
        if pending is None:
            return False
        async with pending.lock:
            await self._close_browser(pending)
        return True

    async def status(self, attempt_id: str) -> dict[str, Any] | None:
        pending = self._pending.get(attempt_id)
        if pending is None:
            return None
        return {
            "phase": pending.phase,
            "phone_masked": mask_phone(pending.phone),
        }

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
        return await self._store.get_account_by_phone(phone)

    async def _save(
        self,
        phone: str,
        api_id: int,
        api_hash: str,
        app_info: dict[str, str],
    ) -> bool:
        if self._store is None:
            return False
        try:
            await self._store.upsert_telegram_api_app(
                phone_number=phone,
                api_id=api_id,
                api_hash=api_hash,
                **app_info,
            )
            return True
        except Exception as exc:  # noqa: BLE001 - credentials still usable
            logger.error(
                "telegram_app_save_failed",
                error_type=type(exc).__name__,
            )
            return False

    def _proxy_settings(self) -> ProxySettings | None:
        raw = ""
        for attr in ("telegram_app_proxy", "telegram_proxy"):
            value = str(getattr(self._settings, attr, "") or "").strip()
            if value:
                raw = value
                break
        if not raw:
            return None
        parsed = urlsplit(raw)
        if not parsed.hostname:
            return {"server": raw}
        scheme = parsed.scheme or "http"
        if scheme == "socks5h":
            scheme = "socks5"
        default_port = 1080 if scheme.startswith("socks") else 80
        server = f"{scheme}://{parsed.hostname}:{parsed.port or default_port}"
        settings: ProxySettings = {"server": server}
        if parsed.username:
            settings["username"] = unquote(parsed.username)
        if parsed.password:
            settings["password"] = unquote(parsed.password)
        return settings

    async def _launch(self) -> tuple[Any, Any]:
        try:
            from playwright.async_api import async_playwright
        except ImportError:
            raise ToolError(
                "TELEGRAM_APP_BROWSER_UNAVAILABLE",
                "服务器尚未安装 Playwright 浏览器组件，请联系管理员",
                status=503,
            ) from None
        playwright = await async_playwright().start()
        proxy = self._proxy_settings()
        args = ["--disable-dev-shm-usage"]
        try:
            browser = await playwright.chromium.launch(
                headless=self._headless,
                args=args,
                proxy=proxy,
            )
        except Exception as exc:
            text = str(exc).lower()
            if any(
                marker in text
                for marker in ("sandbox", "operation not permitted", "namespace")
            ):
                # The systemd unit uses NoNewPrivileges/ProtectHome; Chromium's
                # setuid sandbox can be unavailable in that environment.
                try:
                    browser = await playwright.chromium.launch(
                        headless=self._headless,
                        args=[*args, "--no-sandbox"],
                        proxy=proxy,
                    )
                except Exception:
                    with suppress(Exception):
                        await playwright.stop()
                    raise
            else:
                with suppress(Exception):
                    await playwright.stop()
                raise
        return playwright, browser

    async def start(self, phone: str) -> dict[str, Any]:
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
        if len(self._pending) >= _MAX_PENDING:
            raise ToolError(
                "TELEGRAM_APP_BUSY",
                "还有未完成的 Telegram 验证，请先取消或稍后重试",
                status=429,
            )

        playwright = browser = context = page = None
        try:
            playwright, browser = await self._launch()
            context = await browser.new_context(
                user_agent=_USER_AGENT,
                viewport={"width": 1365, "height": 900},
                locale="en-US",
                timezone_id="UTC",
            )
            context.set_default_timeout(30_000)
            context.set_default_navigation_timeout(45_000)
            page = await context.new_page()
            await page.goto(
                f"{self._base_url}/auth",
                wait_until="domcontentloaded",
            )
            await page.wait_for_selector("#my_send_form", timeout=20_000)
            await self._fill_phone(page, clean_phone)
            await page.click("#my_send_form button[type=submit]")
            try:
                await page.wait_for_function(
                    "() => { const el = document.querySelector('#stage_code'); "
                    "return el && !el.classList.contains('my-hide'); }",
                    timeout=25_000,
                )
            except Exception:
                message = await self._alert_text(page, "#my_send_alert")
                if not message:
                    message = await self._alert_text(
                        page, "#phoneField .hint .msg"
                    )
                raise _map_page_error(
                    message, context="send", fallback="页面未进入验证码步骤"
                ) from None
        except ToolError:
            await self._close_partial(playwright, browser, context)
            raise
        except Exception as exc:
            await self._close_partial(playwright, browser, context)
            logger.warning(
                "telegram_app_browser_start_failed",
                error_type=type(exc).__name__,
            )
            raise ToolError(
                "TELEGRAM_APP_BROWSER_FAILED",
                "服务器上的浏览器无法完成 my.telegram.org 登录，请稍后重试",
                status=502,
            ) from None

        attempt_id = secrets.token_urlsafe(18)
        self._pending[attempt_id] = _PendingBrowser(
            phone=clean_phone,
            playwright=playwright,
            browser=browser,
            context=context,
            page=page,
            created_at=time.monotonic(),
        )
        return {
            "status": "code_sent",
            "attempt_id": attempt_id,
            "phone_masked": mask_phone(clean_phone),
        }

    async def _close_partial(
        self, playwright: Any, browser: Any, context: Any
    ) -> None:
        if context is not None:
            with suppress(Exception):
                await context.close()
        if browser is not None:
            with suppress(Exception):
                await browser.close()
        if playwright is not None:
            with suppress(Exception):
                await playwright.stop()

    async def _fill_phone(self, page: Any, phone: str) -> None:
        # Typing the full international number lets the page's own JS select
        # the country, exactly like a user pasting the number.
        await page.fill("#my_login_phone", phone)
        dial = (await page.input_value("#my_login_code")).strip()
        if phone.startswith(dial):
            return
        code = await self._dial_code(page, phone)
        if not code:
            raise ToolError(
                "INVALID_PHONE",
                "无法识别该手机号的国家区号，请检查国际格式",
                status=400,
            )
        await page.fill("#my_login_code", code)
        await page.fill("#my_login_phone", phone[len(code) :])

    async def _dial_code(self, page: Any, phone: str) -> str:
        countries = await page.evaluate(
            "() => (typeof MyCountries !== 'undefined' ? MyCountries : [])"
        )
        digits = phone.lstrip("+")
        for length in range(4, 0, -1):
            dial = "+" + digits[:length]
            if any(item[2] == dial for item in countries):
                return dial
        return ""

    async def _alert_text(self, page: Any, selector: str) -> str:
        try:
            locator = page.locator(selector).first
            if await locator.count() == 0:
                return ""
            return (await locator.inner_text(timeout=1000)).strip()
        except Exception:
            return ""

    async def _select_platform(self, page: Any, value: str) -> None:
        radio = page.locator(
            f'input[name="app_platform"][value="{value}"]'
        )
        if await radio.count() == 0:
            radio = page.locator('input[name="app_platform"]')
        if await radio.count() == 0:
            return
        radio = radio.first
        if await radio.is_checked():
            return
        # The visible chip is a label wrapping a hidden radio input plus an
        # SVG. Click the label as a person does; if the SVG swallows the
        # pointer event, set the radio and fire change directly.
        try:
            label = radio.locator("xpath=ancestor::label[1]")
            if await label.count():
                await label.first.click(timeout=3000)
        except Exception:
            pass
        try:
            if not await radio.is_checked():
                await radio.check(force=True, timeout=3000)
        except Exception:
            pass
        if not await radio.is_checked():
            await radio.evaluate(
                "el => { el.checked = true; "
                "el.dispatchEvent(new Event('change', { bubbles: true })); }"
            )

    async def _click_button(self, page: Any, selector: str) -> None:
        try:
            await page.click(selector, timeout=5000)
        except Exception:
            await page.locator(selector).evaluate("el => el.click()")

    async def verify(self, attempt_id: str, code: str) -> dict[str, Any]:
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
            try:
                if pending.page.is_closed():
                    raise ToolError(
                        "TELEGRAM_APP_EXPIRED",
                        "浏览器验证已关闭，请重新获取验证码",
                        status=409,
                    )
                pending.phase = "logging_in"
                await pending.page.fill("#my_password", code.strip())
                await pending.page.click(
                    "#my_login_form button[type=submit]"
                )
                try:
                    await pending.page.wait_for_function(
                        "() => location.pathname !== '/auth'",
                        timeout=25_000,
                    )
                except Exception:
                    message = await self._alert_text(
                        pending.page, "#my_code_alert"
                    )
                    raise _map_page_error(
                        message, context="login", fallback="登录未完成"
                    ) from None

                pending.phase = "loading_apps"
                await pending.page.goto(
                    f"{self._base_url}/apps",
                    wait_until="domcontentloaded",
                )
                if "/auth" in pending.page.url:
                    raise ToolError(
                        "TELEGRAM_APP_LOGIN_FAILED",
                        "my.telegram.org 登录未生效，请重新获取验证码",
                        status=409,
                    )
                api_id, api_hash, reused, app_info = (
                    await self._read_or_create_app(pending)
                )
                pending.phase = "saving"
            except ToolError as exc:
                if exc.code not in _RETRYABLE_ERRORS:
                    self._pending.pop(attempt_id, None)
                    await self._close_browser(pending)
                raise
            except Exception as exc:
                logger.warning(
                    "telegram_app_browser_verify_failed",
                    error_type=type(exc).__name__,
                )
                await self._log_page_diagnostics(
                    pending.page, "browser_exception"
                )
                self._pending.pop(attempt_id, None)
                await self._close_browser(pending)
                raise ToolError(
                    "TELEGRAM_APP_BROWSER_FAILED",
                    "服务器浏览器操作 my.telegram.org 时出错，"
                    "请重新获取验证码后重试；如果反复出现请查看日志",
                    status=502,
                ) from None

            saved = await self._save(pending.phone, api_id, api_hash, app_info)
            pending.phase = "done"
            self._pending.pop(attempt_id, None)
            await self._close_browser(pending)
            logger.info(
                "telegram_app_credentials_ready",
                reused=reused,
                saved=saved,
                browser=True,
            )
            return {
                "status": "registered",
                "api_id": api_id,
                "api_hash": api_hash,
                "reused": reused,
                "saved": saved,
                "phone_masked": mask_phone(pending.phone),
            }

    async def _extract_credentials(self, page: Any) -> tuple[int, str] | None:
        try:
            content = await page.content()
        except Exception:
            content = ""
        credentials = parse_api_credentials(content)
        if credentials is not None:
            return credentials

        selectors = (
            ("[for='app_id'] + div span strong", "[for='app_hash'] + div span"),
            ("[for='app_id'] + div span", "[for='app_hash'] + div span"),
            ("[for='api_id'] + div span", "[for='api_hash'] + div span"),
        )
        for id_selector, hash_selector in selectors:
            try:
                id_text = (
                    await page.locator(id_selector).first.inner_text(timeout=1000)
                ).strip()
                hash_locator = page.locator(hash_selector).first
                hash_text = (
                    await hash_locator.inner_text(timeout=1000)
                ).strip()
                if not re.fullmatch(r"[0-9a-fA-F]{32}", hash_text):
                    hash_text = (
                        await hash_locator.get_attribute("data-value") or ""
                    ).strip()
                if not re.fullmatch(r"[0-9a-fA-F]{32}", hash_text):
                    spoiler = hash_locator.locator("[data-value]")
                    if await spoiler.count():
                        hash_text = (
                            await spoiler.first.get_attribute("data-value") or ""
                        ).strip()
                if re.fullmatch(r"\d{4,12}", id_text) and re.fullmatch(
                    r"[0-9a-fA-F]{32}", hash_text
                ):
                    return int(id_text), hash_text.lower()
            except Exception:
                continue

        api_id: int | None = None
        api_hash: str | None = None
        try:
            text = await page.inner_text("body", timeout=3000)
        except Exception:
            text = ""
        id_match = re.search(
            r"(?:app\s+)?api[_ ]?id\s*:?\s*(\d{4,12})", text, re.I
        )
        if id_match:
            api_id = int(id_match.group(1))
        hash_match = re.search(
            r"(?:app\s+)?api[_ ]?hash\s*:?\s*([0-9a-fA-F]{32})",
            text,
            re.I,
        )
        if hash_match:
            api_hash = hash_match.group(1).lower()

        try:
            inputs = await page.eval_on_selector_all(
                "input",
                "els => els.map(e => ({name: e.name || e.id || '', "
                "value: e.value || ''}))",
            )
        except Exception:
            inputs = []
        for item in inputs:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").lower()
            value = str(item.get("value") or "").strip()
            if name in {"hash", "csrf", "csrf_token"}:
                continue
            if "hash" in name and re.fullmatch(r"[0-9a-fA-F]{32}", value):
                api_hash = api_hash or value.lower()
            if (
                ("api" in name or "app" in name)
                and name.endswith("id")
                and re.fullmatch(r"\d{4,12}", value)
            ):
                api_id = api_id or int(value)

        try:
            data_values = await page.eval_on_selector_all(
                "[data-value]",
                "els => els.map(e => e.getAttribute('data-value') || '')",
            )
        except Exception:
            data_values = []
        hashes = {
            str(value).strip().lower()
            for value in data_values
            if re.fullmatch(r"[0-9a-fA-F]{32}", str(value).strip())
        }
        ids = {
            str(value).strip()
            for value in data_values
            if re.fullmatch(r"\d{4,12}", str(value).strip())
        }
        if api_hash is None and len(hashes) == 1:
            api_hash = next(iter(hashes))
        if api_id is None and len(ids) == 1:
            api_id = int(next(iter(ids)))

        if api_id and api_hash:
            return api_id, api_hash

        for frame in page.frames:
            if frame is page.main_frame:
                continue
            try:
                frame_credentials = parse_api_credentials(
                    await frame.content()
                )
            except Exception:
                continue
            if frame_credentials is not None:
                return frame_credentials
        return None

    async def _read_credentials(self, page: Any) -> tuple[int, str] | None:
        credentials = await self._extract_credentials(page)
        if credentials is not None:
            return credentials
        # Click the api_hash reveal control if the value is still masked.
        try:
            buttons = page.locator("[data-reveal]")
            count = min(await buttons.count(), 20)
            clicked = 0
            for index in range(count):
                button = buttons.nth(index)
                target = str(
                    await button.get_attribute("data-reveal") or ""
                ).lower()
                if "hash" not in target and "api" not in target:
                    continue
                try:
                    await button.click(force=True, timeout=1000)
                    clicked += 1
                except Exception:
                    try:
                        await button.evaluate("el => el.click()")
                        clicked += 1
                    except Exception:
                        continue
            if clicked:
                await page.wait_for_timeout(400)
        except Exception:
            pass
        return await self._extract_credentials(page)

    async def _log_page_diagnostics(self, page: Any, reason: str) -> None:
        try:
            content = await page.content()
        except Exception:
            return
        text = ""
        try:
            text = await page.inner_text("body", timeout=2000)
        except Exception:
            pass
        snippet = re.sub(r"[0-9a-fA-F]{16,}", "<hex>", content)
        snippet = re.sub(r"\d{4,}", "<num>", snippet)
        snippet = re.sub(r"[\w.+-]+@[\w.-]+", "<email>", snippet)
        snippet = " ".join(snippet.split())[:5000]
        lower = content.lower()
        logger.warning(
            "telegram_app_page_diagnostics",
            reason=reason,
            url=getattr(page, "url", ""),
            length=len(content),
            has_api_id="api_id" in lower or "api id" in lower,
            has_api_hash="api_hash" in lower or "api hash" in lower,
            data_value_count=lower.count("data-value"),
            spoiler_count=lower.count("spoiler"),
            text_length=len(text),
        )
        logger.warning("telegram_app_page_snippet", snippet=snippet)
        try:
            path = (
                self._diagnostics_dir
                / f"telegram-app-{int(time.time())}.png"
            )
            await page.screenshot(path=str(path), full_page=True)
            logger.warning("telegram_app_page_screenshot", path=str(path))
        except Exception as exc:
            logger.warning(
                "telegram_app_page_screenshot_failed",
                error_type=type(exc).__name__,
            )

    async def _read_or_create_app(
        self, pending: _PendingBrowser
    ) -> tuple[int, str, bool, dict[str, str]]:
        page = pending.page
        pending.phase = "reading_app"
        for _ in range(6):
            credentials = await self._read_credentials(page)
            if credentials is not None:
                return credentials[0], credentials[1], True, {}
            content = await page.content()
            if _has_app_card(content):
                break
            if await page.locator("#app_create_form").count():
                break
            await page.wait_for_timeout(500)

        content = await page.content()
        if _has_app_card(content):
            logger.warning(
                "telegram_app_credentials_unreadable",
                data_value_count=content.lower().count("data-value"),
                length=len(content),
            )
            await self._log_page_diagnostics(page, "app_card_unreadable")
            raise ToolError(
                "TELEGRAM_APP_READ_FAILED",
                "该账号在 Telegram 上已有应用，但浏览器未能读取其 API 凭据。"
                "请手动打开 my.telegram.org/apps 复制 api_id/api_hash，"
                "或稍后重试；不要重复创建应用。",
                status=502,
            )

        if await page.locator("#app_create_form").count() == 0:
            await page.goto(
                f"{self._base_url}/apps/new",
                wait_until="domcontentloaded",
            )
            credentials = await self._read_credentials(page)
            if credentials is not None:
                return credentials[0], credentials[1], True, {}
        try:
            await page.wait_for_selector("#app_create_form", timeout=15_000)
        except Exception:
            await self._log_page_diagnostics(page, "create_form_missing")
            raise ToolError(
                "TELEGRAM_APP_FORM_UNAVAILABLE",
                "无法打开 my.telegram.org 的应用注册表单，请稍后重试",
                status=502,
            ) from None

        pending.phase = "creating_app"
        app_info = generate_app_info(
            str(getattr(self._settings, "channel_tool_public_url", "") or "")
        )
        await page.fill("#app_title", app_info["app_title"])
        await page.fill("#app_shortname", app_info["app_shortname"])
        if app_info["app_url"]:
            await page.fill("#app_url", app_info["app_url"])
        await self._select_platform(page, app_info["app_platform"])
        await page.fill("#app_desc", app_info["app_desc"])

        try:
            await page.wait_for_function(
                "() => { const b = document.querySelector('#app_create_btn'); "
                "return b && !b.disabled; }",
                timeout=10_000,
            )
            await self._click_button(page, "#app_create_btn")
        except Exception:
            message = await self._alert_text(page, "#app_form_alert")
            if message:
                raise _map_page_error(message, context="create") from None
            await self._log_page_diagnostics(page, "create_click_failed")
            raise ToolError(
                "TELEGRAM_APP_CREATE_FAILED",
                "Telegram 未接受应用创建请求；若页面提示 Too many attempts，"
                "请等待 8–24 小时并确认该账号是否已有应用",
                status=502,
            ) from None

        # The create form lives at /apps, so the old page already matches
        # location.pathname === '/apps'.  Wait for the actual result instead:
        # either an inline error such as "Too many attempts" or credentials.
        pending.phase = "waiting_telegram"
        await page.wait_for_timeout(400)
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            message = await self._alert_text(page, "#app_form_alert")
            if message:
                raise _map_page_error(message, context="create") from None
            credentials = await self._read_credentials(page)
            if credentials is not None:
                return credentials[0], credentials[1], False, app_info
            await page.wait_for_timeout(400)
        await self._log_page_diagnostics(page, "create_timeout")
        raise ToolError(
            "TELEGRAM_APP_CREDENTIALS_MISSING",
            "应用注册请求已提交，但 40 秒内没有返回 API 凭据。"
            "请查看页面是否提示 Too many attempts；若已创建应用，"
            "可手动打开 my.telegram.org/apps 复制凭据。",
            status=502,
        )
