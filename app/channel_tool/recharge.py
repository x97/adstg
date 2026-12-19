"""USDT (TRC20) auto recharge for the TON/Gram user portal.

Users pick a USDT amount, transfer the exact unique ``pay_amount_usdt`` to the
configured TRON wallet, and the background loop watches TronGrid for confirmed
TRC20 transfers and credits the user's TON balance.  The displayed exchange
rate already includes the configured spread; the market price and markup are
never exposed to portal users.
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from decimal import ROUND_DOWN, Decimal, InvalidOperation
from typing import Any

import httpx
import structlog

from app.channel_tool.money import money_str, to_money
from app.channel_tool.service import ToolError
from app.channel_tool.store import ChannelStore

logger = structlog.get_logger(__name__)

_B58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_RATE_QUANT = Decimal("0.000001")
_DEFAULT_PRESETS = ("10", "20", "50", "100", "300")
_TRANSFER_TOPIC = "ddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"

Notifier = Callable[[int, str], Awaitable[None]]


def is_valid_tron_address(value: str) -> bool:
    """Return True for a Base58Check-encoded TRON mainnet address."""
    if not isinstance(value, str) or len(value) != 34:
        return False
    if value != value.strip():
        return False
    number = 0
    try:
        for char in value:
            number = number * 58 + _B58_ALPHABET.index(char)
        raw = number.to_bytes(25, "big")
    except (ValueError, OverflowError):
        return False
    if raw[0] != 0x41:
        return False
    payload, checksum = raw[:21], raw[21:]
    expected = hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4]
    return checksum == expected


def _tron_hex(address: str) -> str:
    if not is_valid_tron_address(address):
        return ""
    number = 0
    for char in address:
        number = number * 58 + _B58_ALPHABET.index(char)
    return number.to_bytes(25, "big")[1:21].hex()


def parse_wallet_addresses(value: str) -> list[str]:
    wallets: list[str] = []
    for raw in (value or "").replace(",", " ").split():
        address = raw.strip()
        if not address:
            continue
        if not is_valid_tron_address(address):
            logger.warning("recharge_wallet_invalid", value=address)
            continue
        if address not in wallets:
            wallets.append(address)
    return wallets


def _decimal_text(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _parse_iso(value: object) -> datetime:
    parsed = datetime.fromisoformat(str(value))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


class RechargeService:
    """Exchange rate, recharge orders and TRC20 payment matching."""

    RATE_MAX_AGE_SECONDS = 1800

    def __init__(
        self,
        settings: Any,
        store: ChannelStore,
        *,
        notifier: Notifier | None = None,
    ) -> None:
        self._settings = settings
        self._store = store
        self._notifier = notifier
        self._wallets = parse_wallet_addresses(
            str(getattr(settings, "recharge_wallet_address", "") or "")
        )
        self._client: httpx.AsyncClient | None = None
        self._last_full_scan: float | None = None

    # ---- lifecycle / configuration --------------------------------------

    @property
    def enabled(self) -> bool:
        return bool(self._wallets)

    @property
    def wallets(self) -> list[str]:
        return list(self._wallets)

    def set_notifier(self, notifier: Notifier | None) -> None:
        self._notifier = notifier

    async def close(self) -> None:
        client = self._client
        self._client = None
        if client is not None:
            await client.aclose()

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            proxy = str(
                getattr(self._settings, "recharge_api_proxy", "") or ""
            ).strip()
            kwargs: dict[str, Any] = {"timeout": 15.0}
            if proxy:
                kwargs["proxy"] = proxy
            self._client = httpx.AsyncClient(**kwargs)
        return self._client

    def _presets(self) -> list[str]:
        values: list[str] = []
        raw = str(getattr(self._settings, "recharge_amounts", "") or "")
        for part in raw.replace(" ", ",").split(","):
            part = part.strip()
            if not part:
                continue
            try:
                amount = Decimal(part)
            except InvalidOperation:
                continue
            if amount > 0:
                values.append(_decimal_text(amount))
        return values or list(_DEFAULT_PRESETS)

    async def public_config(self) -> dict[str, Any]:
        rate = await self._store.get_latest_portal_recharge_rate()
        return {
            "enabled": self.enabled,
            "network": "TRC20",
            "presets": self._presets(),
            "min_usdt": _decimal_text(
                Decimal(str(self._settings.recharge_min_usdt))
            ),
            "max_usdt": _decimal_text(
                Decimal(str(self._settings.recharge_max_usdt))
            ),
            "rate_ton_per_usdt": (
                str(rate["rate_ton_per_usdt"]) if rate is not None else ""
            ),
            "rate_updated_at": rate.get("fetched_at") if rate else None,
            "ttl_minutes": int(self._settings.recharge_order_ttl_minutes),
        }

    # ---- exchange rate ---------------------------------------------------

    async def _fetch_tonapi_price(self) -> Decimal:
        response = await self._http().get(
            "https://tonapi.io/v2/rates",
            params={"tokens": "ton", "currencies": "usdt"},
        )
        response.raise_for_status()
        payload = response.json()
        rates = payload.get("rates") if isinstance(payload, dict) else None
        if isinstance(rates, dict):
            for token in rates.values():
                prices = (token or {}).get("prices") if isinstance(token, dict) else None
                if not isinstance(prices, dict):
                    continue
                raw = prices.get("USDT", prices.get("usdt"))
                if raw is not None:
                    return Decimal(str(raw))
        raise ValueError("tonapi response missing USDT price")

    async def _fetch_coingecko_price(self) -> Decimal:
        response = await self._http().get(
            "https://api.coingecko.com/api/v3/simple/price",
            params={"ids": "the-open-network", "vs_currencies": "usd"},
        )
        response.raise_for_status()
        payload = response.json()
        if isinstance(payload, dict):
            for token in payload.values():
                if isinstance(token, dict) and token.get("usd") is not None:
                    return Decimal(str(token["usd"]))
        raise ValueError("coingecko response missing usd price")

    async def _fetch_market_price(self) -> tuple[Decimal, str]:
        errors: list[str] = []
        sources = (
            ("tonapi", self._fetch_tonapi_price),
            ("coingecko", self._fetch_coingecko_price),
        )
        for source, fetcher in sources:
            try:
                price = await fetcher()
            except Exception as exc:  # noqa: BLE001 - try the next source
                errors.append(f"{source}:{type(exc).__name__}")
                continue
            if price.is_finite() and price > 0:
                return price, source
            errors.append(f"{source}:invalid")
        raise RuntimeError("rate sources failed: " + ", ".join(errors))

    async def refresh_rate(self) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        try:
            price_usdt, source = await self._fetch_market_price()
        except Exception as exc:  # noqa: BLE001 - keep cached rate
            logger.warning(
                "recharge_rate_fetch_failed", error=str(exc)[:200]
            )
            return None
        markup = Decimal(str(self._settings.recharge_rate_markup_percent))
        market_rate = Decimal(1) / price_usdt
        display_rate = (
            market_rate * (Decimal(1) - markup / Decimal(100))
        ).quantize(_RATE_QUANT, rounding=ROUND_DOWN)
        if display_rate <= 0:
            logger.warning("recharge_rate_invalid", price=str(price_usdt))
            return None
        row = await self._store.save_portal_recharge_rate(
            price_usdt=_decimal_text(price_usdt),
            rate_ton_per_usdt=_decimal_text(display_rate),
            markup_percent=_decimal_text(markup),
            source=source,
        )
        logger.info(
            "recharge_rate_updated",
            rate_ton_per_usdt=str(display_rate),
            source=source,
        )
        return row

    @staticmethod
    def _rate_age_seconds(row: dict[str, Any]) -> float:
        try:
            fetched = _parse_iso(row.get("fetched_at"))
        except (TypeError, ValueError):
            return float("inf")
        return (datetime.now(UTC) - fetched).total_seconds()

    async def _fresh_rate(self) -> dict[str, Any]:
        row = await self._store.get_latest_portal_recharge_rate()
        if row is None or self._rate_age_seconds(row) > self.RATE_MAX_AGE_SECONDS:
            raise ToolError(
                "RECHARGE_RATE_UNAVAILABLE",
                "汇率暂未更新，请稍后再试",
                status=503,
            )
        return row

    # ---- orders ----------------------------------------------------------

    @staticmethod
    def _public_order(row: dict[str, Any], *, admin: bool = False) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": int(row["id"]),
            "base_amount_usdt": str(row["base_amount_usdt"]),
            "pay_amount_usdt": str(row["pay_amount_usdt"]),
            "wallet_address": str(row["wallet_address"]),
            "network": "TRC20",
            "rate_ton_per_usdt": str(row["rate_ton_per_usdt"]),
            "ton_amount": money_str(row["ton_amount"]),
            "status": str(row["status"]),
            "txid": str(row.get("chain_txid") or row.get("txid") or ""),
            "expires_at": row.get("expires_at"),
            "created_at": row.get("created_at"),
            "paid_at": row.get("paid_at"),
        }
        if admin:
            data["market_price_usdt"] = str(row.get("market_price_usdt") or "")
            data["markup_percent"] = str(row.get("markup_percent") or "")
            data["from_address"] = str(row.get("from_address") or "")
        return data

    def _validate_amount(self, amount: object) -> Decimal:
        if not self.enabled:
            raise ToolError("RECHARGE_DISABLED", "自动充值暂未开放", status=400)
        try:
            base = Decimal(str(amount).strip())
        except (InvalidOperation, ValueError):
            raise ToolError(
                "RECHARGE_AMOUNT_INVALID", "充值金额格式不正确", status=400
            ) from None
        if not base.is_finite() or base <= 0:
            raise ToolError(
                "RECHARGE_AMOUNT_INVALID", "充值金额必须大于 0", status=400
            )
        if base != base.to_integral_value():
            raise ToolError(
                "RECHARGE_AMOUNT_INVALID",
                "充值金额只能输入整数",
                status=400,
            )
        min_usdt = Decimal(str(self._settings.recharge_min_usdt))
        max_usdt = Decimal(str(self._settings.recharge_max_usdt))
        if base < min_usdt:
            raise ToolError(
                "RECHARGE_AMOUNT_INVALID",
                f"最低充值 {_decimal_text(min_usdt)} USDT",
                status=400,
            )
        if base > max_usdt:
            raise ToolError(
                "RECHARGE_AMOUNT_INVALID",
                f"最高充值 {_decimal_text(max_usdt)} USDT",
                status=400,
            )
        return base

    async def _quote_amount(
        self, base: Decimal
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        rate_row = await self._fresh_rate()
        display_rate = Decimal(str(rate_row["rate_ton_per_usdt"]))
        if not display_rate.is_finite() or display_rate <= 0:
            raise ToolError(
                "RECHARGE_RATE_UNAVAILABLE",
                "汇率暂未更新，请稍后再试",
                status=503,
            )
        ton_amount = to_money(base * display_rate)
        if ton_amount <= 0:
            raise ToolError(
                "RECHARGE_AMOUNT_INVALID", "充值金额过小", status=400
            )
        quote = {
            "base_amount_usdt": _decimal_text(base),
            "rate_ton_per_usdt": _decimal_text(display_rate),
            "ton_amount": money_str(ton_amount),
            "ttl_minutes": int(self._settings.recharge_order_ttl_minutes),
        }
        return quote, rate_row

    async def quote_order(self, amount: object) -> dict[str, Any]:
        """Validate an amount and preview the credit without creating an order."""
        base = self._validate_amount(amount)
        quote, _ = await self._quote_amount(base)
        return quote

    async def create_order(self, user_id: int, amount: object) -> dict[str, Any]:
        base = self._validate_amount(amount)
        user = await self._store.get_portal_user(int(user_id))
        if user is None:
            raise ToolError("PORTAL_USER_NOT_FOUND", "用户不存在", status=404)

        quote, rate_row = await self._quote_amount(base)
        order = await self._store.create_portal_recharge_order(
            user_id=int(user_id),
            base_amount_usdt=quote["base_amount_usdt"],
            rate_ton_per_usdt=quote["rate_ton_per_usdt"],
            market_price_usdt=str(rate_row.get("price_usdt") or ""),
            markup_percent=str(rate_row.get("markup_percent") or ""),
            ton_amount=quote["ton_amount"],
            wallets=self._wallets,
            ttl_minutes=int(quote["ttl_minutes"]),
            amount_decimals=2,
        )
        return self._public_order(order)

    async def list_orders(
        self, user_id: int, *, limit: int = 20
    ) -> list[dict[str, Any]]:
        rows = await self._store.list_portal_recharge_orders(
            int(user_id), limit=limit
        )
        return [self._public_order(row) for row in rows]

    async def get_order(
        self, user_id: int, order_id: int
    ) -> dict[str, Any]:
        row = await self._store.get_portal_recharge_order(int(order_id))
        if row is None or int(row["user_id"]) != int(user_id):
            raise ToolError(
                "RECHARGE_ORDER_NOT_FOUND", "充值订单不存在", status=404
            )
        return self._public_order(row)

    async def expire_orders(self) -> int:
        return await self._store.expire_portal_recharge_orders()

    # ---- TronGrid polling / settlement ----------------------------------

    def _trongrid(self) -> tuple[str, dict[str, str]]:
        base = str(self._settings.trongrid_api_base or "https://api.trongrid.io").rstrip("/")
        key = self._settings.trongrid_api_key.get_secret_value().strip()
        return base, {"TRON-PRO-API-KEY": key} if key else {}

    async def _confirmed_event_index(
        self, txid: str, tx: dict[str, Any], amount: Decimal
    ) -> int | None:
        base, headers = self._trongrid()
        response = await self._http().post(
            f"{base}/walletsolidity/gettransactioninfobyid", headers=headers, json={"value": txid},
        )
        response.raise_for_status()
        receipt = response.json()
        execution = receipt.get("receipt") if isinstance(receipt, dict) else None
        if (
            not isinstance(receipt, dict) or receipt.get("id") != txid
            or receipt.get("result") == "FAILED"
            or not isinstance(execution, dict) or execution.get("result") != "SUCCESS"
            or receipt.get("blockTimeStamp") != tx.get("block_timestamp")
        ):
            return None
        contract = _tron_hex(str(self._settings.recharge_usdt_contract))
        sender = _tron_hex(str(tx.get("from") or ""))
        recipient = _tron_hex(str(tx.get("to") or ""))
        if not (contract and sender and recipient):
            return None
        logs = receipt.get("log")
        if not isinstance(logs, list):
            return None
        for index, log in enumerate(logs):
            if not isinstance(log, dict) or str(log.get("address")).lower() != contract:
                continue
            topics = log.get("topics")
            if not isinstance(topics, list) or len(topics) != 3:
                continue
            try:
                if (
                    str(topics[0]).lower() == _TRANSFER_TOPIC
                    and str(topics[1]).lower() == sender.zfill(64)
                    and str(topics[2]).lower() == recipient.zfill(64)
                    and int(str(log.get("data")), 16) == amount
                ):
                    return index
            except ValueError:
                continue
        return None

    async def _fetch_wallet_transactions(
        self, wallet: str, min_timestamp_ms: int, max_timestamp_ms: int | None = None,
    ) -> list[dict[str, Any]]:
        base, headers = self._trongrid()
        url = f"{base}/v1/accounts/{wallet}/transactions/trc20"
        params: dict[str, Any] = {
            "only_to": "true",
            "only_confirmed": "true",
            "limit": 200,
            "min_timestamp": int(min_timestamp_ms),
            "contract_address": str(self._settings.recharge_usdt_contract),
        }
        params["max_timestamp"] = max_timestamp_ms or int(time.time() * 1000)
        results: list[dict[str, Any]] = []
        fingerprint: str | None = None
        seen_cursors: set[str] = set()
        while True:
            if fingerprint:
                params["fingerprint"] = fingerprint
            response = await self._http().get(
                url, params=params, headers=headers
            )
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict) or payload.get("success") is False:
                raise RuntimeError("trongrid request failed")
            data = payload.get("data") or []
            if not isinstance(data, list):
                raise RuntimeError("trongrid response invalid")
            results.extend(item for item in data if isinstance(item, dict))
            meta = payload.get("meta") or {}
            fingerprint = (
                str(meta.get("fingerprint") or "").strip()
                if isinstance(meta, dict)
                else ""
            )
            if not fingerprint or not data:
                break
            if fingerprint in seen_cursors:
                raise RuntimeError("trongrid repeated a pagination cursor")
            seen_cursors.add(fingerprint)
        return results

    async def _try_settle(
        self,
        wallet: str,
        orders: list[dict[str, Any]],
        tx: dict[str, Any],
    ) -> dict[str, Any] | None:
        if str(tx.get("to") or "") != wallet:
            return None
        # TronGrid's trc20 history also returns Approval events; they share
        # the USDT contract/from/to/value layout but move no tokens.
        if str(tx.get("type") or "").strip().lower() != "transfer":
            return None
        token = tx.get("token_info") or {}
        if not isinstance(token, dict):
            return None
        if str(token.get("address") or "") != str(
            self._settings.recharge_usdt_contract
        ):
            return None
        txid = str(tx.get("transaction_id") or "").strip()
        if not txid:
            return None
        raw_decimals = token.get("decimals")
        if raw_decimals is None:
            return None
        try:
            decimals = int(raw_decimals)
            value = Decimal(str(tx.get("value")))
            block_ts = int(tx.get("block_timestamp") or 0)
            raw_index = tx.get("event_index")
            event_index = int(raw_index) if raw_index is not None else None
        except (InvalidOperation, TypeError, ValueError):
            return None
        if (
            decimals != 6 or not value.is_finite() or value <= 0
            or value != value.to_integral_value() or block_ts <= 0
            or (event_index is not None and event_index < 0)
        ):
            return None
        real_amount = value / (Decimal(10) ** decimals)
        tx_time = datetime.fromtimestamp(block_ts / 1000, tz=UTC)
        matches = []
        for order in orders:
            if str(order.get("wallet_address") or "") != wallet:
                continue
            if str(order.get("status") or "") not in {"pending", "expired"}:
                continue
            try:
                pay_amount = Decimal(str(order.get("pay_amount_usdt")))
                created = _parse_iso(order.get("created_at"))
                expires = _parse_iso(order.get("expires_at"))
            except (InvalidOperation, TypeError, ValueError):
                continue
            if real_amount != pay_amount:
                continue
            if not created <= tx_time < expires:
                continue
            matches.append(order)
        if not matches:
            return None
        if len(matches) > 1:
            logger.warning("recharge_transfer_needs_reconciliation", txid=txid)
            return None
        if event_index is None:
            event_index = await self._confirmed_event_index(txid, tx, value)
            if event_index is None:
                return None
        for order in matches:
            settled, transaction, user = (
                await self._store.settle_portal_recharge_order(
                    int(order["id"]),
                    txid=txid,
                    event_index=event_index,
                    from_address=str(tx.get("from") or ""),
                    paid_at=tx_time.isoformat(timespec="seconds"),
                )
            )
            if settled is None:
                continue
            logger.info(
                "recharge_order_paid",
                order_id=int(settled["id"]),
                user_id=int(settled["user_id"]),
                usdt=str(settled["base_amount_usdt"]),
                ton=money_str(settled["ton_amount"]),
            )
            await self._notify_settled(settled, user)
            return {
                "order": self._public_order(settled),
                "transaction": transaction,
                "user": user,
            }
        return None

    async def rescan_order(self, order_id: int) -> dict[str, Any]:
        order = await self._store.get_portal_recharge_order(order_id)
        if order is None:
            raise ToolError("RECHARGE_ORDER_NOT_FOUND", "充值订单不存在", status=404)
        if order["status"] == "paid":
            return self._public_order(order, admin=True)
        start = int(_parse_iso(order["created_at"]).timestamp() * 1000)
        end = int(_parse_iso(order["expires_at"]).timestamp() * 1000)
        wallet = str(order["wallet_address"])
        transactions = await self._fetch_wallet_transactions(wallet, start, end)
        for tx in transactions:
            if await self._try_settle(wallet, [order], tx):
                break
        resolved = await self._store.get_portal_recharge_order(order_id)
        return self._public_order(resolved or order, admin=True)

    async def _notify_settled(
        self,
        order: dict[str, Any],
        user: dict[str, Any] | None,
    ) -> None:
        if self._notifier is None or not user:
            return
        if not user.get("bot_started_at"):
            return
        tg_user_id = int(user.get("tg_user_id") or 0)
        if not tg_user_id:
            return
        balance = money_str(user.get("balance_ton") or "0")
        text = (
            "充值到账\n"
            f"充值金额：{order['base_amount_usdt']} USDT\n"
            f"到账：{money_str(order['ton_amount'])} TON\n"
            f"当前余额：{balance} TON"
        )
        try:
            await self._notifier(tg_user_id, text)
        except Exception as exc:  # noqa: BLE001 - notification is best effort
            logger.warning(
                "recharge_notify_failed",
                order_id=int(order["id"]),
                error_type=type(exc).__name__,
            )

    async def poll_payments(self) -> list[dict[str, Any]]:
        if not self.enabled:
            return []
        await self._store.expire_portal_recharge_orders()
        tick = time.monotonic()
        full_scan = self._last_full_scan is None or tick - self._last_full_scan >= 300
        confirmed_since = datetime.now(UTC) - (
            timedelta(hours=24) if full_scan else timedelta(minutes=5)
        )
        pending = await self._store.list_pending_portal_recharge_orders(
            confirmed_since=confirmed_since.isoformat(timespec="seconds")
        )
        if not pending:
            return []
        orders_by_wallet: dict[str, list[dict[str, Any]]] = {}
        for order in pending:
            wallet = str(order.get("wallet_address") or "")
            if is_valid_tron_address(wallet):
                orders_by_wallet.setdefault(wallet, []).append(order)
        settled: list[dict[str, Any]] = []
        scan_failed = False
        for wallet, orders in orders_by_wallet.items():
            earliest = min(
                _parse_iso(order["created_at"]) for order in orders
            )
            min_timestamp_ms = int(
                (earliest - timedelta(seconds=60)).timestamp() * 1000
            )
            try:
                transactions = await self._fetch_wallet_transactions(
                    wallet, min_timestamp_ms
                )
            except Exception as exc:  # noqa: BLE001 - retry next tick
                scan_failed = True
                logger.warning(
                    "recharge_trongrid_failed",
                    error_type=type(exc).__name__,
                )
                continue
            transactions.sort(
                key=lambda item: int(item.get("block_timestamp") or 0)
            )
            for tx in transactions:
                try:
                    result = await self._try_settle(wallet, orders, tx)
                except (httpx.HTTPError, ValueError) as exc:
                    scan_failed = True
                    logger.warning("recharge_receipt_lookup_failed", error_type=type(exc).__name__)
                    continue
                if result is not None:
                    settled.append(result)
        if full_scan and not scan_failed:
            self._last_full_scan = tick
        return settled

    async def tick(self) -> None:
        if not self.enabled:
            return
        refresh_seconds = int(
            getattr(self._settings, "recharge_rate_refresh_seconds", 300)
        )
        latest = await self._store.get_latest_portal_recharge_rate()
        if (
            latest is None
            or self._rate_age_seconds(latest) >= refresh_seconds
        ):
            await self.refresh_rate()
        await self.poll_payments()


__all__ = [
    "RechargeService",
    "is_valid_tron_address",
    "parse_wallet_addresses",
]
