from __future__ import annotations

import base64
import json
from io import BytesIO
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image, PngImagePlugin

from app.channel_tool.ai_image import (
    _TEXT_SAFE_AREAS,
    AVATAR_LAYOUTS,
    AVATAR_STYLES,
    LAYOUTS,
    STYLES,
    TARGETS,
    AIImageService,
    _download_reason,
    _normalize_image_url,
    build_prompt,
)
from app.channel_tool.service import ToolError
from app.channel_tool.store import ChannelStore
from app.channel_tool.web import create_app
from app.config import Settings


def _settings(tmp_path: Any, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "_env_file": None,
        "channel_tool_password": "test-password",
        "channel_tool_session_dir": str(tmp_path / "sessions"),
        "channel_tool_db_path": str(tmp_path / "channel_tool.db"),
        "channel_tool_auto_connect": False,
        "admin_enable_scheduler": False,
        "zhipu_api_base": "https://ai.example.test/api/paas/v4",
        "seedream_api_base": "https://seedream.example.test/api/v3",
    }
    values.update(overrides)
    return Settings(**values)


def _png_bytes(size: tuple[int, int] = (1280, 720)) -> bytes:
    buffer = BytesIO()
    info = PngImagePlugin.PngInfo()
    info.add_text("AIGC", "provider-watermark")
    Image.new("RGB", size, (24, 56, 96)).save(
        buffer, format="PNG", pnginfo=info
    )
    return buffer.getvalue()


_PNG = _png_bytes()


def test_final_image_sizes() -> None:
    assert TARGETS["bot_avatar"].size == "512x512"
    assert TARGETS["channel_avatar"].size == "512x512"
    assert TARGETS["bot_landing"].size == "640x360"
    assert TARGETS["ad_photo"].size == "640x360"
    assert TARGETS["bot_landing"].api_size == "1280x720"


def test_download_url_normalization_and_reasons() -> None:
    assert _normalize_image_url("//aigc-files.bigmodel.cn/a.png") == (
        "https://aigc-files.bigmodel.cn/a.png"
    )
    assert _normalize_image_url("http://cdn.test/a.png?x=1&amp;y=2") == (
        "https://cdn.test/a.png?x=1&y=2"
    )
    assert _normalize_image_url("/api/cogview/a.png").startswith(
        "https://open.bigmodel.cn/"
    )
    assert _normalize_image_url(' "https://cdn.test/a b.png" ') == (
        "https://cdn.test/a%20b.png"
    )
    assert "403" in _download_reason(["configured:HTTP 403"])
    assert "连接被中断" in _download_reason(["configured:ConnectError:reset"])
    assert "超时" in _download_reason(["configured:ReadTimeout:60"])


def test_build_prompt_for_avatar_and_banner() -> None:
    avatar = build_prompt(
        target="channel_avatar",
        title="同城喝茶",
        subtitle="城市好茶",
        theme_color="#2f80ed",
        style="logo",
        layout="center",
        extra="留出干净的背景",
    )
    assert "1:1" in avatar
    assert "同城喝茶" not in avatar
    assert "城市好茶" not in avatar
    assert "不要出现任何文字" in avatar
    assert "科技蓝" in avatar
    assert "极简品牌徽标" in avatar
    assert "干净" in avatar

    banner = build_prompt(
        target="ad_photo",
        title="夜游广州",
        subtitle="发现城市另一面",
        theme_color="auto",
        style="neon",
        layout="left",
    )
    assert "16:9" in banner
    assert "640×360" in banner
    assert "Telegram Ads" in banner
    assert "霓虹赛博朋克" in banner
    assert "夜游广州" not in banner
    assert "不要出现任何文字" in banner

    scene_banner = build_prompt(
        target="ad_photo",
        title="城市夜游",
        subtitle="发现城市另一面",
        theme_color="#ff8fb1",
        style="neon",
        layout="left",
        scene="city_night",
    )
    assert "场景元素" in scene_banner
    assert "城市夜景" in scene_banner
    assert "樱花粉" in scene_banner

    finance_banner = build_prompt(
        target="ad_photo",
        title="金融数据周报",
        subtitle="把握市场行情",
        scene="finance_data",
        show_text=False,
    )
    assert "场景元素" in finance_banner
    assert "金融数据" in finance_banner

    sports_banner = build_prompt(
        target="ad_photo",
        title="体育经济新机会",
        subtitle="赛事商业化观察",
        scene="sports_economy",
        show_text=False,
    )
    assert "场景元素" in sports_banner
    assert "体育经济" in sports_banner

    auto_finance = build_prompt(
        target="ad_photo",
        title="股票行情解读",
        scene="auto",
        show_text=False,
    )
    assert "金融数据" in auto_finance

    auto_sports = build_prompt(
        target="ad_photo",
        title="世界杯赛事前瞻",
        scene="auto",
        show_text=False,
    )
    assert "体育经济" in auto_sports

    auto_default = build_prompt(
        target="ad_photo",
        title="城市生活指南",
        scene="auto",
        show_text=False,
    )
    assert "城市夜景" in auto_default

    with pytest.raises(ToolError):
        build_prompt(target="ad_photo", title="x", scene="unknown")

    with pytest.raises(ToolError):
        build_prompt(target="unknown", title="x")
    with pytest.raises(ToolError):
        build_prompt(target="ad_photo", title="x", style="unknown")
    with pytest.raises(ToolError):
        build_prompt(target="ad_photo", title="x", style="logo")
    with pytest.raises(ToolError):
        build_prompt(target="bot_avatar", title="x", style="tech")
    with pytest.raises(ToolError):
        build_prompt(target="ad_photo", title="x", theme_color="red")

    seedream = build_prompt(
        target="ad_photo",
        title="夜游广州",
        subtitle="发现城市另一面",
        theme_color="#e84393",
        style="neon",
        layout="left",
        provider="seedream",
        show_text=True,
    )
    assert "夜游广州" in seedream
    assert "发现城市另一面" in seedream
    assert "准确排版" in seedream


