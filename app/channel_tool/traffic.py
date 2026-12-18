from __future__ import annotations

import asyncio
import secrets
from datetime import UTC, datetime, time, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
import structlog

from app.channel_tool.service import ToolError
from app.channel_tool.store import ChannelStore

logger = structlog.get_logger(__name__)

_ALLOWED_KINDS = {"once", "recurring"}
_TELEGRAM_HOSTS = {"t.me", "www.t.me", "telegram.me", "www.telegram.me"}
_POST_COUNTED_STATUSES = frozenset({"submitted", "scheduled", "completed"})
_RESERVED_TELEGRAM_PATHS = frozenset(
    {"addstickers", "addlist", "iv", "joinchat", "proxy", "share", "s"}
)


def normalize_post_link_key(value: str) -> str:
    """Return a stable channel/message key for a Telegram post link."""
    raw = (value or "").strip()
    if not raw:
        return ""
    parsed = urlsplit(raw)
    if not parsed.scheme:
        parsed = urlsplit("//" + raw.lstrip("/"))
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    if scheme == "tg" and host == "resolve":
        params = parse_qs(parsed.query)
        domain = (params.get("domain") or [""])[0].strip().lstrip("@").lower()
        post = (params.get("post") or [""])[0].strip()
        if domain and post.isdigit():
            return f"{domain}/{int(post)}"
        return ""
    if host not in _TELEGRAM_HOSTS:
        return ""
    segments = [part for part in parsed.path.split("/") if part]
    if segments and segments[0].lower() == "s":
        segments = segments[1:]
    if len(segments) >= 3 and segments[0].lower() == "c":
        channel, message_id = segments[1], segments[2]
        if channel.isdigit() and message_id.isdigit():
            return f"c{int(channel)}/{int(message_id)}"
        return ""
    if len(segments) < 2:
        return ""
    username = segments[0].lstrip("@").lower()
    message_id = segments[1]
    if (
        not username
        or username.startswith("+")
        or username in _RESERVED_TELEGRAM_PATHS
        or not message_id.isdigit()
    ):
        return ""
    return f"{username}/{int(message_id)}"


def post_key_for(channel_id: int | None, post_id: int | None) -> str:
    """Stable identity of a post inside a channel (first message id)."""
    if channel_id is None or post_id is None:
        return ""
    try:
        channel = int(channel_id)
        post = int(post_id)
    except (TypeError, ValueError):
        return ""
    if not post:
        return ""
    return f"{channel}:{post}"


def normalize_target_key(value: str) -> str:
    """Return a comparable username/ID for a traffic target link."""
    raw = (value or "").strip()
    if not raw:
        return ""
    if raw.startswith("@"):
        return raw[1:].strip().strip("/").lower()
    if "://" not in raw and "/" not in raw:
        return raw.lower()
    parsed = urlsplit(raw if "://" in raw else f"//{raw}")
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    if scheme == "tg" and host == "resolve":
        domain = parse_qs(parsed.query).get("domain", [""])[0]
        return str(domain).strip().lstrip("@").lower()
    if host in _TELEGRAM_HOSTS:
        segments = [part for part in parsed.path.split("/") if part]
        if not segments:
            return ""
        first = segments[0]
        if first.lower() == "s" and len(segments) > 1:
            first = segments[1]
        if first.startswith("+") or first.lower() in {"c", "joinchat"}:
            return ""
        return first.lstrip("@").lower()
    text = raw.split("?", 1)[0].split("#", 1)[0].strip().strip("/").lower()
    return text


def _clean_url(value: str) -> str:
    value = (value or "").strip().rstrip("/")
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ToolError(
            "TRAFFIC_URL_INVALID",
            "下单网站必须以 http:// 或 https:// 开头",
            status=400,
        )
    return value


def _clean_api_path(value: str) -> str:
    path = (value or "").strip() or "/api/v2"
    if not path.startswith("/"):
        path = "/" + path
    return path


def _clean_daily_time(value: str | None) -> time:
    try:
        parsed = time.fromisoformat((value or "").strip())
    except ValueError as exc:
        raise ToolError(
            "TRAFFIC_TIME_INVALID",
            "每日下单时间格式必须是 HH:MM",
            status=400,
        ) from exc
    return parsed.replace(second=0, microsecond=0)


