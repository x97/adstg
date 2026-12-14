"""Zhipu CogView-4 image generation for avatars and Telegram banners.

The generated image is returned as a data URL so the browser can show it and
hand it to the existing avatar/landing-page/ad-photo upload flows.  The API
token is stored in the local SQLite database (or read from the environment);
it is never returned by the config endpoints or written to logs.
"""

from __future__ import annotations

import asyncio
import base64
import html
import re
import time
from dataclasses import dataclass
from io import BytesIO
from typing import Any
from urllib.parse import urlsplit

import httpx
import structlog
from PIL import Image, ImageOps

from app.channel_tool.service import ToolError
from app.channel_tool.store import ChannelStore
from app.config import Settings

logger = structlog.get_logger(__name__)

ZHIPU_PROVIDER = "zhipu"
SEEDREAM_PROVIDER = "seedream"
DEFAULT_SEEDREAM_MODEL = "doubao-seedream-5-5-261028"
ARK_ACTIVATION_URL = (
    "https://console.volcengine.com/ark/region:ark+cn-beijing/"
    "openManagement?LLM=%7B%7D"
)
_MODEL_DEFAULT = "cogview-4"

IMAGE_PROVIDERS: dict[str, dict[str, str]] = {
    ZHIPU_PROVIDER: {
        "label": "智谱 CogView-4",
        "token_url": "https://bigmodel.cn/usercenter/proj-mgmt/apikeys",
    },
    SEEDREAM_PROVIDER: {
        "label": "Seedream 5.5",
        "token_url": "https://console.volcengine.com/ark/",
        "activation_url": ARK_ACTIVATION_URL,
    },
}
_MAX_PROMPT = 4000
_MAX_IMAGE_BYTES = 12 * 1024 * 1024
_THEME_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


@dataclass(frozen=True)
class ImageTarget:
    key: str
    label: str
    size: str
    api_size: str
    aspect: str
    purpose: str


TARGETS: dict[str, ImageTarget] = {
    "bot_avatar": ImageTarget(
        "bot_avatar",
        "机器人头像",
        "512x512",
        "1024x1024",
        "1:1",
        "Telegram 机器人圆形头像",
    ),
    "channel_avatar": ImageTarget(
        "channel_avatar",
        "频道头像",
        "512x512",
        "1024x1024",
        "1:1",
        "Telegram 频道圆形头像",
    ),
    "bot_landing": ImageTarget(
        "bot_landing",
        "机器人落地页图",
        "640x360",
        "1280x720",
        "16:9",
        "Telegram 机器人落地页横版横幅",
    ),
    "ad_photo": ImageTarget(
        "ad_photo",
        "推广图",
        "640x360",
        "1280x720",
        "16:9",
        "Telegram Ads 频道广告横版图片",
    ),
}

AVATAR_STYLES: dict[str, str] = {
    "logo": "极简品牌徽标，扁平矢量，干净背景，强识别度",
    "letter": "以汉字或字母为主体的字形标志，粗壮有力，适合小尺寸",
    "3d": "高质量 3D 图标，圆润材质，柔和体积光，精致质感",
    "mascot": "可爱但有质感的卡通 IP 形象，亲和力强，轮廓清晰",
    "geometric": "几何抽象符号，现代构成，简洁克制",
    "guochao": "新国潮印章与东方纹样，传统与现代结合，精致",
    "neon": "霓虹发光符号，高对比，夜景氛围，但保持头像清晰",
    "gradient": "渐变玻璃质感图标，弥散光晕与柔和色彩过渡，现代精致",
    "line": "极简单线标志，一笔成型的流畅线条，单色克制，高级留白",
    "clay": "3D 黏土质感图标，圆润软萌，柔和棚拍光，细腻体积感",
    "pixel": "像素艺术图标，复古游戏风，像素颗粒清晰，配色明快",
    "watercolor": "水彩手绘图标，柔和晕染与纸纹质感，文艺清新",
    "anime": "日系二次元角色或符号，赛璐璐上色，线条干净，明亮通透",
    "sticker": "贴纸风图标，粗描边，高饱和扁平配色，活泼醒目",
    "metallic": "金属浮雕徽章，拉丝纹理与高光反射，黑金高端质感",
}

AVATAR_LAYOUTS: dict[str, str] = {
    "center": "徽标居中，四周留出均匀边距，视觉重心稳定",
    "ring": "主文字沿圆形边缘环绕，中心为图形符号",
    "stacked": "图形在上、文字在下，纵向排列",
    "monogram": "单个汉字或字母放大作为主体，形成徽章",
    "badge": "徽章底板式，圆形或圆角方形底板包裹核心符号，类似应用图标",
    "orbit": "主符号居中，细轨道与点缀元素环绕，形成星系般的层次",
    "offset": "主体沿对角线错位排布，打破对称，留出呼吸感",
    "grid": "四宫格模块化布局，主体元素按网格分区排列",
}

