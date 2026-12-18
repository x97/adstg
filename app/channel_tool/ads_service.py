"""Telegram Ads account management, aggregation and moderation overview."""

from __future__ import annotations

import asyncio
import copy
import html
import json
import math
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import structlog

from app.channel_tool.ads_api import AdsApiClient
from app.channel_tool.botfather import image_dimensions
from app.channel_tool.service import ToolError
from app.channel_tool.store import ChannelStore
from app.config import Settings

logger = structlog.get_logger(__name__)

_STATUS_LABELS = {
    "active": "投放中",
    "in_review": "审核中",
    "declined": "审核未通过",
    "ready_for_review": "待提交审核",
    "on_hold": "已搁置",
    "stopped": "已停止",
}
_STATUS_ORDER = {
    "active": 0,
    "in_review": 1,
    "ready_for_review": 2,
    "declined": 3,
    "on_hold": 4,
    "stopped": 5,
}
_REVIEW_STATUSES = {"in_review", "declined", "ready_for_review", "on_hold"}
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_AD_CHANNEL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")
_AD_TITLE_MAX_BYTES = 128
_AD_TEXT_MAX = 160
_AD_URL_MAX = 256
_AD_PHOTO_MAX_BYTES = 5 * 1024 * 1024
_AD_PHOTO_SIZE = (640, 360)
_AD_CHANNEL_MAX = 20
AD_AUDIENCE_CHANNEL_MAX = 20
AD_RESOLVE_CHANNEL_MAX = 100
_CHANNEL_CACHE_SECONDS = 300.0
_CHANNEL_ERROR_MESSAGES = {
    "CHANNEL_TOO_SMALL": (
        "目标频道订阅人数不足 1000；Telegram Ads 要求投放频道至少有 "
        "1000 订阅者"
    ),
    "CHANNEL_ID_INVALID": "频道链接无效，请使用公开频道 @username",
    "CHANNEL_ID_UNKNOWN": "无法识别该频道，请先确认频道链接",
    "CHANNEL_NOT_FOUND": "找不到该频道，请确认它是公开频道",
    "CHANNEL_PRIVATE": "私有频道不能作为投流目标",
    "CHANNEL_BANNED": "该频道已被限制，不能作为投流目标",
}
_USER_TARGET_DEVICES = {"", "ios", "android", "mobile", "desktop"}
_COUNTRY_CODE_RE = re.compile(r"^[A-Z]{2}$")
_LANGUAGE_CODE_RE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")
_TARGET_OPTIONS_TTL_SECONDS = 3600.0
_TARGET_LOCATIONS_TTL_SECONDS = 300.0
_AD_BOT_MAX = 20
_BOT_ERROR_MESSAGES = {
    "BOT_ID_INVALID": "机器人链接无效，请使用 @username 或 t.me 机器人链接",
    "BOT_ID_UNKNOWN": "无法识别该机器人，请先确认机器人用户名",
    "BOT_NOT_FOUND": "找不到该机器人，请确认它是公开机器人",
    "BOT_PRIVATE": "私有机器人不能作为投流目标",
    "BOT_BANNED": "该机器人已被限制，不能作为投流目标",
}


def _target_list(raw: dict[str, Any], key: str, label: str) -> list[Any]:
    value = raw.get(key)
    if value is None or value == "":
        return []
    if not isinstance(value, list):
        raise ToolError(
            "PORTAL_TARGET_CONFIG_INVALID",
            f"{label}格式不正确",
            status=400,
        )
    return value


def _dedupe(values: list[Any]) -> list[Any]:
    seen: set[Any] = set()
    result: list[Any] = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result


def normalize_user_target(raw: Any) -> dict[str, Any]:
    """Validate and canonicalize a Telegram Ads ``users`` target payload."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "{}")
        except ValueError:
            raise ToolError(
                "PORTAL_TARGET_CONFIG_INVALID",
                "目标设置格式不正确",
                status=400,
            ) from None
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ToolError(
            "PORTAL_TARGET_CONFIG_INVALID",
            "目标设置格式不正确",
            status=400,
        )

    countries: list[str] = []
    for item in _target_list(raw, "country_codes", "目标国家"):
        code = str(item or "").strip().upper()
        if not _COUNTRY_CODE_RE.fullmatch(code):
            raise ToolError(
                "PORTAL_TARGET_INVALID",
                f"目标国家代码无效：{item}",
                status=400,
            )
        countries.append(code)
    countries = _dedupe(countries)
    if not countries:
        raise ToolError(
            "PORTAL_TARGET_REQUIRED",
            "请选择至少一个目标国家/地区",
            status=400,
        )
    if len(countries) > 8:
        raise ToolError(
            "PORTAL_TARGET_LIMIT",
            "目标国家/地区最多选择 8 个",
            status=400,
        )

    location_ids: list[int] = []
    for item in _target_list(raw, "location_ids", "目标地区"):
        try:
            value = int(item)
        except (TypeError, ValueError):
            raise ToolError(
                "PORTAL_TARGET_INVALID",
                "目标地区格式不正确",
                status=400,
            ) from None
        if value <= 0:
            raise ToolError(
                "PORTAL_TARGET_INVALID",
                "目标地区格式不正确",
                status=400,
            )
        location_ids.append(value)
    location_ids = _dedupe(location_ids)
    if len(location_ids) > 20:
        raise ToolError(
            "PORTAL_TARGET_LIMIT",
            "目标地区最多选择 20 个",
            status=400,
        )
    if location_ids and len(countries) != 1:
        raise ToolError(
            "PORTAL_TARGET_LOCATION_COUNTRY",
            "选择目标地区时只能选择 1 个国家/地区",
            status=400,
        )

    languages: list[str] = []
    for item in _target_list(raw, "language_codes", "目标语言"):
        code = str(item or "").strip()
        if not _LANGUAGE_CODE_RE.fullmatch(code):
            raise ToolError(
                "PORTAL_TARGET_INVALID",
                f"目标语言代码无效：{item}",
                status=400,
            )
        languages.append(code)
    languages = _dedupe(languages)
    if len(languages) > 8:
        raise ToolError(
            "PORTAL_TARGET_LIMIT",
            "目标语言最多选择 8 个",
            status=400,
        )

    def parse_topics(key: str, label: str) -> list[int]:
        values: list[int] = []
        for item in _target_list(raw, key, label):
            try:
                value = int(item)
            except (TypeError, ValueError):
                raise ToolError(
                    "PORTAL_TARGET_INVALID",
                    f"{label}格式不正确",
                    status=400,
                ) from None
            if value <= 0:
                raise ToolError(
                    "PORTAL_TARGET_INVALID",
                    f"{label}格式不正确",
                    status=400,
                )
            values.append(value)
        return _dedupe(values)

    topic_ids = parse_topics("topic_ids", "兴趣主题")
    exclude_topic_ids = parse_topics("exclude_topic_ids", "排除兴趣")
    if len(topic_ids) + len(exclude_topic_ids) > 20:
        raise ToolError(
            "PORTAL_TARGET_LIMIT",
            "兴趣主题与排除兴趣合计最多 20 个",
            status=400,
        )
    if set(topic_ids) & set(exclude_topic_ids):
        raise ToolError(
            "PORTAL_TARGET_INVALID",
            "同一兴趣主题不能同时选择和排除",
            status=400,
        )

    def parse_channels(key: str, label: str) -> list[str]:
        values: list[str] = []
        for item in _target_list(raw, key, label):
            try:
                values.append(parse_target_channel(str(item or "")))
            except ToolError as exc:
                raise ToolError(
                    "PORTAL_TARGET_INVALID",
                    f"{label}：{exc.message}",
                    status=400,
                ) from None
        return _dedupe(values)

    channel_ids = parse_channels("channel_ids", "目标频道受众")
    exclude_channel_ids = parse_channels(
        "exclude_channel_ids", "排除频道受众"
    )
    if (
        len(channel_ids) + len(exclude_channel_ids)
        > AD_AUDIENCE_CHANNEL_MAX
    ):
        raise ToolError(
            "PORTAL_TARGET_LIMIT",
            f"频道受众与排除频道合计最多 {AD_AUDIENCE_CHANNEL_MAX} 个",
            status=400,
        )
    if set(channel_ids) & set(exclude_channel_ids):
        raise ToolError(
            "PORTAL_TARGET_INVALID",
            "同一频道受众不能同时选择和排除",
            status=400,
        )

    device = str(raw.get("device") or "").strip().lower()
    if device not in _USER_TARGET_DEVICES:
        raise ToolError(
            "PORTAL_TARGET_INVALID",
            "不支持的设备类型",
            status=400,
        )
    political_only = bool(raw.get("political_channels_only"))
    exclude_political = bool(raw.get("exclude_political_channels"))
    if political_only and exclude_political:
        raise ToolError(
            "PORTAL_TARGET_INVALID",
            "不能同时选择仅政治频道和排除政治频道",
            status=400,
        )

    return {
        "country_codes": countries,
        "location_ids": location_ids,
        "language_codes": languages,
        "topic_ids": topic_ids,
        "exclude_topic_ids": exclude_topic_ids,
        "intersect_topics": bool(raw.get("intersect_topics")),
        "channel_ids": channel_ids,
        "exclude_channel_ids": exclude_channel_ids,
        "device": device,
        "exclude_political_channels": exclude_political,
        "political_channels_only": political_only,
    }


def normalize_bot_target(raw: Any) -> dict[str, Any]:
    """Validate and canonicalize a Telegram Ads ``bots`` target payload."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "{}")
        except ValueError:
            raise ToolError(
                "PORTAL_TARGET_CONFIG_INVALID",
                "目标设置格式不正确",
                status=400,
            ) from None
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ToolError(
            "PORTAL_TARGET_CONFIG_INVALID",
            "目标设置格式不正确",
            status=400,
        )
    raw_bots = raw.get("bot_ids")
    if raw_bots is None or raw_bots == "":
        raw_bots = []
    if not isinstance(raw_bots, list):
        raise ToolError(
            "PORTAL_TARGET_CONFIG_INVALID",
            "目标机器人格式不正确",
            status=400,
        )
    bots: list[str] = []
    for item in raw_bots:
        try:
            bots.append(parse_target_bot(str(item or "")))
        except ToolError as exc:
            raise ToolError(
                "PORTAL_TARGET_INVALID",
                exc.message,
                status=400,
            ) from None
    bots = _dedupe(bots)
    if not bots:
        raise ToolError(
            "PORTAL_TARGET_REQUIRED",
            "请填写并解析至少一个目标机器人",
            status=400,
        )
    if len(bots) > _AD_BOT_MAX:
        raise ToolError(
            "PORTAL_TARGET_LIMIT",
            f"目标机器人最多 {_AD_BOT_MAX} 个",
            status=400,
        )
    return {"bot_ids": bots}


