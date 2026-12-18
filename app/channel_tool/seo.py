"""Search-engine endpoints for the public landing page.

Serves robots.txt, sitemap.xml and the IndexNow key file, plus the social
preview images referenced by the landing page metadata.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, PlainTextResponse, Response

_STATIC_DIR = Path(__file__).resolve().parent / "static"

SITE_URL = "https://www.adstg.org"
# Host verification key for IndexNow (Bing, Yandex, Seznam, Naver).
# The same value is returned at /<key>.txt and sent with URL submissions.
INDEXNOW_KEY = "85ab7b2f9bacffd60bae555958516216"
SITEMAP_LAST_MODIFIED = "2026-12-18"

_ROBOTS_TXT = f"""User-agent: *
Allow: /
Disallow: /api/
Disallow: /portal
Disallow: /tgadmin
Disallow: /admin
Disallow: /login
Disallow: /passwd_login
Disallow: /healthz
Disallow: /readyz
Disallow: /version

Sitemap: {SITE_URL}/sitemap.xml
"""

_SITEMAP_XML = f"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url>
    <loc>{SITE_URL}/</loc>
    <lastmod>{SITEMAP_LAST_MODIFIED}</lastmod>
    <changefreq>weekly</changefreq>
    <priority>1.0</priority>
  </url>
</urlset>
"""


def register_seo_routes(app: FastAPI) -> None:
    @app.get("/robots.txt", include_in_schema=False)
    async def robots_txt() -> Response:
        return PlainTextResponse(
            _ROBOTS_TXT, media_type="text/plain; charset=utf-8"
        )

    @app.get("/sitemap.xml", include_in_schema=False)
    async def sitemap_xml() -> Response:
        return Response(
            content=_SITEMAP_XML,
            media_type="application/xml; charset=utf-8",
        )

    @app.get(f"/{INDEXNOW_KEY}.txt", include_in_schema=False)
    async def indexnow_key() -> Response:
        return PlainTextResponse(
            INDEXNOW_KEY, media_type="text/plain; charset=utf-8"
        )

    @app.get("/og-cover.png", include_in_schema=False)
    async def og_cover_png() -> Response:
        return FileResponse(
            _STATIC_DIR / "og-cover.png",
            media_type="image/png",
        )

    @app.get("/apple-touch-icon.png", include_in_schema=False)
    async def apple_touch_icon_png() -> Response:
        return FileResponse(
            _STATIC_DIR / "apple-touch-icon.png",
            media_type="image/png",
        )
