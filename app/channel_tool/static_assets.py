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
_VERSION_FILES = (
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
_ASSET_REF_RE = re.compile(
    r'((?:href|src)=")(/(?:[A-Za-z0-9_.-]+)\.(?:css|js))(")'
)
_VERSION_META_RE = re.compile(r'<meta name="app-version"[^>]*>')


@lru_cache(maxsize=1)
def asset_version() -> str:
    """Return a short hash that changes whenever a versioned file changes."""
    digest = hashlib.sha256()
    for name in _VERSION_FILES:
        path = _STATIC_DIR / name
        if not path.is_file():
            continue
        digest.update(name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()[:12]


def render_page(path: Path, *, watch_version: bool = False) -> HTMLResponse:
    """Serve an HTML page with a versioned asset URLs and meta tag."""
    version = asset_version()
    html = path.read_text(encoding="utf-8")
    meta = f'<meta name="app-version" content="{version}">'
    if _VERSION_META_RE.search(html):
        html = _VERSION_META_RE.sub(meta, html, count=1)
    else:
        html = html.replace("</head>", f"  {meta}\n</head>", 1)
    html = _ASSET_REF_RE.sub(
        lambda match: (
            f"{match.group(1)}{match.group(2)}?v={version}{match.group(3)}"
        ),
        html,
    )
    if watch_version and "/version-check.js" not in html:
        script = (
            f'  <script src="/version-check.js?v={version}" defer></script>\n'
        )
        html = html.replace("</body>", script + "</body>", 1)
    return HTMLResponse(html)