def build_user_target_payload(config: dict[str, Any]) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "type": "users",
        "country_codes": list(config.get("country_codes") or []),
    }
    for key in (
        "location_ids",
        "language_codes",
        "topic_ids",
        "exclude_topic_ids",
        "channel_ids",
        "exclude_channel_ids",
    ):
        values = config.get(key) or []
        if values:
            payload[key] = list(values)
    if config.get("intersect_topics"):
        payload["intersect_topics"] = True
    if config.get("device"):
        payload["device"] = config["device"]
    if config.get("exclude_political_channels"):
        payload["exclude_political_channels"] = True
    if config.get("political_channels_only"):
        payload["political_channels_only"] = True
    return payload


@dataclass(frozen=True)
class AdsAccount:
    account_id: str
    title: str
    currency: str
    spent_budget: float
    remaining_budget: float
    ads_budget: float
    token_row_id: int
    token_label: str
    is_primary: bool
    token: str

    def public(self) -> dict[str, Any]:
        return {
            "account_id": self.account_id,
            "title": self.title,
            "currency": self.currency,
            "spent_budget": self.spent_budget,
            "remaining_budget": self.remaining_budget,
            "ads_budget": self.ads_budget,
            "token_id": self.token_row_id,
            "token_label": self.token_label,
            "is_primary": self.is_primary,
        }