def test_every_layout_has_safe_area_and_styles_validate() -> None:
    assert set(LAYOUTS) <= set(_TEXT_SAFE_AREAS)
    for style in STYLES:
        prompt = build_prompt(
            target="ad_photo", title="城市夜游", style=style, layout="right"
        )
        assert STYLES[style] in prompt
    for style in AVATAR_STYLES:
        prompt = build_prompt(
            target="bot_avatar",
            title="",
            style=style,
            layout="grid",
            show_text=False,
        )
        assert AVATAR_STYLES[style] in prompt
    for layout in AVATAR_LAYOUTS:
        build_prompt(
            target="bot_avatar", title="", layout=layout, show_text=False
        )


async def test_zhipu_service_generate_and_config(tmp_path: Any) -> None:
    store = ChannelStore(str(tmp_path / "ai.db"))
    await store.init()
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/images/generations"):
            payload = json.loads(request.content)
            assert payload["model"] == "cogview-4"
            assert payload["size"] == "1280x720"
            assert payload["watermark_enabled"] is False
            assert "夜游广州" not in payload["prompt"]
            assert "不要出现任何文字" in payload["prompt"]
            assert request.headers["authorization"] == "Bearer test-token"
            return httpx.Response(
                200,
                json={
                    "created": 1,
                    "data": [{"url": "https://cdn.example.test/image.png"}],
                },
            )
        if str(request.url) == "https://cdn.example.test/image.png":
            return httpx.Response(
                200, content=_PNG, headers={"content-type": "image/png"}
            )
        return httpx.Response(404)

    service = AIImageService(
        _settings(tmp_path),
        store,
        transport=httpx.MockTransport(handler),
    )
    try:
        initial = await service.config()
        assert initial["providers"]["zhipu"]["configured"] is False
        saved = await service.save_token("zhipu", "test-token")
        assert saved["providers"]["zhipu"]["configured"] is True
        assert saved["providers"]["zhipu"]["source"] == "database"
        assert "token" not in saved["providers"]["zhipu"]

        result = await service.generate(
            target="ad_photo",
            title="夜游广州",
            subtitle="发现城市另一面",
            theme_color="#2f80ed",
            style="neon",
            layout="left",
        )
        assert result["data_url"].startswith("data:image/jpeg;base64,")
        assert result["media_type"] == "image/jpeg"
        assert result["size"] == "640x360"
        assert result["api_size"] == "1280x720"
        payload = base64.b64decode(result["data_url"].split(",", 1)[1])
        with Image.open(BytesIO(payload)) as image:
            assert image.format == "JPEG"
            assert image.size == (640, 360)
            assert "exif" not in image.info
            assert "aigc" not in {key.lower() for key in image.info}
        assert b"provider-watermark" not in payload
        assert "夜游广州" not in result["prompt"]
        assert len(requests) == 2

        cleared = await service.clear_token("zhipu")
        assert cleared["providers"]["zhipu"]["configured"] is False
    finally:
        await service.close()
        await store.close()