STYLES: dict[str, str] = {
    "tech": "未来科技感，干净的数字光效，玻璃与金属质感，深色背景，高级商业海报",
    "minimal": "极简高级，留白充足，扁平化几何构图，干净背景，精致排版",
    "3d": "高质量 3D 渲染，柔和体积光，细腻材质，C4D 风格，立体字效",
    "neon": "霓虹赛博朋克，鲜艳霓虹光，夜景，高对比，电影感",
    "guochao": "新国潮，东方美学，山水云纹与印章元素，现代排版，精致质感",
    "photo": "写实商业摄影，电影级布光，浅景深，真实材质与光影",
    "illustration": "精致手绘插画，干净的线条与色块，温暖高级的质感",
    "flat": "扁平化插画，纯色块与几何图形，明快配色，现代简洁，无多余渐变",
    "gradient": "渐变流体与弥散光晕，玻璃拟态质感，柔和光影，时尚高级",
    "ink": "中国水墨画风，留白意境，氤氲墨色与写意笔触，东方典雅",
    "retro": "复古海报风，胶片颗粒质感，暖色泛黄调，上世纪印刷感",
    "pixel": "像素艺术，8-bit 复古游戏画面，像素颗粒清晰，配色明快",
    "clay": "3D 黏土渲染，圆润软萌，柔和棚拍光，细腻黏土质感",
    "luxury": "黑金轻奢风，深色背景，烫金与金属光泽，高端商务质感",
    "anime": "日系二次元动画风，赛璐璐上色，干净线条，明亮通透",
    "watercolor": "水彩晕染插画，透明叠色，纸纹质感，清新文艺",
    "isometric": "等距视角 3D 微缩场景，立体插画，几何秩序感",
}

LAYOUTS: dict[str, str] = {
    "center": "主体与文字居中聚焦，视觉重心稳定，层级清晰",
    "left": "左侧为文字信息区，右侧为主体视觉，左右平衡",
    "top": "上方为大标题区，下方为主体画面，纵向叙事",
    "diagonal": "对角线构图，画面有动势，文字与视觉元素错落排列",
    "emblem": "徽标式构图，核心符号居中，文字作为辅助元素",
    "right": "右侧为文字信息区，左侧为主体视觉，左右平衡",
    "bottom": "下方为文字信息区，上方为主体画面，稳定收尾",
    "frame": "画框式构图，四周留出装饰边框，主体聚于画面中央",
    "split": "左右对半分屏，一侧为信息色块，另一侧为主体画面",
    "band": "底部横向信息带，主体画面占据上方大部分，信息带整洁统一",
    "corner": "文字信息放在左下角，主体偏向右上方，形成对角呼应",
}

AD_PHOTO_SCENES: dict[str, str] = {
    "city_night": "城市夜景，霓虹灯火、城市天际线与夜景光晕",
    "luxury_architecture": "高端建筑，现代建筑立面、精致材质与高级空间感",
    "mechanical": "机械与精密结构，金属零件、齿轮与精密仪器",
    "home": "居家场景，温馨室内、家居陈设与自然光",
    "spa": "SPA 水疗场景，石材、香薰、绿植与放松氛围",
    "stage": "舞台与现场，舞台灯光、演出现场与观众氛围",
    "finance_data": "金融数据场景，K 线图、数据图表、交易终端与数字光效，专业克制",
    "sports_economy": "体育经济场景，体育场馆、赛事转播、运动装备与商业赞助氛围，充满动感",
}

# "auto" lets the prompt pick a scene from the ad copy.  Keep the order:
# finance and sports are the most specific new categories.
_AUTO_SCENE_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "finance_data",
        (
            "金融",
            "股票",
            "股市",
            "基金",
            "投资",
            "理财",
            "交易",
            "行情",
            "证券",
            "期货",
            "外汇",
            "银行",
            "保险",
            "财经",
            "k线",
            "加密货币",
            "比特币",
            "区块链",
        ),
    ),
    (
        "sports_economy",
        (
            "体育",
            "足球",
            "篮球",
            "赛事",
            "比赛",
            "联赛",
            "运动",
            "健身",
            "球队",
            "球员",
            "球迷",
            "奥运",
            "世界杯",
            "欧冠",
            "赞助",
            "电竞",
        ),
    ),
    ("stage", ("舞台", "演出", "演唱会", "音乐节", "剧场", "表演", "直播")),
    ("mechanical", ("机械", "汽车", "工业", "零件", "齿轮", "引擎", "维修")),
    ("home", ("家居", "装修", "居家", "家具", "收纳")),
    ("spa", ("spa", "水疗", "美容", "养生", "按摩", "放松")),
    (
        "luxury_architecture",
        ("建筑", "地产", "豪宅", "楼盘", "酒店", "商业中心", "写字楼"),
    ),
    ("city_night", ("城市", "夜景", "同城", "出行", "商圈", "夜游", "导航")),
)