class AdsService:
    """Loads Ads API tokens, discovers their ad accounts and aggregates ads."""

    def __init__(
        self,
        settings: Settings,
        store: ChannelStore,
        api: AdsApiClient | None = None,
        *,
        profile_resolver: (
            Callable[[str], Awaitable[dict[str, Any]]] | None
        ) = None,
        cache_seconds: float = 60.0,
    ) -> None:
        self._settings = settings
        self._store = store
        self._api = api or AdsApiClient(
            proxy=settings.telegram_ads_proxy or settings.telegram_proxy
        )
        self._profile_resolver = profile_resolver
        self._cache_seconds = cache_seconds
        self._cache_at = 0.0
        self._cache_accounts: list[AdsAccount] = []
        self._cache_errors: list[dict[str, Any]] = []
        self._channel_cache: dict[
            tuple[str, str, bool], tuple[float, dict[str, Any]]
        ] = {}
        self._bot_cache: dict[
            tuple[str, str], tuple[float, dict[str, Any]]
        ] = {}
        self._profile_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._target_options_cache: tuple[float, dict[str, Any]] | None = None
        self._target_locations_cache: dict[
            tuple[str, str], tuple[float, dict[str, Any]]
        ] = {}
        self._lock = asyncio.Lock()

    async def close(self) -> None:
        await self._api.close()

    # ---- tokens ----------------------------------------------------------

    async def list_tokens(self) -> list[dict[str, Any]]:
        rows = await self._store.list_ads_tokens()
        return [self._public_token(row) for row in rows]

    async def add_token(self, token: str, label: str = "") -> dict[str, Any]:
        clean_token = (token or "").strip()
        if not clean_token:
            raise ToolError(
                "ADS_TOKEN_REQUIRED",
                "请输入 Telegram Ads API token",
                status=400,
            )
        if len(clean_token) > 4096:
            raise ToolError(
                "ADS_TOKEN_INVALID",
                "API token 长度不正确",
                status=400,
            )
        current = await self._api.get_current_account(clean_token)
        if not current:
            raise ToolError(
                "ADS_ACCOUNT_EMPTY",
                "该 token 没有返回广告账号信息",
                status=502,
            )
        account_id = str(current.get("account_id") or "")
        title = str(current.get("title") or "")
        currency = str(current.get("currency") or "")
        clean_label = (label or "").strip()[:64]
        row = await self._store.save_ads_token(
            token=clean_token,
            label=clean_label,
            account_id=account_id,
            account_title=title,
            currency=currency,
        )
        await self._invalidate()
        return self._public_token(row)

    async def update_token(
        self, token_row_id: int, token: str = "", label: str = ""
    ) -> dict[str, Any]:
        existing = await self._store.get_ads_token(token_row_id)
        if existing is None:
            raise ToolError("ADS_TOKEN_NOT_FOUND", "Ads token 不存在", status=404)
        clean_token = (token or "").strip()
        clean_label = (label or "").strip()[:64]
        if not clean_token:
            row = await self._store.update_ads_token(
                token_row_id, label=clean_label
            )
            await self._invalidate()
            assert row is not None
            return self._public_token(row)
        if len(clean_token) > 4096:
            raise ToolError(
                "ADS_TOKEN_INVALID",
                "API token 长度不正确",
                status=400,
            )
        current = await self._api.get_current_account(clean_token)
        if not current:
            raise ToolError(
                "ADS_ACCOUNT_EMPTY",
                "该 token 没有返回广告账号信息",
                status=502,
            )
        try:
            row = await self._store.update_ads_token(
                token_row_id,
                token=clean_token,
                label=clean_label,
                account_id=str(current.get("account_id") or ""),
                account_title=str(current.get("title") or ""),
                currency=str(current.get("currency") or ""),
            )
        except Exception as exc:  # noqa: BLE001 - map the unique-token race
            if "UNIQUE" in str(exc).upper():
                raise ToolError(
                    "ADS_TOKEN_EXISTS",
                    "该 token 已存在于其他投流账号",
                    status=409,
                ) from None
            raise
        await self._invalidate()
        assert row is not None
        return self._public_token(row)

    async def delete_token(self, token_row_id: int) -> None:
        row = await self._store.get_ads_token(token_row_id)
        if row is None:
            raise ToolError("ADS_TOKEN_NOT_FOUND", "Ads token 不存在", status=404)
        await self._store.delete_ads_token(token_row_id)
        await self._invalidate()

    async def _invalidate(self) -> None:
        self._cache_at = 0.0
        self._cache_accounts = []
        self._cache_errors = []
        self._channel_cache.clear()
        self._bot_cache.clear()
        self._target_options_cache = None
        self._target_locations_cache.clear()

    # ---- target metadata / user targeting --------------------------------

    async def _catalog_accounts(self) -> list[AdsAccount]:
        accounts, _ = await self.list_accounts()
        return [account for account in accounts if account.token]

    async def _first_catalog_account(self) -> AdsAccount:
        accounts = await self._catalog_accounts()
        if not accounts:
            raise ToolError(
                "PORTAL_NO_ADS_ACCOUNT",
                "暂无可用的投流账号，请联系管理员",
                status=409,
            )
        return accounts[0]

    async def target_options(self, *, force: bool = False) -> dict[str, Any]:
        """Return cached countries/languages/topics for user targeting."""
        now = time.monotonic()
        cached = self._target_options_cache
        if (
            cached is not None
            and not force
            and now - cached[0] < _TARGET_OPTIONS_TTL_SECONDS
        ):
            return copy.deepcopy(cached[1])
        accounts = await self._catalog_accounts()
        if not accounts:
            raise ToolError(
                "PORTAL_NO_ADS_ACCOUNT",
                "暂无可用的投流账号，请联系管理员",
                status=409,
            )
        last_error: ToolError | None = None
        languages_raw: list[dict[str, Any]] = []
        topics_raw: list[dict[str, Any]] = []
        countries_raw: list[dict[str, Any]] = []
        for account in accounts:
            try:
                languages_raw = await self._api.get_target_languages_list(
                    account.token
                )
                topics_raw = await self._api.get_target_topics_list(
                    account.token
                )
                countries_raw = await self._api.get_target_countries_list(
                    account.token
                )
                break
            except ToolError as exc:
                last_error = exc
        else:
            if last_error is not None:
                raise last_error
            raise ToolError(
                "ADS_API_ERROR",
                "无法读取 Telegram Ads 定向选项",
                status=502,
            )

        language_map: dict[str, dict[str, Any]] = {}
        for item in languages_raw:
            code = str(
                item.get("language_code") or item.get("code") or ""
            ).strip()
            name = str(item.get("name") or code).strip()
            if code:
                language_map.setdefault(
                    code.casefold(), {"code": code, "name": name}
                )
        topic_map: dict[int, dict[str, Any]] = {}
        for item in topics_raw:
            try:
                topic_id = int(item.get("topic_id") or item.get("id") or 0)
            except (TypeError, ValueError):
                topic_id = 0
            if topic_id > 0:
                topic_map.setdefault(
                    topic_id,
                    {
                        "id": topic_id,
                        "name": str(item.get("name") or topic_id).strip(),
                    },
                )
        country_map: dict[str, dict[str, Any]] = {}
        for item in countries_raw:
            code = str(
                item.get("country_code") or item.get("code") or ""
            ).strip().upper()
            if code:
                country_map.setdefault(
                    code,
                    {
                        "code": code,
                        "name": str(item.get("name") or code).strip(),
                    },
                )
        data = {
            "countries": sorted(
                country_map.values(),
                key=lambda value: (
                    0 if value["code"] == "CN" else 1,
                    value["name"].casefold(),
                ),
            ),
            "languages": sorted(
                language_map.values(),
                key=lambda value: (
                    {"zh-hans": 0, "zh-hant": 1, "zh": 2}.get(
                        value["code"].casefold(), 3
                    ),
                    value["name"].casefold(),
                ),
            ),
            "topics": sorted(
                topic_map.values(), key=lambda value: value["name"].casefold()
            ),
        }
        self._target_options_cache = (now, data)
        return copy.deepcopy(data)

    async def search_target_locations(
        self, country_code: str, query: str
    ) -> dict[str, Any]:
        country = str(country_code or "").strip().upper()
        if not _COUNTRY_CODE_RE.fullmatch(country):
            raise ToolError(
                "PORTAL_TARGET_INVALID",
                "请选择有效的目标国家/地区",
                status=400,
            )
        clean_query = " ".join(str(query or "").split())
        if len(clean_query) < 3:
            raise ToolError(
                "PORTAL_LOCATION_QUERY",
                "请输入至少 3 个字符搜索城市/地区",
                status=400,
            )
        key = (country, clean_query.casefold())
        now = time.monotonic()
        cached = self._target_locations_cache.get(key)
        if (
            cached is not None
            and now - cached[0] < _TARGET_LOCATIONS_TTL_SECONDS
        ):
            return copy.deepcopy(cached[1])
        account = await self._first_catalog_account()
        raw = await self._api.get_target_locations(
            account.token,
            country_code=country,
            query=clean_query,
            limit=20,
        )
        locations: list[dict[str, Any]] = []
        for item in raw.get("locations") or []:
            if not isinstance(item, dict):
                continue
            try:
                location_id = int(item.get("location_id") or 0)
            except (TypeError, ValueError):
                location_id = 0
            if location_id <= 0:
                continue
            entry: dict[str, Any] = {
                "location_id": location_id,
                "name": str(item.get("name") or location_id),
                "country_code": str(
                    item.get("country_code") or country
                ).upper(),
            }
            if item.get("region"):
                entry["region"] = str(item["region"])
            locations.append(entry)
        data = {
            "locations": locations,
            "total_count": int(raw.get("total_count") or len(locations) or 0),
            "next_offset": str(raw.get("next_offset") or ""),
        }
        self._target_locations_cache[key] = (now, data)
        return copy.deepcopy(data)

    async def prepare_user_target(self, raw: Any) -> dict[str, Any]:
        """Validate a users target, attach labels and resolve locations."""
        config = normalize_user_target(raw)
        options = await self.target_options()
        country_map = {
            item["code"]: item for item in options["countries"]
        }
        language_map = {
            item["code"].casefold(): item
            for item in options["languages"]
        }
        topic_map = {int(item["id"]): item for item in options["topics"]}

        missing_countries = [
            code
            for code in config["country_codes"]
            if code not in country_map
        ]
        if missing_countries:
            raise ToolError(
                "PORTAL_TARGET_INVALID",
                f"无效的目标国家/地区：{', '.join(missing_countries)}",
                status=400,
            )
        canonical_languages: list[str] = []
        missing_languages: list[str] = []
        for code in config["language_codes"]:
            item = language_map.get(code.casefold())
            if item is None:
                missing_languages.append(code)
            else:
                canonical_languages.append(str(item["code"]))
        if missing_languages:
            raise ToolError(
                "PORTAL_TARGET_INVALID",
                f"无效的目标语言：{', '.join(missing_languages)}",
                status=400,
            )
        config["language_codes"] = canonical_languages
        missing_topics = [
            str(topic_id)
            for topic_id in (*config["topic_ids"], *config["exclude_topic_ids"])
            if topic_id not in topic_map
        ]
        if missing_topics:
            raise ToolError(
                "PORTAL_TARGET_INVALID",
                f"无效的兴趣主题：{', '.join(missing_topics)}",
                status=400,
            )

        locations: list[dict[str, Any]] = []
        if config["location_ids"]:
            account = await self._first_catalog_account()
            try:
                raw_locations = await self._api.get_target_locations_by_id(
                    account.token, config["location_ids"]
                )
            except ToolError as exc:
                raise ToolError(
                    "PORTAL_TARGET_INVALID",
                    f"目标地区解析失败：{exc.message}",
                    status=400,
                ) from None
            by_id: dict[int, dict[str, Any]] = {}
            for item in raw_locations:
                try:
                    location_id = int(item.get("location_id") or 0)
                except (TypeError, ValueError):
                    location_id = 0
                if location_id:
                    by_id[location_id] = item
            missing_locations = [
                str(location_id)
                for location_id in config["location_ids"]
                if location_id not in by_id
            ]
            if missing_locations:
                raise ToolError(
                    "PORTAL_TARGET_INVALID",
                    f"无效的目标地区：{', '.join(missing_locations)}",
                    status=400,
                )
            for location_id in config["location_ids"]:
                item = by_id[location_id]
                loc_country = str(
                    item.get("country_code") or ""
                ).strip().upper()
                if loc_country != config["country_codes"][0]:
                    raise ToolError(
                        "PORTAL_TARGET_LOCATION_COUNTRY",
                        "所选地区必须属于同一个国家/地区",
                        status=400,
                    )
                entry: dict[str, Any] = {
                    "location_id": location_id,
                    "name": str(item.get("name") or location_id),
                    "country_code": loc_country,
                }
                if item.get("region"):
                    entry["region"] = str(item["region"])
                locations.append(entry)
        config["locations"] = locations
        config["labels"] = {
            "countries": [
                {
                    "code": code,
                    "name": str(country_map[code].get("name") or code),
                }
                for code in config["country_codes"]
            ],
            "languages": [
                {
                    "code": code,
                    "name": str(
                        language_map[code.casefold()].get("name") or code
                    ),
                }
                for code in config["language_codes"]
            ],
            "topics": [
                {
                    "id": topic_id,
                    "name": str(topic_map[topic_id].get("name") or topic_id),
                }
                for topic_id in config["topic_ids"]
            ],
            "exclude_topics": [
                {
                    "id": topic_id,
                    "name": str(topic_map[topic_id].get("name") or topic_id),
                }
                for topic_id in config["exclude_topic_ids"]
            ],
        }
        return config

    @staticmethod
    def _bot_error(bot: str, exc: ToolError) -> dict[str, Any]:
        api_code = ""
        if isinstance(exc.details, dict):
            api_code = str(exc.details.get("api_code") or "")
        message = (
            _BOT_ERROR_MESSAGES.get(api_code)
            or _BOT_ERROR_MESSAGES.get(exc.code)
            or exc.message
        )
        return {
            "bot": bot,
            "channel": bot,
            "code": api_code or exc.code,
            "message": message,
        }

    async def _resolve_target_bot(
        self, account: AdsAccount, bot: str, now: float
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        key = (account.account_id, bot.lower())
        cached = self._bot_cache.get(key)
        if cached is not None and now - cached[0] < _CHANNEL_CACHE_SECONDS:
            return dict(cached[1]), None
        try:
            raw = await self._api.get_target_bot(account.token, bot)
        except ToolError as exc:
            return None, self._bot_error(bot, exc)
        bot_id = _as_int(raw.get("bot_id"))
        if not bot_id:
            return None, {
                "bot": bot,
                "channel": bot,
                "code": "BOT_NOT_FOUND",
                "message": "Telegram Ads API 没有返回机器人信息",
            }
        username = str(raw.get("username") or bot.lstrip("@")).lstrip("@")
        handle = f"@{username}" if username else bot
        info = {
            "bot": handle,
            "channel": handle,
            "kind": "bot",
            "bot_id": bot_id,
            "title": str(raw.get("title") or handle),
            "username": username,
            "photo_url": str(raw.get("photo_url") or ""),
        }
        self._bot_cache[key] = (now, info)
        return dict(info), None

    async def resolve_bots(
        self, account_id: str, *, bot_links: str = ""
    ) -> dict[str, Any]:
        account = await self._resolve_account(account_id)
        bots = parse_target_bots(bot_links)
        now = time.monotonic()
        resolved = await asyncio.gather(
            *(
                self._resolve_target_bot(account, bot, now)
                for bot in bots
            )
        )
        targets_info = [
            info for info, _ in resolved if info is not None
        ]
        target_errors = [
            error for _, error in resolved if error is not None
        ]
        return {
            "targets": targets_info,
            "target_errors": target_errors,
            "resolved_at": datetime.now(UTC).isoformat(),
        }

    async def prepare_bot_target(self, raw: Any) -> dict[str, Any]:
        config = normalize_bot_target(raw)
        account = await self._first_catalog_account()
        now = time.monotonic()
        bots: list[dict[str, Any]] = []
        for bot in config["bot_ids"]:
            info, error = await self._resolve_target_bot(
                account, bot, now
            )
            if error is not None:
                raise ToolError(
                    "PORTAL_TARGET_INVALID",
                    f"目标机器人解析失败：{error.get('message') or bot}",
                    status=400,
                )
            assert info is not None
            bots.append(
                {
                    "bot_id": int(info.get("bot_id") or 0),
                    "username": str(info.get("username") or ""),
                    "title": str(info.get("title") or ""),
                    "photo_url": str(info.get("photo_url") or ""),
                }
            )
        config["bots"] = bots
        return config

    @staticmethod
    def _public_token(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "label": str(row.get("label") or ""),
            "account_id": str(row.get("account_id") or ""),
            "account_title": str(row.get("account_title") or ""),
            "currency": str(row.get("currency") or ""),
            "last_error": row.get("last_error"),
            "last_checked_at": row.get("last_checked_at"),
            "created_at": row.get("created_at"),
        }

    # ---- accounts --------------------------------------------------------

    async def list_accounts(
        self, *, force: bool = False
    ) -> tuple[list[AdsAccount], list[dict[str, Any]]]:
        now = time.monotonic()
        if (
            not force
            and self._cache_at
            and now - self._cache_at < self._cache_seconds
        ):
            return list(self._cache_accounts), list(self._cache_errors)

        async with self._lock:
            if (
                not force
                and self._cache_at
                and now - self._cache_at < self._cache_seconds
            ):
                return list(self._cache_accounts), list(self._cache_errors)

            rows = await self._store.list_ads_tokens()
            results = await asyncio.gather(
                *(self._load_token_accounts(row) for row in rows)
            )
            accounts: list[AdsAccount] = []
            errors: list[dict[str, Any]] = []
            for token_accounts, token_errors in results:
                accounts.extend(token_accounts)
                errors.extend(token_errors)

            chosen: dict[str, AdsAccount] = {}
            for account in accounts:
                existing = chosen.get(account.account_id)
                if existing is None or (
                    account.is_primary and not existing.is_primary
                ):
                    chosen[account.account_id] = account

            self._cache_accounts = sorted(
                chosen.values(), key=lambda item: item.title.lower()
            )
            self._cache_errors = errors
            self._cache_at = time.monotonic()
            return list(self._cache_accounts), list(self._cache_errors)

    async def _load_token_accounts(
        self, row: dict[str, Any]
    ) -> tuple[list[AdsAccount], list[dict[str, Any]]]:
        token = str(row.get("token") or "")
        token_row_id = int(row["id"])
        label = (
            str(row.get("label") or "").strip()
            or str(row.get("account_title") or "").strip()
            or f"Token #{token_row_id}"
        )
        errors: list[dict[str, Any]] = []
        try:
            current = await self._api.get_current_account(token)
        except ToolError as exc:
            await self._store.update_ads_token_check(
                token_row_id,
                last_error=exc.message,
            )
            errors.append(
                {
                    "token_id": token_row_id,
                    "token_label": label,
                    "code": exc.code,
                    "message": exc.message,
                }
            )
            return [], errors

        related: list[dict[str, Any]] = []
        try:
            related = await self._api.get_related_accounts(token)
        except ToolError as exc:
            # Non-agency advertiser accounts cannot list related accounts;
            # the primary account is still perfectly usable.
            if exc.code not in {"ADS_FORBIDDEN", "ADS_MAIN_ACCOUNT_REQUIRED"}:
                errors.append(
                    {
                        "token_id": token_row_id,
                        "token_label": label,
                        "code": exc.code,
                        "message": f"关联账号读取失败：{exc.message}",
                    }
                )

        accounts = [self._account(current, row, label, True)]
        for item in related:
            account_id = str(item.get("account_id") or "")
            if account_id and account_id != accounts[0].account_id:
                accounts.append(self._account(item, row, label, False))

        primary = accounts[0]
        await self._store.update_ads_token_check(
            token_row_id,
            account_id=primary.account_id,
            account_title=primary.title,
            currency=primary.currency,
            last_error=None,
        )
        return accounts, errors

    @staticmethod
    def _account(
        item: dict[str, Any],
        token_row: dict[str, Any],
        label: str,
        is_primary: bool,
    ) -> AdsAccount:
        return AdsAccount(
            account_id=str(item.get("account_id") or ""),
            title=str(item.get("title") or "")
            or str(token_row.get("account_title") or "")
            or f"Account {item.get('account_id')}",
            currency=str(item.get("currency") or ""),
            spent_budget=_as_float(item.get("spent_budget")),
            remaining_budget=_as_float(item.get("remaining_budget")),
            ads_budget=_as_float(item.get("ads_budget")),
            token_row_id=int(token_row["id"]),
            token_label=label,
            is_primary=is_primary,
            token=str(token_row.get("token") or ""),
        )

    # ---- overview --------------------------------------------------------

    async def overview(
        self,
        *,
        force: bool = False,
        account_ids: set[str] | None = None,
    ) -> dict[str, Any]:
        accounts, account_errors = await self.list_accounts(force=force)
        selected = [
            account
            for account in accounts
            if account_ids is None or account.account_id in account_ids
        ]

        semaphore = asyncio.Semaphore(4)

        async def fetch(
            account: AdsAccount,
        ) -> tuple[
            AdsAccount,
            list[dict[str, Any]],
            bool,
            dict[str, Any] | None,
        ]:
            async with semaphore:
                try:
                    raw_ads, truncated = await self._api.get_ads(
                        account.token, account.account_id
                    )
                    return account, raw_ads, truncated, None
                except ToolError as exc:
                    return account, [], False, {
                        "token_id": account.token_row_id,
                        "token_label": account.token_label,
                        "account_id": account.account_id,
                        "account_title": account.title,
                        "code": exc.code,
                        "message": exc.message,
                    }

        results = await asyncio.gather(*(fetch(account) for account in selected))
        ads: list[dict[str, Any]] = []
        errors = list(account_errors)
        truncated: list[dict[str, Any]] = []
        for account, raw_ads, was_truncated, error in results:
            if error is not None:
                errors.append(error)
                continue
            ads.extend(
                self._ad(item, account) for item in raw_ads
            )
            if was_truncated:
                truncated.append(
                    {
                        "account_id": account.account_id,
                        "account_title": account.title,
                    }
                )

        ads.sort(
            key=lambda item: (
                _STATUS_ORDER.get(str(item["status"]), 99),
                -int(item.get("created_date") or 0),
            )
        )
        review = [item for item in ads if item["status"] in _REVIEW_STATUSES]
        summary = self._summary(accounts, selected, ads)
        return {
            "accounts": [account.public() for account in accounts],
            "ads": ads,
            "review": review,
            "summary": summary,
            "errors": errors,
            "truncated": truncated,
            "fetched_at": datetime.now(UTC).isoformat(),
        }

    @staticmethod
    def _ad(item: dict[str, Any], account: AdsAccount) -> dict[str, Any]:
        status = str(item.get("status") or "")
        decline_raw = item.get("decline_reason")
        decline: dict[str, str] | None = None
        photo_raw = item.get("photo")
        photo: dict[str, str] | None = None
        if isinstance(photo_raw, dict):
            photo_url = str(photo_raw.get("photo_url") or "").strip()
            if photo_url:
                photo = {
                    "photo_id": str(photo_raw.get("photo_id") or ""),
                    "photo_url": photo_url,
                }
        if isinstance(decline_raw, dict):
            description = _plain_text(str(decline_raw.get("description_html") or ""))
            text = str(decline_raw.get("text") or "").strip()
            if text or description:
                decline = {
                    "text": text,
                    "description": description,
                }
        return {
            "ad_id": _as_int(item.get("ad_id")),
            "account_id": account.account_id,
            "account_title": account.title,
            "token_id": account.token_row_id,
            "currency": str(item.get("currency") or account.currency or ""),
            "title": str(item.get("title") or ""),
            "text": str(item.get("text") or ""),
            "status": status,
            "budget_known": all(
                _as_optional_float(item.get(key)) is not None
                for key in ("spent_budget", "remaining_budget")
            ),
            "status_label": _STATUS_LABELS.get(status, status or "未知"),
            "decline_reason": decline,
            "photo": photo,
            "promote_url": str(item.get("promote_url") or ""),
            "cpm": _as_float(item.get("cpm")),
            "impression_frequency": _as_optional_int(
                item.get("impression_frequency")
            ),
            "show_userpic": bool(item.get("show_userpic")),
            "views": _as_int(item.get("views")),
            "opens": _as_int(item.get("opens")),
            "clicks": _as_int(item.get("clicks")),
            "actions": _as_int(item.get("actions")),
            "action_type": item.get("action_type"),
            "spent_budget": _as_float(item.get("spent_budget")),
            "remaining_budget": _as_float(item.get("remaining_budget")),
            "daily_spent_budget": _as_optional_float(
                item.get("daily_spent_budget")
            ),
            "daily_budget_limit": _as_optional_float(
                item.get("daily_budget_limit")
            ),
            "is_paused": bool(item.get("is_paused")),
            "created_date": _as_int(item.get("created_date")),
            "activate_date": _as_optional_int(item.get("activate_date")),
            "deactivate_date": _as_optional_int(item.get("deactivate_date")),
        }

    @staticmethod
    def _summary(
        accounts: list[AdsAccount],
        selected: list[AdsAccount],
        ads: list[dict[str, Any]],
    ) -> dict[str, Any]:
        counts: dict[str, int] = {}
        review_count = 0
        views = 0
        clicks = 0
        opens = 0
        actions = 0
        spent_by_currency: dict[str, float] = {}
        balance_by_currency: dict[str, float] = {}
        remaining_by_currency: dict[str, float] = {}
        for ad in ads:
            status = str(ad["status"])
            counts[status] = counts.get(status, 0) + 1
            if status in _REVIEW_STATUSES:
                review_count += 1
            views += int(ad.get("views") or 0)
            clicks += int(ad.get("clicks") or 0)
            opens += int(ad.get("opens") or 0)
            actions += int(ad.get("actions") or 0)
            currency = str(ad.get("currency") or "")
            spent_by_currency[currency] = spent_by_currency.get(
                currency, 0.0
            ) + float(ad.get("spent_budget") or 0)
            remaining_by_currency[currency] = remaining_by_currency.get(
                currency, 0.0
            ) + float(ad.get("remaining_budget") or 0)
        for account in selected:
            currency = account.currency
            balance_by_currency[currency] = balance_by_currency.get(
                currency, 0.0
            ) + float(account.remaining_budget or 0)
            remaining_by_currency.setdefault(currency, 0.0)
        return {
            "account_count": len(accounts),
            "selected_account_count": len(selected),
            "ad_count": len(ads),
            "review_count": review_count,
            "status_counts": counts,
            "views": views,
            "clicks": clicks,
            "opens": opens,
            "actions": actions,
            "spent_by_currency": spent_by_currency,
            "balance_by_currency": balance_by_currency,
            "remaining_by_currency": remaining_by_currency,
        }

    # ---- target / promoted channel lookup -------------------------------

    async def resolve_profile(self, ref: str) -> dict[str, Any] | None:
        """Resolve a public channel, bot or user through a linked account.

        Used by the portal when an administrator adds a promotion link that
        is not yet present in the local channel/bot tables.  The returned
        ``id`` is the stable Telegram entity ID.
        """
        if self._profile_resolver is None:
            return None
        profile = await self._profile_resolver(ref)
        return profile if isinstance(profile, dict) else None

    async def resolve_channels(
        self,
        account_id: str,
        *,
        promote_url: str = "",
        channel_links: str = "",
        for_excluding: bool = False,
        max_channels: int = _AD_CHANNEL_MAX,
    ) -> dict[str, Any]:
        """Resolve the promoted object and every target channel.

        Target channels use the official ``getTargetChannel`` eligibility
        check (public channels with at least 1000 subscribers).  The promoted
        link may be a channel or a bot and uses a connected Telegram account
        for its name/avatar, so a small promoted channel and bot links work.
        """
        account = await self._resolve_account(account_id)
        targets = (
            parse_target_channels(channel_links, max_count=max_channels)
            if (channel_links or "").strip()
            else []
        )
        now = time.monotonic()
        resolved_targets = await asyncio.gather(
            *(
                self._resolve_target_channel(
                    account, channel, now, for_excluding=for_excluding
                )
                for channel in targets
            )
        )
        targets_info = [
            info for info, _ in resolved_targets if info is not None
        ]
        target_errors = [
            error for _, error in resolved_targets if error is not None
        ]

        promote_ref = _promote_channel(promote_url)
        promote, promote_error = await self._resolve_promote_profile(
            account, promote_ref, now
        )
        return {
            "promote": promote,
            "promote_error": promote_error,
            "targets": targets_info,
            "target_errors": target_errors,
            "resolved_at": datetime.now(UTC).isoformat(),
        }

    async def _resolve_target_channel(
        self,
        account: AdsAccount,
        channel: str,
        now: float,
        *,
        for_excluding: bool = False,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        key = (account.account_id, channel.lower(), for_excluding)
        cached = self._channel_cache.get(key)
        if cached is not None and now - cached[0] < _CHANNEL_CACHE_SECONDS:
            return dict(cached[1]), None
        try:
            if for_excluding:
                raw = await self._api.get_target_channel(
                    account.token, channel, for_excluding=True
                )
            else:
                raw = await self._api.get_target_channel(account.token, channel)
        except ToolError as exc:
            return None, self._channel_error(channel, exc)
        channel_id = _as_int(raw.get("channel_id"))
        if not channel_id:
            return None, {
                "channel": channel,
                "code": "CHANNEL_NOT_FOUND",
                "message": "Telegram Ads API 没有返回频道信息",
            }
        info = {
            "channel": channel,
            "kind": "channel",
            "channel_id": channel_id,
            "title": str(raw.get("title") or channel),
            "username": str(raw.get("username") or "").lstrip("@"),
            "photo_url": str(raw.get("photo_url") or ""),
        }
        self._channel_cache[key] = (now, info)
        return dict(info), None

    async def _resolve_promote_profile(
        self,
        account: AdsAccount,
        ref: str,
        now: float,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        if not ref:
            return None, None
        key = ref.lower()
        cached = self._profile_cache.get(key)
        if cached is not None and now - cached[0] < _CHANNEL_CACHE_SECONDS:
            return dict(cached[1]), None

        is_bot = key.endswith("bot")
        resolver_error: ToolError | None = None
        if self._profile_resolver is not None:
            try:
                profile = await self._profile_resolver(ref)
            except ToolError as exc:
                resolver_error = exc
            except Exception as exc:
                resolver_error = ToolError(
                    "PROMOTE_PROFILE_FAILED",
                    f"推广链接解析失败：{type(exc).__name__}",
                    status=502,
                )
            else:
                if profile:
                    info = {
                        "channel": ref,
                        "kind": str(
                            profile.get("kind")
                            or ("bot" if is_bot else "channel")
                        ),
                        "channel_id": 0,
                        "title": str(profile.get("title") or ref),
                        "username": str(
                            profile.get("username") or ""
                        ).lstrip("@"),
                        "photo_url": str(profile.get("photo_url") or ""),
                    }
                    self._profile_cache[key] = (now, info)
                    return dict(info), None

        # A small promoted channel can still be resolved by Ads for its
        # metadata, though its avatar may be missing.  Bots have no useful
        # getTargetChannel fallback.
        if not is_bot:
            try:
                raw = await self._api.get_target_channel(
                    account.token, ref
                )
            except ToolError as exc:
                error = self._channel_error(ref, exc)
                if resolver_error is not None:
                    error = {
                        "channel": ref,
                        "code": resolver_error.code,
                        "message": resolver_error.message,
                    }
                return None, error
            channel_id = _as_int(raw.get("channel_id"))
            if channel_id:
                info = {
                    "channel": ref,
                    "kind": "channel",
                    "channel_id": channel_id,
                    "title": str(raw.get("title") or ref),
                    "username": str(raw.get("username") or "").lstrip("@"),
                    "photo_url": str(raw.get("photo_url") or ""),
                }
                self._profile_cache[key] = (now, info)
                return dict(info), None

        if resolver_error is not None:
            return None, {
                "channel": ref,
                "code": resolver_error.code,
                "message": resolver_error.message,
            }
        return None, {
            "channel": ref,
            "code": "PROMOTE_PROFILE_UNAVAILABLE",
            "message": (
                "未能解析推广机器人；预览将不显示头像，但可以正常创建"
                if is_bot
                else "未能解析推广链接；预览将不显示头像"
            ),
        }

    @staticmethod
    def _channel_error(channel: str, exc: ToolError) -> dict[str, Any]:
        api_code = ""
        if isinstance(exc.details, dict):
            api_code = str(exc.details.get("api_code") or "")
        message = (
            _CHANNEL_ERROR_MESSAGES.get(api_code)
            or _CHANNEL_ERROR_MESSAGES.get(exc.code)
            or exc.message
        )
        return {
            "channel": channel,
            "code": api_code or exc.code,
            "message": message,
        }

    async def fetch_channel_photo(self, url: str) -> tuple[bytes, str]:
        return await self._api.fetch_channel_photo(url)

    async def fetch_ad_photo(self, url: str) -> tuple[bytes, str]:
        return await self._api.fetch_ad_photo(url)

    # ---- create ----------------------------------------------------------

    async def create_ad(
        self,
        account_id: str,
        *,
        title: str,
        text: str,
        promote_url: str,
        cpm: float,
        initial_budget: float,
        channel_links: str = "",
        photo_data: bytes | None = None,
        show_userpic: bool = False,
        impression_frequency: int | None = None,
        is_paused: bool = False,
        submit_for_review: bool = True,
        target_type: str = "channels",
        target_config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        account = await self._resolve_account(account_id)
        clean_title = validate_single_line(
            (title or "").strip(), "广告标题"
        )
        clean_text = validate_single_line((text or "").strip(), "广告文案")
        clean_url = validate_ad_url(promote_url)
        if not clean_title:
            raise ToolError("ADS_TITLE_REQUIRED", "请填写广告标题", status=400)
        if len(clean_title.encode("utf-8")) > _AD_TITLE_MAX_BYTES:
            raise ToolError(
                "ADS_TITLE_TOO_LONG",
                "广告标题不能超过 128 字节（约 42 个汉字）",
                status=400,
            )
        if not clean_text:
            raise ToolError("ADS_TEXT_REQUIRED", "请填写广告文案", status=400)
        if len(clean_text) > _AD_TEXT_MAX:
            raise ToolError(
                "ADS_TEXT_TOO_LONG",
                "广告文案不能超过 160 个字符",
                status=400,
            )
        clean_target_type = (target_type or "channels").strip().lower()
        if clean_target_type not in {"channels", "users", "bots"}:
            raise ToolError(
                "ADS_TARGET_INVALID", "不支持的投放目标类型", status=400
            )
        target_payload: dict[str, Any] | None = None
        placement = "channel_post"
        if clean_target_type == "users":
            user_target = normalize_user_target(target_config or {})
            target_payload = build_user_target_payload(user_target)
            channels: list[str] = []
        elif clean_target_type == "bots":
            bot_target = normalize_bot_target(target_config or {})
            target_payload = {
                "type": "bots",
                "bot_ids": list(bot_target["bot_ids"]),
            }
            channels = []
            placement = "bot_banner"
        else:
            channels = parse_target_channels(channel_links)
        try:
            clean_cpm = float(cpm)
        except (TypeError, ValueError):
            raise ToolError("ADS_CPM_INVALID", "CPM 必须是数字", status=400) from None
        if clean_cpm <= 0:
            raise ToolError("ADS_CPM_INVALID", "CPM 必须大于 0", status=400)
        try:
            clean_budget = float(initial_budget)
        except (TypeError, ValueError):
            raise ToolError(
                "ADS_BUDGET_INVALID", "初始预算必须是数字", status=400
            ) from None
        if clean_budget < 0:
            raise ToolError(
                "ADS_BUDGET_INVALID", "初始预算不能为负数", status=400
            )
        if not is_paused and submit_for_review and clean_budget <= 0:
            raise ToolError(
                "ADS_BUDGET_REQUIRED",
                "要提交审核并开始投放，初始预算必须大于 0",
                status=400,
            )
        if impression_frequency is not None and not 1 <= impression_frequency <= 4:
            raise ToolError(
                "ADS_FREQUENCY_INVALID",
                "每日展示次数必须在 1–4 之间",
                status=400,
            )

        photo_id: str | None = None
        if photo_data:
            if len(photo_data) > _AD_PHOTO_MAX_BYTES:
                raise ToolError(
                    "ADS_PHOTO_TOO_LARGE",
                    "广告图片不能超过 5 MB",
                    status=400,
                )
            try:
                width, height, image_type = image_dimensions(photo_data)
            except ValueError:
                raise ToolError(
                    "ADS_PHOTO_FORMAT",
                    "广告图片必须是 JPG 或 PNG",
                    status=400,
                ) from None
            if (width, height) != _AD_PHOTO_SIZE:
                raise ToolError(
                    "ADS_PHOTO_SIZE",
                    f"广告图片尺寸必须是 640×360，当前图片为 {width}×{height}",
                    status=400,
                )
            try:
                uploaded = await self._api.upload_ad_photo(
                    account.token, account.account_id, photo_data, image_type=image_type,
                )
            except ToolError as exc:
                raise ToolError(
                    "ADS_PHOTO_UPLOAD_FAILED", f"广告图片上传失败：{exc.message}",
                    status=exc.status, wait_seconds=exc.wait_seconds,
                    details={**(exc.details or {}), "upload_error": exc.code},
                ) from None
            photo_id = str(uploaded.get("photo_id") or "")
            if not photo_id:
                raise ToolError(
                    "ADS_PHOTO_UPLOAD_FAILED",
                    "广告图片上传失败，请稍后重试",
                    status=502,
                )

        raw = await self._api.create_channel_ad(
            account.token,
            account.account_id,
            title=clean_title,
            text=clean_text,
            promote_url=clean_url,
            cpm=clean_cpm,
            channel_ids=channels,
            initial_budget=clean_budget,
            photo_id=photo_id,
            show_userpic=show_userpic and not photo_id,
            impression_frequency=impression_frequency,
            is_paused=is_paused,
            target=target_payload,
            placement=placement,
        )
        ad_id = _as_int(raw.get("ad_id"))
        if not ad_id:
            raise ToolError(
                "ADS_CREATE_FAILED",
                "Telegram Ads API 没有返回新广告 ID",
                status=502,
            )
        if clean_target_type == "channels":
            try:
                await self._store.save_admin_ad_targets(
                    account.account_id, ad_id, "\n".join(channels)
                )
            except Exception:  # noqa: BLE001 - target caching is best effort
                logger.warning(
                    "ads_target_save_failed",
                    account_id=account.account_id,
                    ad_id=ad_id,
                )
        status = str(raw.get("status") or "")
        if submit_for_review and status == "ready_for_review":
            raw = await self._api.submit_ad_for_review(
                account.token, account.account_id, ad_id
            )
        result = self._ad(raw, account)
        result["created"] = True
        return result

    # ---- actions ---------------------------------------------------------

    async def ad_action(
        self,
        account_id: str,
        ad_id: int,
        action: str,
    ) -> dict[str, Any]:
        actions = {
            "pause": "pause_ad",
            "resume": "resume_ad",
            "submit_review": "submit_ad_for_review",
        }
        method_name = actions.get(action)
        if method_name is None:
            raise ToolError("ADS_ACTION_UNKNOWN", "不支持的广告操作", status=400)
        if ad_id <= 0:
            raise ToolError("ADS_AD_INVALID", "广告 ID 不正确", status=400)

        account = await self._resolve_account(account_id)
        method = getattr(self._api, method_name)
        raw = await method(account.token, account.account_id, ad_id)
        if not raw:
            raise ToolError(
                "ADS_ACTION_FAILED",
                "Telegram Ads API 没有返回更新后的广告",
                status=502,
            )
        return self._ad(raw, account)

    async def get_ad_target_channels(
        self, account_id: str, ad_id: int
    ) -> list[str]:
        account = await self._resolve_account(account_id)
        channels = await self._api.get_ad_target_channels(
            account.token, account.account_id, ad_id
        )
        labels: list[str] = []
        for channel in channels:
            username = str(channel.get("username") or "").strip().lstrip("@")
            if username:
                labels.append(f"@{username}")
                continue
            title = str(channel.get("title") or "").strip()
            if title:
                labels.append(title)
                continue
            channel_id = _as_int(channel.get("channel_id"))
            if channel_id:
                labels.append(str(channel_id))
        return labels

    async def edit_ad_title(
        self, account_id: str, ad_id: int, title: str
    ) -> dict[str, Any]:
        if ad_id <= 0:
            raise ToolError("ADS_AD_INVALID", "广告 ID 不正确", status=400)
        clean_title = validate_single_line(
            (title or "").strip(), "广告标题"
        )
        if not clean_title:
            raise ToolError("ADS_TITLE_REQUIRED", "请填写广告标题", status=400)
        if len(clean_title.encode("utf-8")) > _AD_TITLE_MAX_BYTES:
            raise ToolError(
                "ADS_TITLE_TOO_LONG",
                "广告标题不能超过 128 字节（约 42 个汉字）",
                status=400,
            )
        account = await self._resolve_account(account_id)
        raw = await self._api.edit_ad_title(
            account.token, account.account_id, ad_id, clean_title
        )
        if not raw:
            raise ToolError(
                "ADS_ACTION_FAILED",
                "Telegram Ads API 没有返回更新后的广告",
                status=502,
            )
        return self._ad(raw, account)

    async def edit_ad(
        self,
        account_id: str,
        ad_id: int,
        *,
        title: str | None = None,
        text: str | None = None,
        promote_url: str | None = None,
        cpm: float | None = None,
        impression_frequency: int | None = None,
    ) -> dict[str, Any]:
        if ad_id <= 0:
            raise ToolError("ADS_AD_INVALID", "广告 ID 不正确", status=400)
        clean_title = (
            validate_single_line(title.strip(), "广告标题")
            if title is not None
            else None
        )
        clean_text = (
            validate_single_line(text.strip(), "广告文案")
            if text is not None
            else None
        )
        clean_url = (
            validate_ad_url(promote_url)
            if promote_url is not None
            else None
        )
        if clean_title is not None:
            if not clean_title:
                raise ToolError("ADS_TITLE_REQUIRED", "请填写广告标题", status=400)
            if len(clean_title.encode("utf-8")) > _AD_TITLE_MAX_BYTES:
                raise ToolError(
                    "ADS_TITLE_TOO_LONG",
                    "广告标题不能超过 128 字节（约 42 个汉字）",
                    status=400,
                )
        if clean_text is not None:
            if not clean_text:
                raise ToolError("ADS_TEXT_REQUIRED", "请填写广告文案", status=400)
            if len(clean_text) > _AD_TEXT_MAX:
                raise ToolError(
                    "ADS_TEXT_TOO_LONG",
                    "广告文案不能超过 160 个字符",
                    status=400,
                )
        if cpm is not None:
            try:
                cpm = float(cpm)
            except (TypeError, ValueError):
                raise ToolError(
                    "ADS_CPM_INVALID", "CPM 必须是数字", status=400
                ) from None
            if cpm <= 0:
                raise ToolError("ADS_CPM_INVALID", "CPM 必须大于 0", status=400)
        if impression_frequency is not None and not 1 <= impression_frequency <= 4:
            raise ToolError(
                "ADS_FREQUENCY_INVALID",
                "每日展示次数必须在 1–4 之间",
                status=400,
            )
        if all(
            value is None
            for value in (
                clean_title,
                clean_text,
                clean_url,
                cpm,
                impression_frequency,
            )
        ):
            raise ToolError(
                "ADS_EDIT_EMPTY",
                "没有需要修改的广告字段",
                status=400,
            )
        account = await self._resolve_account(account_id)
        raw = await self._api.edit_ad(
            account.token,
            account.account_id,
            ad_id,
            title=clean_title,
            text=clean_text,
            promote_url=clean_url,
            cpm=cpm,
            impression_frequency=impression_frequency,
        )
        if not raw:
            raise ToolError(
                "ADS_ACTION_FAILED",
                "Telegram Ads API 没有返回更新后的广告",
                status=502,
            )
        return self._ad(raw, account)

    async def increase_ad_budget(
        self,
        account_id: str,
        ad_id: int,
        amount: float,
        *,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Top up an ad budget; this does not submit the ad for review."""
        if ad_id <= 0:
            raise ToolError("ADS_AD_INVALID", "广告 ID 不正确", status=400)
        try:
            clean_amount = float(amount)
        except (TypeError, ValueError):
            raise ToolError(
                "ADS_BUDGET_INVALID", "追加预算必须是数字", status=400
            ) from None
        if clean_amount <= 0:
            raise ToolError(
                "ADS_BUDGET_INVALID", "追加预算必须大于 0", status=400
            )
        key = (idempotency_key or "").strip()[:128]
        if not key:
            raise ToolError(
                "ADS_BUDGET_INVALID", "追加预算缺少幂等键", status=400
            )
        account = await self._resolve_account(account_id)
        try:
            raw = await self._api.increase_ad_budget(
                account.token,
                account.account_id,
                ad_id,
                clean_amount,
                idempotency_key=key,
            )
        except ToolError as exc:
            api_code = str((exc.details or {}).get("api_code") or "")
            if (
                exc.code == "ADS_NETWORK_ERROR"
                or api_code == "IDEMPOTENT_REQUEST_IN_PROGRESS"
            ):
                await asyncio.sleep(1)
                try:
                    raw = await self._api.increase_ad_budget(
                        account.token, account.account_id, ad_id, clean_amount, idempotency_key=key,
                    )
                except ToolError:
                    raise ToolError(
                        "ADS_BUDGET_UNCERTAIN", "Telegram Ads 追加预算结果待确认", status=502,
                    ) from None
            else:
                raise
        if (
            not raw
            or _as_int(raw.get("ad_id")) <= 0
            or "status" not in raw
            or "remaining_budget" not in raw
        ):
            try:
                fetched = await self._api.get_ad_by_id(account.token, account.account_id, ad_id)
            except ToolError:
                raise ToolError(
                    "ADS_BUDGET_UNCERTAIN", "Telegram Ads 已收到请求，预算更新待确认", status=502,
                ) from None
            raw = fetched or raw
        if not raw or _as_int(raw.get("ad_id")) != ad_id or "status" not in raw:
            raise ToolError(
                "ADS_BUDGET_FAILED",
                "Telegram Ads API 没有返回更新后的广告",
                status=502,
            )
        return self._ad(raw, account)

    async def get_ad(self, account_id: str, ad_id: int) -> dict[str, Any] | None:
        """Fetch one ad from Telegram Ads, used by the user portal sync."""
        if ad_id <= 0:
            return None
        account = await self._resolve_account(account_id)
        raw = await self._api.get_ad_by_id(
            account.token, account.account_id, ad_id
        )
        if raw is None:
            return None
        return self._ad(raw, account)

    async def get_ads_by_ids(
        self, account_id: str, ad_ids: list[int]
    ) -> dict[int, dict[str, Any]]:
        account = await self._resolve_account(account_id)
        ads = await self._api.get_ads_by_ids(account.token, account.account_id, ad_ids)
        return {ad_id: self._ad(raw, account) for ad_id, raw in ads.items()}

    async def delete_ad(
        self, account_id: str, ad_id: int, *,
        returned_budget: float | None = None,
        before_withdrawal: Callable[[float], Awaitable[None]] | None = None,
        after_withdrawal: Callable[[float], Awaitable[None]] | None = None,
    ) -> dict[str, Any]:
        """Delete an inactive ad and return its unused budget to the account.

        Telegram requires the ad to be inactive for at least 10 minutes.  Any
        remaining ad budget is withdrawn with ``decreaseAdBudget`` first so it
        is not lost when the ad is removed.
        """
        if ad_id <= 0:
            raise ToolError("ADS_AD_INVALID", "广告 ID 不正确", status=400)
        account = await self._resolve_account(account_id)
        raw = await self._api.get_ad_by_id(account.token, account.account_id, ad_id)
        if raw is None and returned_budget is not None:
            return {"ad_id": ad_id, "account_id": account_id, "deleted": True,
                    "returned_budget": returned_budget, "currency": account.currency}
        if raw is None:
            raise ToolError(
                "ADS_NOT_FOUND", "广告不存在或不属于该账号", status=404
            )
        status = str(raw.get("status") or "")
        if status == "active" or status not in {*_STATUS_LABELS, "deleted"}:
            raise ToolError(
                "ADS_DELETE_ACTIVE",
                "广告仍在投放，请先暂停并等待至少 10 分钟后再删除",
                status=409,
            )
        if returned_budget is None:
            if "remaining_budget" not in raw or status == "deleted":
                raise ToolError(
                    "ADS_DELETE_BUDGET_UNKNOWN", "剩余预算无法确认，需人工核对", status=409
                )
            remaining_value = _as_optional_float(raw["remaining_budget"])
            if remaining_value is None or remaining_value < 0:
                raise ToolError(
                    "ADS_DELETE_BUDGET_UNKNOWN", "剩余预算无法确认，需人工核对", status=409
                )
            remaining = remaining_value
            if remaining > 0:
                if before_withdrawal:
                    await before_withdrawal(remaining)
                try:
                    withdrawal = await self._api.decrease_ad_budget(
                        account.token, account.account_id, ad_id, remaining,
                    )
                except ToolError as exc:
                    raise ToolError(
                        exc.code,
                        f"删除前退回剩余预算失败：{exc.message}",
                        status=exc.status, details=exc.details, wait_seconds=exc.wait_seconds,
                    ) from None
                if (
                    _as_int(withdrawal.get("ad_id")) != ad_id
                    or _as_optional_float(withdrawal.get("remaining_budget")) != 0
                ):
                    raise ToolError(
                        "ADS_DELETE_WITHDRAWAL_UNCERTAIN",
                        "Telegram Ads 退回预算结果待确认", status=502,
                    )
            if after_withdrawal:
                await after_withdrawal(remaining)
        else:
            remaining = returned_budget
            if (
                status != "deleted"
                and _as_optional_float(raw.get("remaining_budget")) != 0
            ):
                raise ToolError(
                    "ADS_DELETE_WITHDRAWAL_UNCERTAIN",
                    "广告预算在退款后发生变化，请先核对",
                    status=409,
                )
        if status == "deleted":
            return {"ad_id": ad_id, "account_id": account_id, "deleted": True,
                    "returned_budget": remaining, "currency": account.currency}
        try:
            deleted = await self._api.delete_ad(
                account.token, account.account_id, ad_id
            )
        except ToolError as exc:
            raise ToolError(
                "ADS_DELETE_FAILED",
                f"Telegram Ads 服务器删除失败：{exc.message}",
                status=exc.status,
                details=exc.details,
            ) from None
        if not deleted:
            raise ToolError(
                "ADS_DELETE_FAILED",
                "Telegram Ads API 没有确认广告已删除",
                status=502,
            )
        return {
            "ad_id": ad_id,
            "account_id": account.account_id,
            "deleted": True,
            "returned_budget": remaining,
            "currency": account.currency,
        }

    async def _resolve_account(self, account_id: str) -> AdsAccount:
        accounts, _ = await self.list_accounts()
        for account in accounts:
            if account.account_id == account_id:
                return account
        accounts, _ = await self.list_accounts(force=True)
        for account in accounts:
            if account.account_id == account_id:
                return account
        raise ToolError("ADS_ACCOUNT_NOT_FOUND", "广告账号不存在", status=404)


def parse_target_channel(value: str) -> str:
    """Parse one public t.me link or @username into ``@username``."""
    raw = (value or "").strip()
    if not raw:
        raise ToolError(
            "ADS_CHANNEL_INVALID",
            "频道链接不能为空",
            status=400,
        )
    if raw.startswith("@"):
        name = raw[1:]
    else:
        name = re.sub(r"^https?://", "", raw, flags=re.IGNORECASE)
        name = re.sub(
            r"^(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)/",
            "",
            name,
            flags=re.IGNORECASE,
        )
        name = (
            name.split("/", 1)[0]
            .split("?", 1)[0]
            .split("#", 1)[0]
            .lstrip("@")
        )
    if (
        not name
        or name.startswith("+")
        or name.lower() in {"joinchat", "c", "s"}
        or not _AD_CHANNEL_RE.fullmatch(name)
    ):
        raise ToolError(
            "ADS_CHANNEL_INVALID",
            f"频道链接无效或不支持：{value}；请使用公开频道 t.me 链接或 @username",
            status=400,
        )
    return f"@{name}"


def validate_single_line(value: str, label: str = "广告文案") -> str:
    if "\r" in value or "\n" in value:
        raise ToolError(
            "ADS_TEXT_NEWLINES",
            f"{label}不能包含换行，请使用空格代替",
            status=400,
        )
    return value


def validate_ad_url(value: str) -> str:
    clean = (value or "").strip()
    if not re.match(r"^(https?://|tg://)", clean, re.IGNORECASE):
        raise ToolError(
            "ADS_URL_INVALID",
            "推广链接必须以 https://、http:// 或 tg:// 开头",
            status=400,
        )
    if len(clean) > _AD_URL_MAX:
        raise ToolError(
            "ADS_URL_TOO_LONG",
            "推广链接不能超过 256 个字符",
            status=400,
        )
    return clean


def parse_target_channels(
    value: str, *, max_count: int = _AD_CHANNEL_MAX
) -> list[str]:
    """Parse t.me links/@usernames separated by whitespace, commas or newlines."""
    parts = [part for part in re.split(r"[\s,，;；]+", value or "") if part]
    if not parts:
        raise ToolError(
            "ADS_CHANNELS_REQUIRED",
            "请至少填写一个目标频道链接",
            status=400,
        )
    channels: list[str] = []
    seen: set[str] = set()
    for part in parts:
        channel = parse_target_channel(part)
        key = channel.lower()
        if key not in seen:
            seen.add(key)
            channels.append(channel)
    if len(channels) > max_count:
        raise ToolError(
            "ADS_CHANNEL_LIMIT",
            f"目标频道最多 {max_count} 个",
            status=400,
        )
    return channels


def parse_target_bot(value: str) -> str:
    """Parse one public t.me bot link or @username into ``@username``."""
    raw = (value or "").strip()
    if not raw:
        raise ToolError(
            "ADS_BOT_INVALID",
            "机器人链接不能为空",
            status=400,
        )
    if raw.startswith("@"):
        name = raw[1:]
    else:
        name = re.sub(r"^https?://", "", raw, flags=re.IGNORECASE)
        name = re.sub(
            r"^(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)/",
            "",
            name,
            flags=re.IGNORECASE,
        )
        name = (
            name.split("/", 1)[0]
            .split("?", 1)[0]
            .split("#", 1)[0]
            .lstrip("@")
        )
    if (
        not name
        or name.startswith("+")
        or name.lower() in {"joinchat", "c", "s"}
        or not _AD_CHANNEL_RE.fullmatch(name)
    ):
        raise ToolError(
            "ADS_BOT_INVALID",
            f"机器人链接无效或不支持：{value}；请使用 t.me 机器人链接或 @username",
            status=400,
        )
    return f"@{name}"


def parse_target_bots(value: str) -> list[str]:
    """Parse bot links/@usernames separated by whitespace, commas or newlines."""
    parts = [part for part in re.split(r"[\s,，;；]+", value or "") if part]
    if not parts:
        raise ToolError(
            "ADS_BOTS_REQUIRED",
            "请至少填写一个目标机器人链接",
            status=400,
        )
    bots: list[str] = []
    seen: set[str] = set()
    for part in parts:
        bot = parse_target_bot(part)
        key = bot.lower()
        if key not in seen:
            seen.add(key)
            bots.append(bot)
    if len(bots) > _AD_BOT_MAX:
        raise ToolError(
            "ADS_BOT_LIMIT",
            f"目标机器人最多 {_AD_BOT_MAX} 个",
            status=400,
        )
    return bots


def _promote_channel(value: str) -> str:
    """Return the channel part of a Telegram promotion URL, if it has one."""
    raw = (value or "").strip()
    if not raw:
        return ""
    if not (
        raw.startswith("@")
        or re.match(
            r"^(?:https?://)?(?:www\.)?"
            r"(?:t\.me|telegram\.me|telegram\.dog)/",
            raw,
            flags=re.IGNORECASE,
        )
    ):
        return ""
    try:
        return parse_target_channel(raw)
    except ToolError:
        return ""


def _plain_text(value: str) -> str:
    text = _HTML_TAG_RE.sub(" ", value or "")
    return " ".join(html.unescape(text).split())


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _as_optional_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _as_optional_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None