async def test_seedream_service_generate_and_text_prompt(tmp_path: Any) -> None:
    store = ChannelStore(str(tmp_path / "seedream.db"))
    await store.init()
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/images/generations"):
            payload = json.loads(request.content)
            assert payload["model"] == "doubao-seedream-5-5-261028"
            assert payload["size"] == "1280x720"
            assert payload["response_format"] == "url"
            assert payload["output_format"] == "jpeg"
            assert payload["watermark"] is False
            assert "夜游广州" in payload["prompt"]
            assert "发现城市另一面" in payload["prompt"]
            assert request.headers["authorization"] == "Bearer ark-token"
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"url": "https://seedream-cdn.example.test/image.png"}
                    ]
                },
            )
        if str(request.url) == "https://seedream-cdn.example.test/image.png":
            return httpx.Response(
                200, content=_PNG, headers={"content-type": "image/png"}
            )
        return httpx.Response(404)

    service = AIImageService(
        _settings(tmp_path),
        store,
        transport=httpx.MockTransport(handler),
    )
    try:
        saved = await service.save_token("seedream", "ark-token")
        assert saved["providers"]["seedream"]["configured"] is True
        assert "openManagement" in saved["providers"]["seedream"]["activation_url"]
        assert saved["default_provider"] == "seedream"
        result = await service.generate(
            provider="seedream",
            target="ad_photo",
            title="夜游广州",
            subtitle="发现城市另一面",
            theme_color="#e84393",
            style="neon",
            layout="left",
            extra="城市夜景、霓虹灯、人物剪影",
            show_text=True,
        )
        assert result["provider"] == "seedream"
        assert result["text_mode"] == "ai"
        assert result["size"] == "640x360"
        assert result["data_url"].startswith("data:image/jpeg;base64,")
        assert "夜游广州" in result["prompt"]
        assert len(requests) == 2
    finally:
        await service.close()
        await store.close()


async def test_seedream_model_not_activated_error(tmp_path: Any) -> None:
    store = ChannelStore(str(tmp_path / "seedream.db"))
    await store.init()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404,
            json={
                "error": {
                    "code": "ModelNotOpen",
                    "message": (
                        "Your account 2109781966 has not activated the model "
                        "doubao-seedream-5-5-261028. Please activate the model "
                        "service in the Ark Console."
                    ),
                }
            },
        )

    service = AIImageService(
        _settings(tmp_path),
        store,
        transport=httpx.MockTransport(handler),
    )
    try:
        await service.save_token("seedream", "ark-token")
        with pytest.raises(ToolError) as error:
            await service.generate(
                provider="seedream", target="ad_photo", title="测试"
            )
        assert error.value.code == "AI_MODEL_NOT_ACTIVATED"
        assert "尚未开通" in error.value.message
        assert "doubao-seedream-5-5-261028" in error.value.message
        assert error.value.details
        assert "openManagement" in error.value.details["activation_url"]
    finally:
        await service.close()
        await store.close()


async def test_seedream_safe_experience_limit_error(tmp_path: Any) -> None:
    store = ChannelStore(str(tmp_path / "seedream-limit.db"))
    await store.init()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            json={
                "error": {
                    "code": "SetLimitExceeded",
                    "message": (
                        "Your account [2109781966] has reached the set usage "
                        "limit for the [doubao-seedream-5-5] model, and the "
                        "model service has been paused. To continue using "
                        "this model, please visit the Model Activation page "
                        "to adjust or close the \"Safe Experience Mode\"."
                    ),
                    "type": "TooManyRequests",
                }
            },
        )

    service = AIImageService(
        _settings(tmp_path),
        store,
        transport=httpx.MockTransport(handler),
    )
    try:
        await service.save_token("seedream", "ark-token")
        with pytest.raises(ToolError) as error:
            await service.generate(
                provider="seedream", target="ad_photo", title="测试"
            )
        assert error.value.code == "AI_MODEL_USAGE_LIMIT"
        assert "安心体验" in error.value.message
        assert "服务被暂停" in error.value.message
        assert error.value.details
        assert error.value.details["safe_experience"] is True
    finally:
        await service.close()
        await store.close()


async def test_zhipu_service_errors(tmp_path: Any) -> None:
    store = ChannelStore(str(tmp_path / "ai.db"))
    await store.init()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            json={"error": {"code": "1001", "message": "令牌已过期"}},
        )

    service = AIImageService(
        _settings(tmp_path),
        store,
        transport=httpx.MockTransport(handler),
    )
    try:
        with pytest.raises(ToolError) as error:
            await service.generate(
                provider="zhipu", target="ad_photo", title="x"
            )
        assert error.value.code == "AI_NOT_CONFIGURED"

        await service.save_token("zhipu", "bad-token")
        with pytest.raises(ToolError) as error:
            await service.generate(
                provider="zhipu", target="ad_photo", title="x"
            )
        assert error.value.code == "AI_TOKEN_INVALID"
    finally:
        await service.close()
        await store.close()