_TEXT_SAFE_AREAS: dict[str, str] = {
    "center": "在画面中部保留干净、低对比度的文字安全区",
    "left": "在画面左侧约 55% 的区域保留干净、低对比度的文字安全区",
    "top": "在画面上方约 40% 的区域保留干净、低对比度的文字安全区",
    "diagonal": "在画面左下区域保留干净、低对比度的文字安全区",
    "emblem": "在画面下方约 35% 的区域保留干净、低对比度的文字安全区",
    "right": "在画面右侧约 55% 的区域保留干净、低对比度的文字安全区",
    "bottom": "在画面下方约 35% 的区域保留干净、低对比度的文字安全区",
    "frame": "在画框内部下方约 30% 的区域保留干净、低对比度的文字安全区",
    "split": "在画面左半侧保留干净、低对比度的文字安全区",
    "band": "在画面下方约 35% 的区域保留干净、低对比度的文字安全区",
    "corner": "在画面左下角保留干净、低对比度的文字安全区",
}

_COLOR_NAMES: dict[str, str] = {
    "#2f80ed": "科技蓝",
    "#00a8a8": "青绿色",
    "#27ae60": "翡翠绿",
    "#8e44ad": "紫罗兰",
    "#e84393": "玫红色",
    "#ff8fb1": "樱花粉",
    "#f2994a": "暖橙色",
    "#eb5757": "中国红",
    "#1f1f1f": "黑金色",
}


def _match_auto_scene(*texts: str) -> str:
    """Pick a concrete scene from the ad copy, defaulting to city night."""
    haystack = " ".join(texts).casefold()
    for scene, keywords in _AUTO_SCENE_KEYWORDS:
        if any(keyword.casefold() in haystack for keyword in keywords):
            return scene
    return "city_night"


def build_prompt(
    *,
    target: str,
    title: str,
    subtitle: str = "",
    theme_color: str = "auto",
    style: str = "",
    layout: str = "",
    scene: str = "",
    extra: str = "",
    show_text: bool = True,
    provider: str = ZHIPU_PROVIDER,
    variation: int = 0,
) -> str:
    """Build a controlled Chinese prompt from the operator's choices."""
    info = TARGETS.get(target)
    if info is None:
        raise ToolError("AI_TARGET_INVALID", "不支持的图片用途", status=400)
    if provider not in IMAGE_PROVIDERS:
        raise ToolError("AI_PROVIDER_INVALID", "不支持的 AI 生图服务", status=400)
    is_avatar = target in {"bot_avatar", "channel_avatar"}
    clean_title = _clean_text(title, "大标题", 30, required=show_text)
    clean_subtitle = _clean_text(subtitle, "小标题", 60)
    clean_scene = _clean_text(scene, "场景元素", 32)
    clean_extra = _clean_text(extra, "补充描述", 200)
    styles = AVATAR_STYLES if is_avatar else STYLES
    layouts = AVATAR_LAYOUTS if is_avatar else LAYOUTS
    style = style or ("logo" if is_avatar else "tech")
    layout = layout or "center"
    if style not in styles:
        raise ToolError("AI_STYLE_INVALID", "不支持的图片风格", status=400)
    if layout not in layouts:
        raise ToolError("AI_LAYOUT_INVALID", "不支持的布局", status=400)
    if clean_scene == "auto" and not is_avatar:
        clean_scene = _match_auto_scene(
            clean_title, clean_subtitle, clean_extra
        )
    if clean_scene and clean_scene != "auto" and clean_scene not in AD_PHOTO_SCENES:
        raise ToolError("AI_SCENE_INVALID", "不支持的场景元素", status=400)
    color_text = _color_text(theme_color)
    scene_part = (
        f"场景元素：{AD_PHOTO_SCENES[clean_scene]}。"
        if clean_scene and clean_scene != "auto" and not is_avatar
        else ""
    )
    extra_part = f"补充画面内容：{clean_extra}。" if clean_extra else ""
    variation_part = _variation_text(variation)
    render_text = provider == SEEDREAM_PROVIDER and show_text

    if is_avatar:
        text_instruction = ""
        text_exclusion = (
            "画面中不要出现任何文字、汉字、字母、数字、Logo 字样、水印、二维码、"
            "电话号码、网址、签名、平台 UI、细碎小字或多余边框；"
            "只生成纯图形或图形符号，后期文字由网页单独排版。"
        )
        if render_text:
            title_text = clean_title[:1] if layout == "monogram" else clean_title
            text_instruction = (
                f"画面中需要准确显示中文标题「{title_text}」。"
                "文字必须清晰、完整、无错字、无乱码、无缺笔、无变形；"
                "文字与图形要自然融合，适合在圆形头像中缩小显示。"
            )
            text_exclusion = (
                "除上述标题文字外，不要出现其他文字、字母、数字、水印、二维码、"
                "电话号码、网址、签名、平台 UI 或多余边框。"
            )
        prompt = (
            f"生成一张用于 {info.purpose} 的方形品牌图形，1:1 构图。"
            f"设计方向：{styles[style]}。"
            f"配色：{color_text}。构图：{layouts[layout]}。"
            "整体应像专业的品牌 Logo 或应用图标，而不是宣传海报；"
            "画面必须简洁、有高辨识度，适合在聊天列表中缩小显示。"
            "核心元素必须位于画面中心安全区，四周预留至少 12% 的边距；"
            "头像最终会以圆形显示，不要让主体或文字靠近边缘。"
            f"{text_instruction}{extra_part}{text_exclusion}{variation_part}"
        )
    else:
        purpose = (
            "Telegram Ads 频道广告"
            if target == "ad_photo"
            else "Telegram 机器人落地页"
        )
        safe_area = _TEXT_SAFE_AREAS.get(layout, _TEXT_SAFE_AREAS["center"])
        text_instruction = ""
        text_exclusion = (
            "画面中不要出现任何文字、汉字、字母、数字、Logo 字样、水印、二维码、"
            "电话号码、网址、签名、伪造的 Telegram 界面、Ad 标识或平台广告角标；"
            "只生成无文字的主视觉画面，文字后期由网页单独排版。"
        )
        if render_text:
            text_instruction = (
                f"画面中需要准确排版中文大标题「{clean_title}」"
                + (
                    f"，小标题「{clean_subtitle}」"
                    if clean_subtitle
                    else ""
                )
                + "。文字必须清晰、完整、无错字、无乱码、无缺笔、无变形；"
                "标题与小标题要有清晰的视觉层级，并与画面风格自然融合。"
            )
            text_exclusion = (
                "除上述标题和小标题外，不要出现其他文字、字母、数字、水印、二维码、"
                "电话号码、网址、签名、伪造的 Telegram 界面、Ad 标识或平台广告角标。"
            )
        prompt = (
            f"生成一张用于 {purpose} 的 16:9 横版主视觉图片。"
            f"图片风格：{styles[style]}。"
            f"配色：{color_text}。构图：{layouts[layout]}。"
            f"{safe_area}；主体不要占据文字安全区，"
            "图片后续会居中裁切为 640×360。"
            f"{text_instruction}{scene_part}{extra_part}{text_exclusion}"
            "画面要有商业广告级的完成度。"
            f"{variation_part}"
        )
    if len(prompt) > _MAX_PROMPT:
        raise ToolError("AI_PROMPT_TOO_LONG", "提示词过长，请精简输入", status=400)
    return prompt