def next_daily_run(
    daily: time,
    zone: ZoneInfo,
    *,
    now: datetime | None = None,
) -> datetime:
    now_local = (now or datetime.now(UTC)).astimezone(zone)
    candidate = datetime.combine(
        now_local.date(), daily, tzinfo=zone
    )
    if candidate <= now_local:
        candidate += timedelta(days=1)
    return candidate


class TrafficService:
    """Place orders on a third-party SMM-style API.

    The supported request is the widely used form API:
    POST {base_url}{api_path}
      key=<token>, action=add, service=<service id>, link=<target>, quantity=<n>

    Only order placement is implemented. Order status is not synchronized.
    """

    def __init__(
        self,
        store: ChannelStore,
        *,
        timezone: str = "Asia/Shanghai",
        timeout: float = 35.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._store = store
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout),
            follow_redirects=True,
            transport=transport,
        )
        try:
            self._zone = ZoneInfo(timezone)
        except (ZoneInfoNotFoundError, ValueError):
            self._zone = ZoneInfo("Asia/Shanghai")

    async def close(self) -> None:
        await self._client.aclose()

    # ---- configuration -------------------------------------------------

    async def config(self) -> dict[str, Any]:
        sites = await self._store.list_traffic_sites()
        services = await self._store.list_traffic_services()
        balances = await asyncio.gather(
            *(self.site_balance(row) for row in sites)
        )
        site_payloads = []
        for row, balance in zip(sites, balances, strict=True):
            site_payloads.append(
                {
                    "id": row["id"],
                    "name": row["name"],
                    "base_url": row["base_url"],
                    "api_path": row["api_path"],
                    "token_set": bool(row.get("token")),
                    **balance,
                }
            )
        return {
            "sites": site_payloads,
            "services": [
                {
                    "id": row["id"],
                    "site_id": row["site_id"],
                    "site_name": row.get("site_name") or "",
                    "title": row["title"],
                    "service_id": row["service_id"],
                    "min_quantity": row["min_quantity"],
                }
                for row in services
            ],
        }

    async def site_balance(self, site: dict[str, Any]) -> dict[str, Any]:
        """Read the upstream wallet balance with the SMM ``balance`` action."""
        base_url = str(site["base_url"]).rstrip("/")
        api_path = _clean_api_path(str(site.get("api_path") or ""))
        candidates = [base_url + api_path]
        if api_path != "/api":
            candidates.append(base_url + "/api")
        last_error = ""
        for url in candidates:
            try:
                response = await self._client.post(
                    url,
                    data={
                        "key": str(site.get("token") or ""),
                        "action": "balance",
                    },
                    headers={"Accept": "application/json"},
                    timeout=12.0,
                )
            except httpx.HTTPError as exc:
                last_error = f"无法连接下单网站：{type(exc).__name__}"
                continue
            try:
                payload = response.json()
            except ValueError:
                last_error = f"下单网站返回非 JSON（HTTP {response.status_code}）"
                continue
            if response.status_code >= 400:
                last_error = f"下单网站返回 HTTP {response.status_code}"
                continue
            if not isinstance(payload, dict):
                last_error = "下单网站返回格式不正确"
                continue
            error = payload.get("error")
            if error:
                last_error = str(error)[:300]
                continue
            balance = payload.get("balance")
            if balance is None:
                last_error = "下单网站没有返回余额"
                continue
            return {
                "balance": str(balance),
                "balance_currency": str(payload.get("currency") or ""),
                "balance_error": None,
            }
        return {
            "balance": None,
            "balance_currency": "",
            "balance_error": last_error or "余额查询失败",
        }

    async def create_site(
        self, *, name: str, base_url: str, token: str, api_path: str
    ) -> dict[str, Any]:
        clean_name = (name or "").strip()
        clean_token = (token or "").strip()
        if not clean_name:
            raise ToolError("TRAFFIC_NAME_REQUIRED", "请填写下单网站名称", status=400)
        if not clean_token:
            raise ToolError("TRAFFIC_TOKEN_REQUIRED", "请填写下单 Token", status=400)
        row = await self._store.create_traffic_site(
            name=clean_name,
            base_url=_clean_url(base_url),
            token=clean_token,
            api_path=_clean_api_path(api_path),
        )
        return {
            "id": row["id"],
            "name": row["name"],
            "base_url": row["base_url"],
            "api_path": row["api_path"],
            "token_set": True,
        }

    async def delete_site(self, site_id: int) -> bool:
        return await self._store.delete_traffic_site(site_id)

    async def create_service(
        self,
        *,
        site_id: int,
        title: str,
        service_id: str,
        min_quantity: int,
    ) -> dict[str, Any]:
        sites = {row["id"]: row for row in await self._store.list_traffic_sites()}
        if site_id not in sites:
            raise ToolError("TRAFFIC_SITE_NOT_FOUND", "下单网站不存在", status=404)
        clean_title = (title or "").strip()
        clean_service = (service_id or "").strip()
        if not clean_title:
            raise ToolError("TRAFFIC_TITLE_REQUIRED", "请填写服务标题", status=400)
        if not clean_service:
            raise ToolError("TRAFFIC_SERVICE_REQUIRED", "请填写服务 ID", status=400)
        if min_quantity < 1:
            raise ToolError("TRAFFIC_QUANTITY_INVALID", "最少数量必须大于 0", status=400)
        row = await self._store.create_traffic_service(
            site_id=site_id,
            title=clean_title,
            service_id=clean_service,
            min_quantity=min_quantity,
        )
        return {
            "id": row["id"],
            "site_id": row["site_id"],
            "site_name": sites[site_id]["name"],
            "title": row["title"],
            "service_id": row["service_id"],
            "min_quantity": row["min_quantity"],
        }

    async def delete_service(self, service_row_id: int) -> bool:
        return await self._store.delete_traffic_service(service_row_id)

    # ---- orders ---------------------------------------------------------

    async def list_orders(self, limit: int = 100) -> list[dict[str, Any]]:
        return await self._store.list_traffic_orders(limit=limit)

    async def list_orders_for_target(
        self, identifiers: list[str], *, limit: int = 200
    ) -> list[dict[str, Any]]:
        keys = {
            key
            for value in identifiers
            if (key := normalize_target_key(str(value or "")))
        }
        if not keys:
            return []
        rows = await self._store.list_traffic_orders_matching(sorted(keys))
        matched = [
            row
            for row in rows
            if normalize_target_key(str(row.get("target_link") or "")) in keys
        ]
        return matched[: max(1, min(int(limit), 500))]

    async def post_quantities(
        self,
        *,
        channel_id: int | None,
        username: str | None,
        posts: list[dict[str, Any]],
    ) -> dict[int, int]:
        """Total ordered quantity keyed by post id for a recent-posts list.

        Orders created from a post share a ``post_batch``; a batch covering
        both the first and last album links is counted only once.
        """
        if not posts:
            return {}
        keys_by_post: dict[str, tuple[int, set[str]]] = {}
        link_owner: dict[str, str] = {}
        for post in posts:
            try:
                post_id = int(post.get("id") or 0)
            except (TypeError, ValueError):
                continue
            post_key = post_key_for(channel_id, post_id)
            if not post_key:
                continue
            links = post.get("order_links")
            if not isinstance(links, list) or not links:
                url = post.get("url")
                links = [url] if url else []
            link_keys = {
                key
                for link in links
                if (key := normalize_post_link_key(str(link or "")))
            }
            keys_by_post[post_key] = (post_id, link_keys)
            for link_key in link_keys:
                link_owner.setdefault(link_key, post_key)
        if not keys_by_post:
            return {}

        needles: list[str] = []
        clean_username = str(username or "").strip().lstrip("@").lower()
        if clean_username:
            needles.append(f"/{clean_username}/")
        if channel_id is not None:
            try:
                needles.append(f"/c/{int(channel_id)}/")
            except (TypeError, ValueError):
                pass
        rows = await self._store.list_traffic_orders_for_posts(
            post_keys=sorted(keys_by_post),
            needles=needles,
        )

        batch_quantities: dict[str, dict[str, int]] = {
            key: {} for key in keys_by_post
        }
        untagged_link_quantities: dict[str, dict[str, int]] = {
            key: {} for key in keys_by_post
        }
        for row in rows:
            if str(row.get("status") or "") not in _POST_COUNTED_STATUSES:
                continue
            row_post_key = str(row.get("post_key") or "").strip()
            link_key = normalize_post_link_key(
                str(row.get("target_link") or "")
            )
            owner = row_post_key if row_post_key in keys_by_post else link_owner.get(link_key)
            if not owner:
                continue
            try:
                quantity = int(row.get("quantity") or 0)
            except (TypeError, ValueError):
                continue
            if quantity <= 0:
                continue
            batch = str(row.get("post_batch") or "").strip()
            if batch:
                batch_quantities[owner].setdefault(batch, quantity)
            else:
                bucket = link_key or f"order:{row.get('id')}"
                untagged_link_quantities[owner][bucket] = (
                    untagged_link_quantities[owner].get(bucket, 0) + quantity
                )

        totals: dict[int, int] = {}
        for post_key, (post_id, _) in keys_by_post.items():
            batch_total = sum(batch_quantities[post_key].values())
            untagged = untagged_link_quantities[post_key]
            untagged_total = max(untagged.values(), default=0)
            totals[post_id] = batch_total + untagged_total
        return totals

    async def create_post_orders(
        self,
        *,
        service_row_id: int,
        quantity: int,
        channel_id: int,
        post_id: int,
        links: list[str],
    ) -> list[dict[str, Any]]:
        """Create one-time orders for a post's public link(s)."""
        clean_links: list[str] = []
        for raw_link in links:
            link = str(raw_link or "").strip()
            if not link:
                raise ToolError(
                    "TRAFFIC_LINK_REQUIRED", "帖子下单链接不能为空", status=400
                )
            if len(link) > 1000:
                raise ToolError(
                    "TRAFFIC_LINK_INVALID", "帖子下单链接过长", status=400
                )
            if link not in clean_links:
                clean_links.append(link)
        if not clean_links:
            raise ToolError(
                "TRAFFIC_LINK_REQUIRED", "帖子下单链接不能为空", status=400
            )
        if len(clean_links) > 2:
            raise ToolError(
                "TRAFFIC_LINK_INVALID", "每个帖子最多下单两个链接", status=400
            )
        post_key = post_key_for(channel_id, post_id)
        if not post_key:
            raise ToolError(
                "TRAFFIC_POST_INVALID", "帖子信息不正确", status=400
            )
        batch = secrets.token_hex(16)
        orders: list[dict[str, Any]] = []
        for link in clean_links:
            order = await self.create_order(
                service_row_id=service_row_id,
                target_link=link,
                quantity=quantity,
                kind="once",
                days=1,
                daily_time=None,
                post_key=post_key,
                post_batch=batch,
            )
            orders.append(order)
        return orders

    async def create_order(
        self,
        *,
        service_row_id: int,
        target_link: str,
        quantity: int,
        kind: str,
        days: int,
        daily_time: str | None,
        post_key: str | None = None,
        post_batch: str | None = None,
    ) -> dict[str, Any]:
        if kind not in _ALLOWED_KINDS:
            raise ToolError("TRAFFIC_KIND_INVALID", "下单类型不正确", status=400)
        link = (target_link or "").strip()
        if not link:
            raise ToolError("TRAFFIC_LINK_REQUIRED", "请填写目标链接", status=400)
        if quantity < 1:
            raise ToolError("TRAFFIC_QUANTITY_INVALID", "数量必须大于 0", status=400)
        services = {
            row["id"]: row for row in await self._store.list_traffic_services()
        }
        service = services.get(service_row_id)
        if service is None:
            raise ToolError("TRAFFIC_SERVICE_NOT_FOUND", "服务不存在", status=404)
        min_quantity = int(service.get("min_quantity") or 1)
        if quantity < min_quantity:
            raise ToolError(
                "TRAFFIC_QUANTITY_TOO_SMALL",
                f"数量不能少于最少数量 {min_quantity}",
                status=400,
            )
        site = {
            "id": service["site_id"],
            "name": service.get("site_name") or "",
            "base_url": service["base_url"],
            "api_path": service["api_path"],
            "token": service["site_token"],
        }

        if kind == "recurring":
            if days < 1 or days > 365:
                raise ToolError(
                    "TRAFFIC_DAYS_INVALID", "周期天数必须在 1–365 之间", status=400
                )
            daily = _clean_daily_time(daily_time)
            next_run = next_daily_run(daily, self._zone).astimezone(UTC)
            return await self._store.create_traffic_order(
                service_row_id=service_row_id,
                site_id=site["id"],
                service_id=service["service_id"],
                service_title=service["title"],
                target_link=link,
                quantity=quantity,
                kind=kind,
                days=days,
                daily_time=daily.strftime("%H:%M"),
                remaining_days=days,
                status="scheduled",
                next_run_at=next_run.isoformat(timespec="seconds"),
                post_key=post_key,
                post_batch=post_batch,
            )

        external_id, error = await self._submit(site, service, link, quantity)
        return await self._store.create_traffic_order(
            service_row_id=service_row_id,
            site_id=site["id"],
            service_id=service["service_id"],
            service_title=service["title"],
            target_link=link,
            quantity=quantity,
            kind=kind,
            days=1,
            daily_time=None,
            remaining_days=0,
            status="submitted" if external_id else "failed",
            last_run_at=datetime.now(UTC).isoformat(timespec="seconds"),
            last_error=error,
            external_order_id=external_id,
            post_key=post_key,
            post_batch=post_batch,
        )

    async def _submit(
        self,
        site: dict[str, Any],
        service: dict[str, Any],
        link: str,
        quantity: int,
    ) -> tuple[str | None, str | None]:
        base_url = str(site["base_url"]).rstrip("/")
        api_path = _clean_api_path(str(site["api_path"]))
        url = base_url if base_url.endswith(api_path) else base_url + api_path
        try:
            response = await self._client.post(
                url,
                data={
                    "key": str(site["token"]),
                    "action": "add",
                    "service": str(service["service_id"]),
                    "link": link,
                    "quantity": str(quantity),
                },
                headers={"Accept": "application/json"},
            )
        except httpx.HTTPError as exc:
            return None, f"无法连接下单网站：{type(exc).__name__}"
        try:
            payload = response.json()
        except ValueError:
            return None, f"下单网站返回非 JSON（HTTP {response.status_code}）"
        if response.status_code >= 400:
            return None, f"下单网站返回 HTTP {response.status_code}"
        if not isinstance(payload, dict):
            return None, "下单网站返回格式不正确"
        error = payload.get("error")
        if error:
            return None, str(error)[:300]
        order_id = payload.get("order") or payload.get("order_id")
        if order_id is None:
            return None, "下单网站没有返回订单号"
        return str(order_id), None

    async def run_due(self, *, now: datetime | None = None) -> int:
        now = now or datetime.now(UTC)
        due = await self._store.due_traffic_orders(
            now.isoformat(timespec="seconds")
        )
        placed = 0
        for order in due:
            site = {
                "id": order["site_id"],
                "name": order.get("site_name") or "",
                "base_url": order["base_url"],
                "api_path": order["api_path"],
                "token": order["token"],
            }
            service = {
                "service_id": order["service_id"],
                "title": order["service_title"],
            }
            external_id, error = await self._submit(
                site,
                service,
                order["target_link"],
                int(order["quantity"]),
            )
            if external_id:
                placed += 1
            remaining = max(0, int(order.get("remaining_days") or 0) - 1)
            status = "completed" if external_id and remaining == 0 else "scheduled"
            if not external_id:
                status = "scheduled"
            next_run = None
            if status == "scheduled":
                daily = _clean_daily_time(order.get("daily_time"))
                next_run = next_daily_run(daily, self._zone, now=now).astimezone(
                    UTC
                ).isoformat(timespec="seconds")
            await self._store.update_traffic_order(
                int(order["id"]),
                status=status,
                remaining_days=remaining if external_id else order["remaining_days"],
                next_run_at=next_run,
                last_run_at=now.isoformat(timespec="seconds"),
                last_error=error,
                external_order_id=external_id or order.get("external_order_id"),
            )
        return placed

    async def cancel_order(self, order_id: int) -> bool:
        return await self._store.cancel_traffic_order(order_id)


class TrafficScheduler:
    def __init__(self, service: TrafficService, *, interval: float = 30.0) -> None:
        self._service = service
        self._interval = interval
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(
                self._run(), name="traffic-scheduler"
            )

    def request_stop(self) -> None:
        self._stop.set()

    async def shutdown(self) -> None:
        self._stop.set()
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                await self._service.run_due()
            except Exception:  # noqa: BLE001 - keep scheduler alive
                logger.exception("traffic_scheduler_tick_failed")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self._interval)
            except TimeoutError:
                continue