class _FakeManager:
    async def initialize(self) -> None:
        pass

    async def start(self) -> None:
        pass

    async def shutdown(self) -> None:
        pass


class _FakeAIService:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    async def config(self) -> dict[str, Any]:
        return {
            "default_provider": "seedream",
            "providers": {
                "zhipu": {
                    "provider": "zhipu",
                    "label": "智谱 CogView-4",
                    "configured": True,
                    "source": "database",
                    "model": "cogview-4",
                    "updated_at": "2026-12-09T00:00:00+00:00",
                    "api_base": "https://open.bigmodel.cn/api/paas/v4",
                    "token_url": "https://example.test/zhipu",
                },
                "seedream": {
                    "provider": "seedream",
                    "label": "Seedream 5.5",
                    "configured": True,
                    "source": "database",
                    "model": "doubao-seedream-5-5-261028",
                    "updated_at": "2026-12-09T00:00:00+00:00",
                    "api_base": "https://ark.example.test/api/v3",
                    "token_url": "https://example.test/seedream",
                },
            },
        }

    async def save_token(
        self, provider: str, token: str
    ) -> dict[str, Any]:
        self.calls.append(("save", provider, token))
        return await self.config()

    async def clear_token(self, provider: str) -> dict[str, Any]:
        self.calls.append(("clear", provider))
        return await self.config()

    async def generate(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("generate", kwargs))
        return {
            "provider": kwargs.get("provider"),
            "provider_label": "Seedream 5.5",
            "text_mode": "ai",
            "target": kwargs["target"],
            "label": "推广图",
            "model": "doubao-seedream-5-5-261028",
            "size": "640x360",
            "api_size": "1280x720",
            "aspect": "16:9",
            "prompt": "test prompt",
            "media_type": "image/png",
            "data_url": "data:image/png;base64,AAAA",
            "generated_at": 1,
        }

    async def close(self) -> None:
        return None


def test_web_ai_routes(tmp_path: Any) -> None:
    service = _FakeAIService()
    app = create_app(
        _settings(tmp_path),
        manager=_FakeManager(),
        access_password="test-password",
        enable_automation=False,
        ai_service=service,
    )
    with TestClient(app) as client:
        assert client.get("/api/ai/config").status_code == 401
        client.post("/api/auth/login", json={"password": "test-password"})

        response = client.get("/api/ai/config")
        assert response.status_code == 200
        assert (
            response.json()["data"]["providers"]["zhipu"]["configured"]
            is True
        )

        response = client.post(
            "/api/ai/config",
            json={"provider": "seedream", "token": "secret-token"},
        )
        assert response.status_code == 200
        assert ("save", "seedream", "secret-token") in service.calls

        response = client.post(
            "/api/ai/generate",
            json={
                "provider": "seedream",
                "target": "ad_photo",
                "title": "夜游广州",
                "subtitle": "发现城市另一面",
                "theme_color": "#2f80ed",
                "style": "neon",
                "layout": "left",
                "extra": "",
                "variation": 1,
            },
        )
        assert response.status_code == 200
        assert response.json()["data"]["size"] == "640x360"
        generate_call = [call for call in service.calls if call[0] == "generate"][0]
        assert generate_call[1]["variation"] == 1
        assert generate_call[1]["target"] == "ad_photo"
        assert generate_call[1]["provider"] == "seedream"

        response = client.post(
            "/api/ai/generate",
            json={
                "target": "bot_avatar",
                "title": "",
                "theme_color": "auto",
                "style": "logo",
                "layout": "center",
                "show_text": False,
            },
        )
        assert response.status_code == 200
        avatar_call = [
            call for call in service.calls if call[0] == "generate"
        ][-1]
        assert avatar_call[1]["target"] == "bot_avatar"
        assert avatar_call[1]["title"] == ""
        assert avatar_call[1]["show_text"] is False

        response = client.delete("/api/ai/config?provider=seedream")
        assert response.status_code == 200
        assert ("clear", "seedream") in service.calls


async def test_ai_store_roundtrip(tmp_path: Any) -> None:
    store = ChannelStore(str(tmp_path / "ai.db"))
    await store.init()
    try:
        row = await store.save_ai_config(
            provider="zhipu", token="secret", model="cogview-4"
        )
        assert row["token"] == "secret"
        stored = await store.get_ai_config("zhipu")
        assert stored is not None
        assert stored["model"] == "cogview-4"
        await store.delete_ai_config("zhipu")
        assert await store.get_ai_config("zhipu") is None
    finally:
        await store.close()