def _clean_text(value: str, label: str, limit: int, *, required: bool = False) -> str:
    clean = " ".join(str(value or "").split())
    if required and not clean:
        raise ToolError("AI_TEXT_REQUIRED", f"请填写{label}", status=400)
    if len(clean) > limit:
        raise ToolError(
            "AI_TEXT_TOO_LONG",
            f"{label}不能超过 {limit} 个字符",
            status=400,
        )
    return clean


def _color_text(value: str) -> str:
    raw = (value or "auto").strip()
    if raw.lower() == "auto":
        return "由你根据主题自动搭配高级、协调的配色"
    if not _THEME_RE.fullmatch(raw):
        raise ToolError("AI_COLOR_INVALID", "主题色格式不正确", status=400)
    name = _COLOR_NAMES.get(raw.lower())
    if name:
        return f"以{name} {raw} 为主色，搭配同色系深浅变化和少量对比色"
    return f"以 {raw} 为主色，搭配同色系深浅变化和少量对比色"


def _variation_text(variation: int) -> str:
    if variation <= 0:
        return ""
    variants = (
        "本次请换一种主体位置与镜头距离。",
        "本次请改变光影方向，增加背景层次。",
        "本次请调整元素排列和视觉节奏。",
        "本次请使用另一种视角与空间关系。",
    )
    return variants[(variation - 1) % len(variants)]


