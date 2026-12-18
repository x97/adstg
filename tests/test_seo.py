from __future__ import annotations

import json
import re
from typing import Any

from fastapi.testclient import TestClient

from app.channel_tool.seo import INDEXNOW_KEY, SITE_URL
from app.channel_tool.web import create_app
from app.config import Settings


class _Manager:
    async def initialize(self) -> None:
        return None

    async def start(self) -> None:
        return None

    async def shutdown(self) -> None:
        return None


def _client(tmp_path: Any) -> TestClient:
    settings = Settings(
        _env_file=None,
        channel_tool_password="test-password",
        channel_tool_session_dir=str(tmp_path / "sessions"),
        channel_tool_db_path=str(tmp_path / "channel_tool.db"),
        channel_tool_auto_connect=False,
        admin_enable_scheduler=False,
    )
    app = create_app(
        settings,
        manager=_Manager(),
        access_password="test-password",
        enable_automation=False,
    )
    return TestClient(app)


def test_robots_and_sitemap(tmp_path: Any) -> None:
    with _client(tmp_path) as client:
        robots = client.get("/robots.txt")
        assert robots.status_code == 200
        assert robots.headers["content-type"].startswith("text/plain")
        assert "Allow: /" in robots.text
        assert "Disallow: /portal" in robots.text
        assert "Disallow: /tgadmin" in robots.text
        assert f"Sitemap: {SITE_URL}/sitemap.xml" in robots.text

        sitemap = client.get("/sitemap.xml")
        assert sitemap.status_code == 200
        assert sitemap.headers["content-type"].startswith("application/xml")
        assert f"<loc>{SITE_URL}/</loc>" in sitemap.text


def test_indexnow_key_file(tmp_path: Any) -> None:
    with _client(tmp_path) as client:
        response = client.get(f"/{INDEXNOW_KEY}.txt")
        assert response.status_code == 200
        assert response.text == INDEXNOW_KEY
        assert len(INDEXNOW_KEY) == 32


def test_landing_seo_metadata_and_structured_data(tmp_path: Any) -> None:
    with _client(tmp_path) as client:
        response = client.get("/")
        assert response.status_code == 200
        html = response.text
        assert '<link rel="canonical" href="https://www.adstg.org/">' in html
        assert (
            '<meta property="og:image" '
            'content="https://www.adstg.org/og-cover.png">' in html
        )
        assert 'name="twitter:card" content="summary_large_image"' in html
        assert 'name="robots" content="index, follow' in html
        match = re.search(
            r'<script type="application/ld\+json">(.*?)</script>', html, re.S
        )
        assert match is not None
        data = json.loads(match.group(1))
        nodes = {node["@type"]: node for node in data["@graph"]}
        assert {"Organization", "WebSite", "FAQPage"} <= nodes.keys()
        faq_items = nodes["FAQPage"]["mainEntity"]
        assert len(faq_items) == 7
        for item in faq_items:
            assert item["name"] in html
            assert item["acceptedAnswer"]["text"]
        assert "/assets/" in html
        assert client.get("/og-cover.png").status_code == 200
        assert client.get("/apple-touch-icon.png").status_code == 200


def test_private_pages_are_noindex(tmp_path: Any) -> None:
    with _client(tmp_path) as client:
        portal = client.get("/portal", follow_redirects=False)
        assert portal.headers.get("x-robots-tag") == "noindex, nofollow"
        admin_login = client.get("/tgadmin/login", follow_redirects=False)
        assert admin_login.headers.get("x-robots-tag") == "noindex, nofollow"
        landing = client.get("/")
        assert "x-robots-tag" not in landing.headers
