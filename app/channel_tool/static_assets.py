"""Version stamps for the browser-facing static assets.

The version is a content hash of the HTML/CSS/JS files used by the landing
page and the user portal.  It changes on the next service start after a
deploy, which lets open pages notice the update and reload with fresh files.
"""

from __future__ import annotations

import hashlib
import re
from functools import lru_cache
from pathlib import Path

from fastapi.responses import HTMLResponse

_STATIC_DIR = Path(__file__).resolve().parent / "static"
# Bump when the asset URL/rendering scheme changes, so open pages pick it up.
_ASSET_VERSION_SCHEMA = "path-v1"
_VERSION_FILES = (
    "index.html",
    "style.css",
    "app.js",
    "landing.html",
    "landing.css",
    "landing.js",
    "portal.html",
    "portal.css",
    "portal.js",
    "portal_login.html",
    "portal-login.js",
    "telegram-web-app.js",
    "version-check.js",
)
_VERSIONED_FILENAMES = frozenset(
    {
        "style.css",
        "app.js",
        "landing.css",
        "landing.js",
        "portal.css",
        "portal.js",
        "portal-login.js",
        "telegram-web-app.js",
        "version-check.js",
    }
)
_ASSET_REF_RE = re.compile(
    r'((?:href|src)=")(/(?:[A-Za-z0-9_.-]+)\.(?:css|js))(")'
)
_VERSION_META_RE = re.compile(r'<meta name="app-version"[^>]*>')
_VERSIONED_PATH_RE = re.compile(
    r"^/assets/([A-Za-z0-9]+)/([A-Za-z0-9_.-]+)$"
)


@lru_cache(maxsize=1)
def asset_version() -> str:
    """Return a short hash that changes whenever a versioned file changes."""
    digest = hashlib.sha256()
    digest.update(_ASSET_VERSION_SCHEMA.encode("utf-8"))
    digest.update(b"\0")
    for name in _VERSION_FILES:
        path = _STATIC_DIR / name
        if not path.is_file():
            continue
        digest.update(name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()[:12]


def versioned_asset_name(path: str) -> str | None:
    """Return the asset filename for a current, versioned asset URL."""
    match = _VERSIONED_PATH_RE.match(path)
    if not match:
        return None
    version, name = match.groups()
    if version != asset_version() or name not in _VERSIONED_FILENAMES:
        return None
    return name


def render_page(path: Path, *, watch_version: bool = False) -> HTMLResponse:
    """Serve an HTML page with versioned asset URLs and a version meta tag."""
    version = asset_version()
    html = path.read_text(encoding="utf-8")
    meta = f'<meta name="app-version" content="{version}">'
    if _VERSION_META_RE.search(html):
        html = _VERSION_META_RE.sub(meta, html, count=1)
    else:
        html = html.replace("</head>", f"  {meta}\n</head>", 1)
    # Path-based versions work even when the CDN caches by path and ignores
    # query strings.
    html = _ASSET_REF_RE.sub(
        lambda match: (
            f"{match.group(1)}/assets/{version}/"
            f"{match.group(2).lstrip('/')}{match.group(3)}"
        ),
        html,
    )
    if watch_version and "version-check.js" not in html:
        script = (
            f'  <script src="/assets/{version}/version-check.js" '
            "defer></script>\n"
        )
        html = html.replace("</body>", script + "</body>", 1)
    return HTMLResponse(html)