class AIImageService:
    """Image generation facade for Zhipu CogView-4 and Seedream 5.5."""

    def __init__(
        self,
        settings: Settings,
        store: ChannelStore,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._store = store
        self._bases = {
            ZHIPU_PROVIDER: settings.zhipu_api_base.rstrip("/"),
            SEEDREAM_PROVIDER: settings.seedream_api_base.rstrip("/"),
        }
        self._default_models = {
            ZHIPU_PROVIDER: (
                settings.zhipu_image_model.strip() or _MODEL_DEFAULT
            ),
            SEEDREAM_PROVIDER: (
                settings.seedream_image_model.strip() or DEFAULT_SEEDREAM_MODEL
            ),
        }
        self._proxies = {
            ZHIPU_PROVIDER: settings.zhipu_api_proxy.strip() or None,
            SEEDREAM_PROVIDER: settings.seedream_api_proxy.strip() or None,
        }
        self._clients = {
            provider: httpx.AsyncClient(
                timeout=httpx.Timeout(120.0, connect=20.0),
                proxy=proxy,
                transport=transport,
            )
            for provider, proxy in self._proxies.items()
        }

    async def close(self) -> None:
        for client in self._clients.values():
            await client.aclose()

    async def config(self) -> dict[str, Any]:
        providers: dict[str, dict[str, Any]] = {}
        for provider in IMAGE_PROVIDERS:
            providers[provider] = await self._provider_config(provider)
        configured = [
            provider
            for provider, item in providers.items()
            if item["configured"]
        ]
        default_provider = (
            SEEDREAM_PROVIDER
            if SEEDREAM_PROVIDER in configured
            else ZHIPU_PROVIDER
            if ZHIPU_PROVIDER in configured
            else SEEDREAM_PROVIDER
        )
        return {
            "default_provider": default_provider,
            "providers": providers,
        }

    async def _provider_config(self, provider: str) -> dict[str, Any]:
        row = await self._store.get_ai_config(provider)
        db_token = str(row.get("token") or "").strip() if row else ""
        env_token = self._env_token(provider)
        if db_token:
            source = "database"
        elif env_token:
            source = "environment"
        else:
            source = "none"
        meta = IMAGE_PROVIDERS[provider]
        result = {
            "provider": provider,
            "label": meta["label"],
            "token_url": meta["token_url"],
            "configured": bool(db_token or env_token),
            "source": source,
            "model": str(
                (row or {}).get("model") or self._default_models[provider]
            ),
            "updated_at": (row or {}).get("updated_at"),
            "api_base": self._bases[provider],
        }
        if meta.get("activation_url"):
            result["activation_url"] = meta["activation_url"]
        return result

    async def save_token(
        self, provider: str, token: str
    ) -> dict[str, Any]:
        if provider not in IMAGE_PROVIDERS:
            raise ToolError("AI_PROVIDER_INVALID", "不支持的 AI 生图服务", status=400)
        label = IMAGE_PROVIDERS[provider]["label"]
        clean = _normalize_token(token)
        if not clean:
            raise ToolError(
                "AI_TOKEN_REQUIRED",
                f"请输入 {label} 的 API Token",
                status=400,
            )
        if len(clean) > 4096 or any(ch.isspace() for ch in clean):
            raise ToolError(
                "AI_TOKEN_INVALID",
                f"{label} 的 API Token 格式不正确",
                status=400,
            )
        await self._store.save_ai_config(
            provider=provider,
            token=clean,
            model=self._default_models[provider],
        )
        return await self.config()

    async def clear_token(self, provider: str) -> dict[str, Any]:
        if provider not in IMAGE_PROVIDERS:
            raise ToolError("AI_PROVIDER_INVALID", "不支持的 AI 生图服务", status=400)
        await self._store.delete_ai_config(provider)
        return await self.config()

    async def generate(
        self,
        *,
        provider: str = ZHIPU_PROVIDER,
        target: str,
        title: str,
        subtitle: str = "",
        theme_color: str = "auto",
        style: str = "",
        layout: str = "",
        scene: str = "",
        extra: str = "",
        show_text: bool = True,
        variation: int = 0,
    ) -> dict[str, Any]:
        if provider not in IMAGE_PROVIDERS:
            raise ToolError("AI_PROVIDER_INVALID", "不支持的 AI 生图服务", status=400)
        info = TARGETS.get(target)
        if info is None:
            raise ToolError("AI_TARGET_INVALID", "不支持的图片用途", status=400)
        prompt = build_prompt(
            target=target,
            title=title,
            subtitle=subtitle,
            theme_color=theme_color,
            style=style,
            layout=layout,
            scene=scene,
            extra=extra,
            show_text=show_text,
            provider=provider,
            variation=variation,
        )
        token, model = await self._resolve_token(provider)
        client = self._clients[provider]
        base_url = self._bases[provider]
        label = IMAGE_PROVIDERS[provider]["label"]
        if provider == SEEDREAM_PROVIDER:
            payload: dict[str, Any] = {
                "model": model,
                "prompt": prompt,
                "size": info.api_size,
                "response_format": "url",
                "output_format": "jpeg",
                "watermark": False,
                "background": "opaque",
            }
        else:
            payload = {
                "model": model,
                "prompt": prompt,
                "size": info.api_size,
                "quality": "standard",
                "watermark_enabled": False,
            }
        try:
            response = await client.post(
                f"{base_url}/images/generations",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                json=payload,
            )
        except httpx.TimeoutException:
            raise ToolError(
                "AI_TIMEOUT",
                f"{label} 生图超时，请稍后重试",
                status=504,
            ) from None
        except httpx.HTTPError:
            raise ToolError(
                "AI_NETWORK_ERROR",
                f"无法连接 {label} API，请检查网络或对应代理配置",
                status=502,
            ) from None

        try:
            body = response.json()
        except ValueError:
            raise ToolError(
                "AI_API_ERROR",
                f"{label} 返回了无法解析的响应",
                status=502,
            ) from None
        if not isinstance(body, dict):
            raise ToolError(
                "AI_API_ERROR", f"{label} 返回格式不正确", status=502
            )
        if (
            response.status_code >= 400
            or body.get("error")
            or (body.get("code") and not body.get("data"))
        ):
            self._raise_api_error(provider, response.status_code, body)

        data = body.get("data")
        if not isinstance(data, list) or not data or not isinstance(data[0], dict):
            raise ToolError(
                "AI_EMPTY_RESULT",
                f"{label} 没有返回图片，请修改描述后重试",
                status=502,
            )
        first = data[0]
        raw_b64 = first.get("b64_json")
        image_url = str(first.get("url") or "")
        if raw_b64:
            try:
                image_data = base64.b64decode(str(raw_b64))
            except (ValueError, TypeError):
                raise ToolError(
                    "AI_IMAGE_INVALID", "生成的图片无法解码", status=502
                ) from None
        elif image_url.startswith("data:"):
            try:
                image_data = base64.b64decode(image_url.split(",", 1)[1])
            except (ValueError, IndexError, TypeError):
                raise ToolError(
                    "AI_IMAGE_INVALID", "生成的图片无法解码", status=502
                ) from None
        elif image_url:
            logger.info(
                "ai_image_url_received",
                provider=provider,
                host=(urlsplit(_normalize_image_url(image_url)).hostname or ""),
                length=len(image_url),
            )
            image_data, _ = await self._download_image(
                image_url, client, label
            )
        else:
            raise ToolError(
                "AI_EMPTY_RESULT", f"{label} 没有返回图片地址", status=502
            )
        if not image_data or len(image_data) > _MAX_IMAGE_BYTES:
            raise ToolError(
                "AI_IMAGE_INVALID", "返回的图片为空或过大", status=502
            )
        # Re-encode the provider image at its final display size.  This keeps
        # the payload small and drops EXIF/text metadata and other embedded
        # source information, so only the rendered pixels reach the browser.
        image_data, media_type = _prepare_display_image(image_data, info)
        data_url = (
            f"data:{media_type};base64,"
            f"{base64.b64encode(image_data).decode('ascii')}"
        )
        return {
            "provider": provider,
            "provider_label": label,
            "text_mode": "ai" if provider == SEEDREAM_PROVIDER else "browser",
            "target": target,
            "label": info.label,
            "model": model,
            "size": info.size,
            "api_size": info.api_size,
            "aspect": info.aspect,
            "prompt": prompt,
            "media_type": media_type,
            "data_url": data_url,
            "generated_at": time.time(),
        }

    async def _resolve_token(self, provider: str) -> tuple[str, str]:
        row = await self._store.get_ai_config(provider)
        db_token = str(row.get("token") or "").strip() if row else ""
        if db_token:
            return (
                db_token,
                str(
                    (row or {}).get("model")
                    or self._default_models[provider]
                ),
            )
        env_token = self._env_token(provider)
        if env_token:
            return env_token, self._default_models[provider]
        label = IMAGE_PROVIDERS[provider]["label"]
        raise ToolError(
            "AI_NOT_CONFIGURED",
            f"请先在账号管理中配置 {label} 的 API Token",
            status=409,
        )

    def _env_token(self, provider: str) -> str:
        if provider == ZHIPU_PROVIDER:
            return _normalize_token(
                self._settings.zhipu_api_token.get_secret_value()
            )
        return _normalize_token(
            self._settings.seedream_api_token.get_secret_value()
        )

    async def _download_image(
        self,
        url: str,
        configured_client: httpx.AsyncClient,
        label: str,
    ) -> tuple[bytes, str]:
        normalized = _normalize_image_url(url)
        if not normalized.lower().startswith("https://"):
            raise ToolError(
                "AI_IMAGE_INVALID",
                "返回的图片地址不安全",
                status=502,
            )
        host = (urlsplit(normalized).hostname or "").lower() or "未知主机"
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0 Safari/537.36"
            ),
            "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        }
        errors: list[str] = []
        clients: list[tuple[str, httpx.AsyncClient | None]] = [
            ("configured", configured_client),
            ("direct", None),
        ]
        for client_label, client in clients:
            own_client: httpx.AsyncClient | None = None
            if client is None:
                own_client = httpx.AsyncClient(
                    timeout=httpx.Timeout(60.0, connect=20.0),
                    trust_env=False,
                )
                client = own_client
            try:
                for attempt in range(2):
                    try:
                        response = await client.get(
                            normalized,
                            headers=headers,
                            follow_redirects=True,
                        )
                    except httpx.HTTPError as exc:
                        errors.append(
                            f"{client_label}:{type(exc).__name__}:{str(exc)[:120]}"
                        )
                        logger.warning(
                            "ai_image_download_error",
                            provider=label,
                            host=host,
                            client=client_label,
                            attempt=attempt + 1,
                            error_type=type(exc).__name__,
                            error=str(exc)[:240],
                        )
                        if attempt == 0:
                            await asyncio.sleep(0.5)
                            continue
                        break
                    if response.status_code == 200 and response.content:
                        return (
                            response.content,
                            response.headers.get("content-type", ""),
                        )
                    errors.append(f"{client_label}:HTTP {response.status_code}")
                    logger.warning(
                        "ai_image_download_status",
                        provider=label,
                        host=host,
                        client=client_label,
                        attempt=attempt + 1,
                        status=response.status_code,
                        content_type=response.headers.get("content-type", ""),
                        size=len(response.content),
                    )
                    if (
                        response.status_code in {408, 425, 429, 500, 502, 503, 504}
                        and attempt == 0
                    ):
                        await asyncio.sleep(1.0)
                        continue
                    break
            finally:
                if own_client is not None:
                    await own_client.aclose()

        try:
            download = await _download_with_aiohttp(normalized, headers)
        except Exception as exc:
            errors.append(f"aiohttp:{type(exc).__name__}:{str(exc)[:120]}")
            logger.warning(
                "ai_image_download_aiohttp_error",
                provider=label,
                host=host,
                error_type=type(exc).__name__,
                error=str(exc)[:240],
            )
        else:
            if download is not None:
                return download

        try:
            download = await asyncio.to_thread(
                _download_with_urllib, normalized, headers
            )
        except Exception as exc:
            errors.append(f"urllib:{type(exc).__name__}:{str(exc)[:120]}")
            logger.warning(
                "ai_image_download_urllib_error",
                provider=label,
                host=host,
                error_type=type(exc).__name__,
                error=str(exc)[:240],
            )
        else:
            if download is not None:
                return download

        reason = _download_reason(errors)
        logger.warning(
            "ai_image_download_failed",
            provider=label,
            host=host,
            reason=reason,
            errors=errors[-5:],
        )
        raise ToolError(
            "AI_IMAGE_DOWNLOAD_FAILED",
            f"无法下载{label}生成的图片（{host}：{reason}），"
            "请检查网络或代理配置后重试",
            status=502,
        )

    @staticmethod
    def _raise_api_error(
        provider: str, status_code: int, body: dict[str, Any]
    ) -> None:
        error = body.get("error")
        if isinstance(error, dict):
            code = str(error.get("code") or "")
            message = str(error.get("message") or "")
        else:
            code = str(body.get("code") or "")
            message = str(body.get("message") or "")
        message = " ".join(message.split())[:300] or f"HTTP {status_code}"
        lowered = message.lower()
        label = IMAGE_PROVIDERS[provider]["label"]
        if (
            code.lower() in {"modelnotopen", "model_not_open"}
            or "has not activated the model" in lowered
            or "activate the model service" in lowered
        ):
            raise ToolError(
                "AI_MODEL_NOT_ACTIVATED",
                f"{label} 模型尚未开通。请到火山方舟控制台 → 开通管理，"
                "开通 doubao-seedream-5-5-261028 后重试。"
                f"开通地址：{ARK_ACTIVATION_URL}",
                status=404,
                details={"activation_url": ARK_ACTIVATION_URL},
            )
        if (
            code.lower() in {"setlimitexceeded", "limit_exceeded"}
            or "set usage limit" in lowered
            or "safe experience mode" in lowered
            or "安心体验" in message
        ):
            raise ToolError(
                "AI_MODEL_USAGE_LIMIT",
                f"{label} 已开通，但「安心体验」用量额度已用完，模型服务被暂停。"
                "请到火山方舟控制台 → 开通管理 → 视觉模型，找到 "
                "Doubao-Seedream-5.5，关闭「安心体验模式」或调整用量上限后重试。"
                "注意：关闭后无法重新开启，超出免费额度会按量计费。"
                f"开通管理：{ARK_ACTIVATION_URL}",
                status=429,
                details={
                    "activation_url": ARK_ACTIVATION_URL,
                    "safe_experience": True,
                },
            )
        if status_code in {401, 403} or code in {
            "1000", "1001", "1002", "1003", "1004",
            "401", "403", "AuthenticationError", "InvalidApiKey",
        }:
            raise ToolError(
                "AI_TOKEN_INVALID",
                f"{label} Token 无效或已过期，请重新配置",
                status=401,
            )
        if status_code == 429 or code in {
            "1302", "1303", "1304", "1305", "1113", "429",
            "RateLimitExceeded", "QuotaExceeded",
        }:
            raise ToolError(
                "AI_RATE_LIMITED",
                f"{label} 请求过于频繁或额度不足，请稍后重试",
                status=429,
            )
        if any(word in message for word in ("敏感", "违规", "审核", "不安全")):
            raise ToolError(
                "AI_PROMPT_REJECTED",
                f"{label} 提示词未通过审核：{message}",
                status=400,
            )
        if any(word in lowered for word in ("余额", "欠费", "quota", "balance")):
            raise ToolError(
                "AI_BALANCE",
                f"{label} 账户余额或生图额度不足，请充值后重试",
                status=402,
            )
        raise ToolError(
            "AI_API_ERROR",
            f"{label} 返回错误：{message}",
            status=502,
        )


