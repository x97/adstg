"""Translate ``TELEGRAM_PROXY`` URLs into Telethon's proxy tuple format."""

from __future__ import annotations

from urllib.parse import unquote, urlparse

_DEFAULT_PORTS = {"http": 8080, "socks5": 1080, "socks4": 1080}

ProxyTuple = tuple[str, str, int, bool, str | None, str | None]


def parse_proxy_url(value: str) -> ProxyTuple | None:
    """Return a tuple accepted by Telethon, or ``None`` when no proxy is set.

    Supported schemes are ``http``, ``socks5`` and ``socks4``.  Telethon prefers
    ``python-socks`` when it is installed; the returned tuple matches its
    ``Proxy.create`` signature: (type, host, port, rdns, username, password).
    """
    raw = (value or "").strip()
    if not raw:
        return None

    parsed = urlparse(raw)
    scheme = parsed.scheme.lower()
    if scheme not in _DEFAULT_PORTS:
        raise ValueError("仅支持 http://、socks5://、socks4:// 代理")

    host = parsed.hostname
    if not host:
        raise ValueError("代理地址缺少主机名")

    try:
        port = parsed.port or _DEFAULT_PORTS[scheme]
    except ValueError as exc:
        raise ValueError("代理端口无效") from exc

    username = unquote(parsed.username) if parsed.username else None
    password = unquote(parsed.password) if parsed.password else None
    return (scheme, host, port, True, username, password)
