"""Minimal async client for the official Telegram Ads API.

The API is documented at https://ads.telegram.org/docs/api (login required) and
served from ``https://promoteapi.telegram.org``.  Access tokens are created at
https://ads.telegram.org/account/api and are sent as bearer tokens.  Treat them
as secrets: they are never included in errors or logs raised here.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import httpx

from app.channel_tool.service import ToolError

DEFAULT_BASE_URL = "https://promoteapi.telegram.org"
_TOKEN_INVALID = {"ACCESS_TOKEN_REQUIRED", "ACCESS_TOKEN_INVALID", "AUTH_REQUIRED"}
_RATE_LIMITED = {"RATE_LIMIT", "TOO_MANY_REQUESTS", "FLOOD_WAIT"}
_FORBIDDEN = {"ACCESS_DENIED", "FORBIDDEN", "NOT_ENOUGH_RIGHTS"}
_NOT_FOUND = {"NOT_FOUND", "ADS_NOT_FOUND", "AD_NOT_FOUND"}
_MAIN_ACCOUNT_REQUIRED = {"MAIN_ACCOUNT_REQUIRED", "NOT_MAIN_ACCOUNT"}
_UNCERTAIN_API_ERRORS = {
    "IDEMPOTENT_REQUEST_IN_PROGRESS", "INTERNAL_ERROR", "INTERNAL_SERVER_ERROR",
    "SERVER_ERROR", "TIMEOUT", "REQUEST_TIMEOUT", "GATEWAY_TIMEOUT", "SERVICE_UNAVAILABLE",
}
_CHANNEL_PHOTO_MAX_BYTES = 3 * 1024 * 1024
_ALLOWED_PHOTO_TYPES = {
    "image/jpeg",
    "image/png",
    "image/svg+xml",
    "image/webp",
}


class AdsApiClient:
    """Small async wrapper around the official Telegram Ads API."""

    def __init__(
        self,
        *,
        proxy: str = "",
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout),
            proxy=proxy.strip() or None,
            transport=transport,
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def call(
        self,
        token: str,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        files: dict[str, tuple[str, bytes, str]] | None = None,
    ) -> Any:
        if not token or not token.strip():
            raise ToolError(
                "ADS_TOKEN_REQUIRED",
                "请先在 ads.telegram.org/account/api 创建并填写 API token",
                status=400,
            )
        request_kwargs: dict[str, Any] = {
            "headers": {
                "Authorization": f"Bearer {token.strip()}",
                "Accept": "application/json",
            },
        }
        if files:
            request_kwargs["data"] = {
                key: str(value)
                for key, value in (params or {}).items()
                if value is not None
            }
            request_kwargs["files"] = files
        else:
            request_kwargs["json"] = params or {}
        try:
            response = await self._client.post(
                f"{self._base_url}/{method}",
                **request_kwargs,
            )
        except httpx.HTTPError:
            raise ToolError(
                "ADS_NETWORK_ERROR",
                "无法连接 Telegram Ads API，请检查网络或 TELEGRAM_ADS_PROXY",
                status=502,
            ) from None

        try:
            payload = response.json()
        except ValueError:
            payload = None

        if response.is_success and isinstance(payload, dict) and payload.get("ok") is True:
            return payload.get("result")

        error = (
            payload.get("error")
            if isinstance(payload, dict) and payload.get("ok") is False
            else None
        )
        code = error.strip().upper() if isinstance(error, str) else ""
        if response.status_code == 429 or (
            response.status_code < 500 and code in _RATE_LIMITED
        ):
            raw_wait = payload.get("retry_after") if isinstance(payload, dict) else None
            if raw_wait is None:
                raw_wait = response.headers.get("Retry-After", "")
                raw_wait = int(raw_wait) if raw_wait.isdecimal() and len(raw_wait) <= 9 else None
            raise ToolError(
                "ADS_RATE_LIMITED",
                "Telegram Ads API 请求过于频繁，请稍后重试",
                status=429,
                wait_seconds=int(raw_wait) if isinstance(raw_wait, (int, float)) else None,
            )
        if (
            not code or response.status_code >= 500 or response.is_redirect
            or response.status_code == 408 or code in _UNCERTAIN_API_ERRORS
            or code.startswith(("IDEMPOTENT_", "IDEMPOTENCY_"))
        ):
            raise ToolError(
                "ADS_RESPONSE_UNCERTAIN", "Telegram Ads API 未确认请求结果", status=502,
                details={"api_code": code} if code else None,
            )
        if code in _TOKEN_INVALID:
            raise ToolError(
                "ADS_TOKEN_INVALID",
                "Ads API token 无效或已失效，请重新生成后再添加",
                status=401,
            )
        if code in _FORBIDDEN:
            raise ToolError(
                "ADS_FORBIDDEN",
                "当前 API token 没有访问该广告账号的权限",
                status=403,
            )
        if code in _MAIN_ACCOUNT_REQUIRED:
            raise ToolError(
                "ADS_MAIN_ACCOUNT_REQUIRED",
                "该广告账号不是主账号，不能读取关联账号",
                status=400,
            )
        if code in _NOT_FOUND:
            raise ToolError(
                "ADS_NOT_FOUND", "广告或账号不存在", status=404, details={"api_code": code}
            )
        raise ToolError(
            "ADS_API_ERROR",
            f"Telegram Ads API 返回错误：{code or 'UNKNOWN'}",
            status=502,
            details={"api_code": code} if code else None,
        )

    # ---- read helpers ----------------------------------------------------

    async def get_current_account(self, token: str) -> dict[str, Any]:
        result = await self.call(token, "getCurrentAccount")
        return result if isinstance(result, dict) else {}

    async def get_related_accounts(self, token: str) -> list[dict[str, Any]]:
        accounts: list[dict[str, Any]] = []
        offset = 0
        page_size = 100
        for _ in range(20):
            result = await self.call(
                token,
                "getRelatedAccountsList",
                {"offset": offset, "limit": page_size},
            )
            if not isinstance(result, dict):
                break
            batch = result.get("accounts")
            if not isinstance(batch, list) or not batch:
                break
            accounts.extend(item for item in batch if isinstance(item, dict))
            offset += len(batch)
            total = _as_int(result.get("total_count"))
            if total and offset >= total:
                break
        return accounts

    async def get_ads(
        self,
        token: str,
        account_id: str,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Return ads for one account and whether the result was truncated."""
        ads: list[dict[str, Any]] = []
        offset: str | None = None
        truncated = False
        for _ in range(10):
            params: dict[str, Any] = {
                "account_id": account_id,
                "limit": 100,
                "return_target": False,
            }
            if offset:
                params["offset"] = offset
            result = await self.call(token, "getAdsList", params)
            if not isinstance(result, dict):
                break
            batch = result.get("ads")
            if not isinstance(batch, list) or not batch:
                break
            ads.extend(item for item in batch if isinstance(item, dict))
            if len(ads) >= 1000:
                truncated = True
                break
            offset = result.get("next_offset")
            if not isinstance(offset, str) or not offset:
                break
        return ads[:1000], truncated

    async def get_target_channel(
        self, token: str, channel: str, *, for_excluding: bool = False
    ) -> dict[str, Any]:
        """Resolve a public channel for targeting or exclusion.

        ``channel`` must be an ``@username``.  The response contains
        ``channel_id``, ``title``, ``username`` and ``photo_url`` when available.
        """
        params: dict[str, Any] = {"channel_id": channel}
        if for_excluding:
            params["for_excluding"] = True
        result = await self.call(token, "getTargetChannel", params)
        return result if isinstance(result, dict) else {}

    async def get_target_bot(
        self, token: str, bot: str
    ) -> dict[str, Any]:
        """Resolve a public bot for Bots targeting.

        ``bot`` must be an ``@username``.  The response contains ``bot_id``,
        ``title``, ``username`` and ``photo_url`` when available.
        """
        result = await self.call(
            token,
            "getTargetBot",
            {"bot_id": bot},
        )
        return result if isinstance(result, dict) else {}

    async def get_target_languages_list(
        self, token: str
    ) -> list[dict[str, Any]]:
        result = await self.call(token, "getTargetLanguagesList")
        return [
            item for item in result if isinstance(item, dict)
        ] if isinstance(result, list) else []

    async def get_target_topics_list(
        self, token: str
    ) -> list[dict[str, Any]]:
        result = await self.call(token, "getTargetTopicsList")
        return [
            item for item in result if isinstance(item, dict)
        ] if isinstance(result, list) else []

    async def get_target_countries_list(
        self, token: str
    ) -> list[dict[str, Any]]:
        result = await self.call(token, "getTargetCountriesList")
        return [
            item for item in result if isinstance(item, dict)
        ] if isinstance(result, list) else []

    async def get_target_locations(
        self,
        token: str,
        *,
        country_code: str,
        query: str,
        offset: str = "",
        limit: int = 20,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "country_code": country_code,
            "query": query,
            "limit": limit,
        }
        if offset:
            params["offset"] = offset
        result = await self.call(token, "getTargetLocationsList", params)
        return result if isinstance(result, dict) else {}

    async def get_target_locations_by_id(
        self, token: str, location_ids: list[int]
    ) -> list[dict[str, Any]]:
        result = await self.call(
            token,
            "getTargetLocationsById",
            {"location_ids": [int(item) for item in location_ids]},
        )
        return [
            item for item in result if isinstance(item, dict)
        ] if isinstance(result, list) else []

    async def fetch_channel_photo(self, url: str) -> tuple[bytes, str]:
        """Fetch a channel avatar through the configured Ads proxy."""
        return await self._fetch_photo(url, kind="channel")

    async def fetch_ad_photo(self, url: str) -> tuple[bytes, str]:
        """Fetch an ad creative image returned by ``getAdsList``."""
        return await self._fetch_photo(url, kind="ad")

    async def _fetch_photo(
        self, url: str, *, kind: str
    ) -> tuple[bytes, str]:
        """Proxy Telegram-hosted images without exposing remote URLs.

        Only Telegram's channel-avatar and Ads file URLs are accepted.
        Redirects are followed, but the final host is checked again.  This
        keeps the app's CSP unchanged and avoids turning the route into an
        arbitrary URL fetcher.
        """
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        if kind == "channel":
            label = "频道头像"
            valid = (
                parsed.scheme == "https"
                and host == "t.me"
                and parsed.path.startswith("/i/userpic/")
            )
        else:
            label = "广告图片"
            valid = (
                parsed.scheme == "https"
                and host == "ads.telegram.org"
                and parsed.path.startswith("/file/")
            )
        if not valid:
            raise ToolError(
                "ADS_PHOTO_URL_INVALID",
                f"{label}地址无效",
                status=400,
            )
        try:
            response = await self._client.get(url, follow_redirects=True)
        except httpx.HTTPError:
            raise ToolError(
                "ADS_PHOTO_FETCH_FAILED",
                f"无法加载{label}，请检查网络或 TELEGRAM_ADS_PROXY",
                status=502,
            ) from None
        final_host = (urlparse(str(response.url)).hostname or "").lower()
        if kind == "channel":
            final_ok = (
                final_host == "t.me"
                or final_host.endswith(".telesco.pe")
            )
        else:
            final_ok = (
                final_host == "ads.telegram.org"
                or final_host.endswith(".telegram.org")
                or final_host.endswith(".telesco.pe")
            )
        if response.status_code != 200 or not final_ok:
            raise ToolError(
                "ADS_PHOTO_FETCH_FAILED",
                f"无法加载{label}",
                status=502,
            )
        media_type = (
            response.headers.get("content-type", "")
            .split(";", 1)[0]
            .strip()
            .lower()
        )
        if media_type not in _ALLOWED_PHOTO_TYPES:
            raise ToolError(
                "ADS_PHOTO_FETCH_FAILED",
                f"{label}格式不受支持",
                status=502,
            )
        if len(response.content) > _CHANNEL_PHOTO_MAX_BYTES:
            raise ToolError(
                "ADS_PHOTO_FETCH_FAILED",
                f"{label}文件过大",
                status=502,
            )
        return response.content, media_type

    # ---- create ----------------------------------------------------------

    async def upload_ad_photo(
        self,
        token: str,
        account_id: str,
        data: bytes,
        *,
        image_type: str = "jpeg",
    ) -> dict[str, Any]:
        extension = "png" if image_type == "png" else "jpg"
        mime_type = "image/png" if image_type == "png" else "image/jpeg"
        result = await self.call(
            token,
            "uploadAdPhoto",
            {"account_id": account_id},
            files={
                "file": (
                    f"ad-photo.{extension}",
                    data,
                    mime_type,
                )
            },
        )
        return result if isinstance(result, dict) else {}

    async def create_channel_ad(
        self,
        token: str,
        account_id: str,
        *,
        title: str,
        text: str,
        promote_url: str,
        cpm: float,
        channel_ids: list[str] | None = None,
        initial_budget: float,
        photo_id: str | None = None,
        show_userpic: bool | None = None,
        impression_frequency: int | None = None,
        is_paused: bool = False,
        target: dict[str, Any] | None = None,
        placement: str = "channel_post",
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "account_id": account_id,
            "title": title,
            "text": text,
            "promote_url": promote_url,
            "cpm": cpm,
            "placement": placement,
            "target": target
            if target is not None
            else {
                "type": "channels",
                "channel_ids": channel_ids or [],
            },
            "show_userpic": show_userpic,
            "initial_budget": initial_budget,
            "is_paused": is_paused,
            "return_target": False,
        }
        if photo_id:
            params["photo_id"] = photo_id
        if impression_frequency is not None:
            params["impression_frequency"] = impression_frequency
        result = await self.call(token, "createAd", params)
        return result if isinstance(result, dict) else {}

    # ---- actions ---------------------------------------------------------

    async def pause_ad(
        self, token: str, account_id: str, ad_id: int
    ) -> dict[str, Any]:
        # Telegram Ads has no pauseAd/resumeAd methods; pause state is an
        # editAd field (editAdStatus is deprecated).
        return await self.edit_ad(
            token, account_id, ad_id, is_paused=True
        )

    async def resume_ad(
        self, token: str, account_id: str, ad_id: int
    ) -> dict[str, Any]:
        return await self.edit_ad(
            token, account_id, ad_id, is_paused=False
        )

    async def submit_ad_for_review(
        self, token: str, account_id: str, ad_id: int
    ) -> dict[str, Any]:
        return await self._ad_action(
            token, "submitAdForReview", account_id, ad_id
        )

    async def get_ad_by_id(
        self, token: str, account_id: str, ad_id: int
    ) -> dict[str, Any] | None:
        return (await self.get_ads_by_ids(token, account_id, [ad_id])).get(ad_id)

    async def get_ads_by_ids(
        self, token: str, account_id: str, ad_ids: list[int]
    ) -> dict[int, dict[str, Any]]:
        try:
            result = await self.call(
                token, "getAdsById",
                {"account_id": account_id, "ad_ids": ad_ids, "return_target": False},
            )
        except ToolError as exc:
            if exc.code != "ADS_NOT_FOUND" or not ad_ids:
                raise
            if len(ad_ids) > 1:
                ads: dict[int, dict[str, Any]] = {}
                for ad_id in dict.fromkeys(ad_ids):
                    ad = await self.get_ad_by_id(token, account_id, ad_id)
                    if ad is not None:
                        ads[ad_id] = ad
                return ads
            if (exc.details or {}).get("api_code") == "NOT_FOUND":
                # The generic error can also mean the account is missing or inaccessible.
                page = await self.call(
                    token, "getAdsList",
                    {"account_id": account_id, "limit": 1, "return_target": False},
                )
                if not isinstance(page, dict) or not isinstance(page.get("ads"), list):
                    raise ToolError(
                        "ADS_INVALID_RESPONSE", "Telegram Ads 未确认广告账号可访问", status=502,
                    ) from None
                ad_id = ad_ids[0]
                for ad in page["ads"]:
                    if isinstance(ad, dict) and _as_int(ad.get("ad_id")) == ad_id:
                        return {ad_id: ad}
            return {}
        if isinstance(result, dict):
            result = [result] if "ad_id" in result else result.get("ads")
        if not isinstance(result, list) or any(
            not isinstance(ad, dict) or _as_int(ad.get("ad_id")) <= 0 for ad in result
        ):
            raise ToolError(
                "ADS_INVALID_RESPONSE", "Telegram Ads 未返回有效广告列表", status=502
            )
        return {_as_int(ad["ad_id"]): ad for ad in result}

    async def get_ad_target_channels(
        self, token: str, account_id: str, ad_id: int
    ) -> list[dict[str, Any]]:
        """Return the channel objects targeted by an ad.

        Telegram only includes the ``target`` field when ``return_target`` is
        true, and channel targets carry full ``TargetChannel`` objects.
        """
        result = await self.call(
            token,
            "getAdsById",
            {
                "account_id": account_id,
                "ad_ids": [ad_id],
                "return_target": True,
            },
        )
        ads: list[dict[str, Any]] = []
        if isinstance(result, list):
            ads = [item for item in result if isinstance(item, dict)]
        elif isinstance(result, dict):
            batch = result.get("ads")
            if isinstance(batch, list):
                ads = [item for item in batch if isinstance(item, dict)]
            elif _as_int(result.get("ad_id")):
                ads = [result]
        item = next(
            (ad for ad in ads if _as_int(ad.get("ad_id")) == ad_id), None
        )
        target = item.get("target") if isinstance(item, dict) else None
        if not isinstance(target, dict):
            return []
        channels = target.get("channels")
        if not isinstance(channels, list):
            return []
        return [channel for channel in channels if isinstance(channel, dict)]

    async def decrease_ad_budget(
        self,
        token: str,
        account_id: str,
        ad_id: int,
        amount: float,
    ) -> dict[str, Any]:
        result = await self.call(
            token,
            "decreaseAdBudget",
            {
                "account_id": account_id,
                "ad_id": ad_id,
                "amount": amount,
                "return_target": False,
            },
        )
        if isinstance(result, dict) and isinstance(result.get("ad"), dict):
            return result["ad"]
        return result if isinstance(result, dict) else {}

    async def increase_ad_budget(
        self,
        token: str,
        account_id: str,
        ad_id: int,
        amount: float,
        *,
        idempotency_key: str,
    ) -> dict[str, Any]:
        result = await self.call(
            token,
            "increaseAdBudget",
            {
                "account_id": account_id,
                "ad_id": ad_id,
                "amount": amount,
                "idempotency_key": idempotency_key,
                "return_target": False,
            },
        )
        if isinstance(result, dict) and isinstance(result.get("ad"), dict):
            return result["ad"]
        return result if isinstance(result, dict) else {}

    async def edit_ad_title(
        self, token: str, account_id: str, ad_id: int, title: str
    ) -> dict[str, Any]:
        result = await self.call(
            token,
            "editAd",
            {
                "account_id": account_id,
                "ad_id": ad_id,
                "title": title,
            },
        )
        return result if isinstance(result, dict) else {}

    async def edit_ad(
        self,
        token: str,
        account_id: str,
        ad_id: int,
        *,
        title: str | None = None,
        text: str | None = None,
        promote_url: str | None = None,
        cpm: float | None = None,
        impression_frequency: int | None = None,
        is_paused: bool | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "account_id": account_id,
            "ad_id": ad_id,
        }
        if title is not None:
            params["title"] = title
        if text is not None:
            params["text"] = text
        if promote_url is not None:
            params["promote_url"] = promote_url
        if cpm is not None:
            params["cpm"] = cpm
        if impression_frequency is not None:
            params["impression_frequency"] = impression_frequency
        if is_paused is not None:
            params["is_paused"] = is_paused
        result = await self.call(token, "editAd", params)
        return result if isinstance(result, dict) else {}

    async def delete_ad(
        self, token: str, account_id: str, ad_id: int
    ) -> bool:
        result = await self.call(
            token,
            "deleteAd",
            {"account_id": account_id, "ad_id": ad_id},
        )
        return bool(result)

    async def _ad_action(
        self,
        token: str,
        method: str,
        account_id: str,
        ad_id: int,
    ) -> dict[str, Any]:
        result = await self.call(
            token,
            method,
            {"account_id": account_id, "ad_id": ad_id},
        )
        return result if isinstance(result, dict) else {}


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0