async def _download_with_aiohttp(
    url: str,
    headers: dict[str, str],
) -> tuple[bytes, str] | None:
    try:
        import aiohttp
    except ImportError:  # pragma: no cover - dependency is present in runtime
        return None
    timeout = aiohttp.ClientTimeout(total=60, connect=20)
    async with aiohttp.ClientSession(
        timeout=timeout,
        trust_env=False,
        headers=headers,
    ) as session:
        async with session.get(url, allow_redirects=True) as response:
            if response.status != 200:
                raise RuntimeError(f"HTTP {response.status}")
            data = await response.read()
            if not data:
                raise RuntimeError("empty response")
            return data, response.headers.get("Content-Type", "")


def _download_with_urllib(
    url: str,
    headers: dict[str, str],
) -> tuple[bytes, str] | None:
    import urllib.error
    import urllib.request

    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            if response.status != 200:
                raise RuntimeError(f"HTTP {response.status}")
            data = response.read(12 * 1024 * 1024 + 1)
            if not data:
                raise RuntimeError("empty response")
            return data, response.headers.get("Content-Type", "")
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code}") from exc


def _normalize_image_url(value: str) -> str:
    url = html.unescape(str(value or "")).strip().strip("\"'")
    if url.startswith("//"):
        url = f"https:{url}"
    elif url.startswith("http://"):
        url = f"https://{url[7:]}"
    elif url.startswith("/"):
        url = f"https://open.bigmodel.cn{url}"
    elif "://" not in url:
        url = f"https://{url}"
    return url.replace(" ", "%20")


