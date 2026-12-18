"""Run the channel tool with ``python -m app.channel_tool``."""

from __future__ import annotations

import argparse
import ipaddress
import os
import sys

import uvicorn

from app.channel_tool.web import create_app
from app.config import Settings


def is_loopback_host(host: str) -> bool:
    value = (host or "").strip()
    if value.lower() == "localhost":
        return True
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    try:
        return ipaddress.ip_address(value).is_loopback
    except ValueError:
        return False


def validate_bind(settings: Settings, host: str) -> None:
    if is_loopback_host(host):
        return
    password = settings.channel_tool_password.get_secret_value().strip()
    if not password:
        raise RuntimeError(
            "监听非本机地址时必须设置 CHANNEL_TOOL_PASSWORD（至少 8 位），否则拒绝启动"
        )
    if len(password) < 8:
        raise RuntimeError("CHANNEL_TOOL_PASSWORD 至少 8 位")


_PLACEHOLDER_KEYS = frozenset(
    {
        "change-me",
        "change-me-to-a-long-random-string",
        "changeme",
    }
)


def validate_production(settings: Settings) -> None:
    """Refuse to run production with generated passwords or plaintext tokens."""

    if settings.app_env.strip().lower() != "production":
        return
    password = settings.channel_tool_password.get_secret_value().strip()
    if len(password) < 12:
        raise RuntimeError(
            "APP_ENV=production 时必须显式设置至少 12 位的 CHANNEL_TOOL_PASSWORD"
        )
    encryption_key = (
        settings.token_encryption_key.get_secret_value().strip()
        or settings.clone_token_key.get_secret_value().strip()
    )
    if len(encryption_key) < 16 or encryption_key.lower() in _PLACEHOLDER_KEYS:
        raise RuntimeError(
            "APP_ENV=production 时必须设置至少 16 位的 TOKEN_ENCRYPTION_KEY"
            "（或 CLONE_TOKEN_KEY），且不能使用示例占位值"
        )


def _display_host(host: str) -> str:
    if host == "0.0.0.0":
        return "127.0.0.1"
    if ":" in host and not host.startswith("["):
        return f"[{host}]"
    return host


def main() -> int:
    # Session files are credentials; keep newly created files private.
    os.umask(0o077)
    parser = argparse.ArgumentParser(
        prog="python -m app.channel_tool",
        description="Telegram 频道创建/编辑/转让与内容投放网页工具",
    )
    parser.add_argument(
        "--host", default=None, help="监听地址（默认读 CHANNEL_TOOL_HOST）"
    )
    parser.add_argument(
        "--port", type=int, default=None, help="监听端口（默认读 CHANNEL_TOOL_PORT）"
    )
    args = parser.parse_args()

    try:
        settings = Settings()
    except Exception as exc:  # noqa: BLE001 - startup config must be readable
        print(f"读取配置失败：{exc}", file=sys.stderr)
        return 2

    host = args.host or settings.channel_tool_host
    port = args.port or settings.channel_tool_port
    try:
        validate_bind(settings, host)
        validate_production(settings)
    except RuntimeError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2

    app = create_app(settings)
    generated_password = getattr(app.state, "generated_access_password", None)

    print("adstg 已启动")
    print(f"  地址：http://{_display_host(host)}:{port}")
    print(f"  落地页：http://{_display_host(host)}:{port}/")
    print(f"  用户中心：http://{_display_host(host)}:{port}/portal")
    print(f"  管理后台：http://{_display_host(host)}:{port}/tgadmin")
    if generated_password:
        print(f"  网页访问密码（本次运行随机生成）：{generated_password}")
        print("  如需固定密码，请设置 CHANNEL_TOOL_PASSWORD。")
    else:
        print("  网页访问密码：使用 .env 中的 CHANNEL_TOOL_PASSWORD")
    print("  使用说明：docs/CHANNEL_TOOL.md")
    if not is_loopback_host(host):
        print(
            "  警告：当前监听非本机地址，请确保使用 HTTPS/内网隔离，且不要公开暴露。",
            file=sys.stderr,
        )

    uvicorn.run(
        app, host=host, port=port, log_level=settings.log_level.lower(), access_log=False
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