def _download_reason(errors: list[str]) -> str:
    if not errors:
        return "未知错误"
    last = errors[-1]
    if "HTTP 403" in last:
        return "403，CDN 拒绝访问（链接过期、代理拦截或防盗链）"
    if "HTTP 404" in last:
        return "404，图片链接不存在或已过期"
    if "HTTP 401" in last:
        return "401，CDN 要求认证"
    if "Timeout" in last:
        return "连接超时"
    if "SSL" in last or "Certificate" in last or "CERTIFICATE" in last:
        return "TLS 证书校验失败（可能被代理拦截）"
    if "RemoteProtocol" in last or "ReadError" in last or "Connect" in last:
        return "连接被中断或网络不可达"
    if "Network" in last:
        return "网络连接失败"
    if "InvalidURL" in last:
        return "图片地址格式无效"
    if "HTTP " in last:
        return last.rsplit("HTTP ", 1)[1].split(":", 1)[0]
    return last.split(":", 2)[-1][:80] or "下载失败"


def _normalize_token(value: str) -> str:
    token = (value or "").strip()
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    return token


def _detect_media_type(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    raise ToolError(
        "AI_IMAGE_INVALID",
        "智谱返回的内容不是有效图片",
        status=502,
    )


def _prepare_display_image(
    data: bytes, info: ImageTarget
) -> tuple[bytes, str]:
    """Downscale, center-crop and re-encode an AI image for display.

    A fresh RGB JPEG is written from the decoded pixels only, so provider
    metadata (EXIF, PNG text chunks, ICC profiles) is not passed through.
    """
    try:
        with Image.open(BytesIO(data)) as source:
            source.load()
            image = ImageOps.exif_transpose(source)
            if image.mode in {"RGBA", "LA"} or (
                image.mode == "P" and "transparency" in image.info
            ):
                rgba = image.convert("RGBA")
                flattened = Image.new("RGB", rgba.size, (255, 255, 255))
                flattened.paste(rgba, mask=rgba.getchannel("A"))
                rgb = flattened
            else:
                rgb = image.convert("RGB")
            width, height = (int(part) for part in info.size.split("x", 1))
            fitted = ImageOps.fit(
                rgb,
                (width, height),
                method=Image.Resampling.LANCZOS,
            )
            output = BytesIO()
            fitted.save(
                output,
                format="JPEG",
                quality=82,
                optimize=True,
                progressive=True,
            )
    except Exception:  # noqa: BLE001 - provider data may be malformed
        raise ToolError(
            "AI_IMAGE_INVALID", "生成的图片无法处理", status=502
        ) from None
    return output.getvalue(), "image/jpeg"


