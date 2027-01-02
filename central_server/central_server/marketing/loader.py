"""Load the landing page, its crawler files and its icon once at startup.

Mirrors :mod:`central_server.legal.loader`: everything here runs a single time
during ``create_app`` so per-request cost is one string or bytes copy rather
than a template render or a disk read. ``robots.txt`` and ``sitemap.xml`` are
small enough to build from f-strings; only the page itself needs Jinja.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape

from ..logging_setup import get_logger
from ..templates_dir import resolve_templates_dir
from .agent_pages import (
    AGENT_PAGES,
    AUTO_SCAN_CLIPS,
    AUTO_SCAN_SLUG,
    AUTO_SCAN_UPLOAD_DATE,
    DEMO_UPLOAD_DATE,
    LOCALHOST_PREVIEW_CLIPS,
    LOCALHOST_PREVIEW_SLUG,
    LOCALHOST_PREVIEW_UPLOAD_DATE,
    RICH_ANSWERS_CLIPS,
    RICH_ANSWERS_SLUG,
    RICH_ANSWERS_UPLOAD_DATE,
)

logger = get_logger(__name__)

_TEMPLATE_NAME = "marketing_landing.html"
_VOICE_TEMPLATE_NAME = "marketing_voice_input.html"
_AUTO_SCAN_TEMPLATE_NAME = "marketing_auto_scan.html"
_LOCALHOST_PREVIEW_TEMPLATE_NAME = "marketing_localhost_preview.html"
_RICH_ANSWERS_TEMPLATE_NAME = "marketing_rich_answers.html"
_FAVICON_RELATIVE_PATH = ("site", "img", "favicon.ico")

_SITE_ASSET_DIR = "site"

# Carved back out of the `/portal/` block below: this page is anonymous, is the
# URL submitted to Google Play Console's Data Safety form, and is linked from
# this site's own footer. Disallowing it would leave a linked-but-blocked URL
# that Search Console flags, on a site whose entire purpose is discoverability.
# Emitted before the disallows; RFC 9309 §2.2.2 longest-match makes the more
# specific rule win, and Google and Bing both honour it.
_ALLOWED = ("/portal/delete-account-info",)

# Only the surfaces a crawler could actually reach and index. `/privacy.html` is
# deliberately left crawlable — the Play listing links to it.
#
# Deliberately NOT listed: `/dashboard/`, `/docs`, `/redoc`, `/openapi.json`.
# Nothing public links to them, so a `Disallow` line buys no crawl budget, and
# naming them would publish the admin login's location and work against
# ``app._require_docs_admin``, which answers 404 on every rejection precisely so
# that a probe cannot tell docs-enabled-but-gated from docs-disabled. The same
# robots.txt is also served at api.mobaide.com (both hosts share one Caddy site
# block), which is exactly where a docs surface would live.
_DISALLOWED = ("/api/", "/portal/")


def render_landing(
    site_origin: str,
    app_origin: str,
    asset_version: str,
    *,
    templates_dir: Path | None = None,
) -> str:
    """Render the landing page to a complete HTML document.

    ``site_origin`` is the scheme-and-host the page advertises in its canonical,
    Open Graph, and JSON-LD URLs; ``app_origin`` is the browser client every
    sign-in affordance links to; ``asset_version`` is appended to same-origin
    asset URLs as a cache-busting query.

    Raises ``FileNotFoundError`` when the template is missing. Failing loudly at
    startup matches ``render_privacy`` and is much better than a deployment that
    boots and then serves an empty home page.
    """
    return _render_page(
        _TEMPLATE_NAME, site_origin, app_origin, asset_version, templates_dir
    )


def render_voice_input(
    site_origin: str,
    app_origin: str,
    asset_version: str,
    *,
    templates_dir: Path | None = None,
) -> str:
    """Render the ``/voice-input`` feature page; same contract as
    :func:`render_landing`."""
    return _render_page(
        _VOICE_TEMPLATE_NAME, site_origin, app_origin, asset_version, templates_dir
    )


def render_auto_scan(
    site_origin: str,
    app_origin: str,
    asset_version: str,
    *,
    templates_dir: Path | None = None,
) -> str:
    """Render the ``/auto-scan`` feature page; same contract as
    :func:`render_landing`. It shows the agent pages' demo switch, so it gets
    their clip records, and links every agent page."""
    return _render_page(
        _AUTO_SCAN_TEMPLATE_NAME,
        site_origin,
        app_origin,
        asset_version,
        templates_dir,
        slug=AUTO_SCAN_SLUG,
        clips=AUTO_SCAN_CLIPS,
        agents=AGENT_PAGES,
        demo_upload_date=AUTO_SCAN_UPLOAD_DATE,
    )


def render_localhost_preview(
    site_origin: str,
    app_origin: str,
    asset_version: str,
    *,
    templates_dir: Path | None = None,
) -> str:
    """Render the ``/localhost-preview`` feature page; same contract as
    :func:`render_landing`. It shows the agent pages' demo switch, so it gets
    their clip records."""
    return _render_page(
        _LOCALHOST_PREVIEW_TEMPLATE_NAME,
        site_origin,
        app_origin,
        asset_version,
        templates_dir,
        slug=LOCALHOST_PREVIEW_SLUG,
        clips=LOCALHOST_PREVIEW_CLIPS,
        demo_upload_date=LOCALHOST_PREVIEW_UPLOAD_DATE,
    )


def render_rich_answers(
    site_origin: str,
    app_origin: str,
    asset_version: str,
    *,
    templates_dir: Path | None = None,
) -> str:
    """Render the ``/rich-answers`` feature page; same contract as
    :func:`render_landing`. It shows the agent pages' demo switch, so it gets
    their clip records."""
    return _render_page(
        _RICH_ANSWERS_TEMPLATE_NAME,
        site_origin,
        app_origin,
        asset_version,
        templates_dir,
        slug=RICH_ANSWERS_SLUG,
        clips=RICH_ANSWERS_CLIPS,
        demo_upload_date=RICH_ANSWERS_UPLOAD_DATE,
    )


def render_agent_pages(
    site_origin: str,
    app_origin: str,
    asset_version: str,
    *,
    templates_dir: Path | None = None,
) -> dict[str, str]:
    """Render every ``/agents/<slug>`` page, keyed by slug; same contract as
    :func:`render_landing`. Each page gets its own registry entry plus the full
    list, which its "other agents" links are drawn from."""
    return {
        page.slug: _render_page(
            page.template,
            site_origin,
            app_origin,
            asset_version,
            templates_dir,
            agent=page,
            agents=AGENT_PAGES,
            demo_upload_date=DEMO_UPLOAD_DATE,
        )
        for page in AGENT_PAGES
    }


def _render_page(
    template_name: str,
    site_origin: str,
    app_origin: str,
    asset_version: str,
    templates_dir: Path | None,
    **extra: object,
) -> str:
    target = templates_dir if templates_dir is not None else resolve_templates_dir()
    template_path = target / template_name
    if not template_path.is_file():
        raise FileNotFoundError(f"marketing template missing: {template_path}")

    env = Environment(
        loader=FileSystemLoader(str(target)),
        # Autoescaping is what keeps an operator-supplied SITE_BASE_URL from
        # breaking out of the JSON-LD block or an attribute.
        autoescape=select_autoescape(default_for_string=True, default=True),
        undefined=StrictUndefined,
    )
    return env.get_template(template_name).render(
        site_origin=site_origin,
        app_origin=app_origin,
        asset_version=asset_version,
        **extra,
    )


def asset_version(static_dir: Path, fallback: str) -> str:
    """Short content hash over the whole site asset tree, for cache busting.

    Deliberately NOT the package version: ``deploy_central.py`` tars whatever is
    in the working tree, while ``__version__`` only moves when release-please
    bumps it. Two deploys can therefore ship different assets under the same
    version — and since ``static/site/**`` carries a 7-day TTL, a repeat visitor
    would pair fresh HTML (5-minute TTL) with week-stale CSS or images. Hashing
    the bytes makes the query change exactly when the bytes do.

    Hashes the **entire** tree rather than an enumerated list of the files the
    template happens to stamp today: an over-broad hash only busts a few extra
    URLs (harmless), whereas a list that drifts out of sync with the template
    silently reintroduces the week-stale bug for whatever it missed. Relative
    paths go into the digest too, so a rename alone changes the version.

    Falls back to ``fallback`` (the package version) when the tree is missing, so
    a partial checkout degrades to the old behaviour instead of failing startup.
    """
    root = static_dir / _SITE_ASSET_DIR
    if not root.is_dir():
        return fallback
    digest = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


def read_favicon(static_dir: Path) -> bytes | None:
    """Read the site icon once at startup, or ``None`` when it is absent.

    Unlike the page, a missing icon is not worth failing startup over — the
    route degrades to a 404. Pre-reading keeps the handler off the event loop:
    it is anonymous and crawler-facing (clients request ``/favicon.ico`` whether
    or not the document declares one), and ``FileResponse`` would otherwise
    ``stat`` and re-read 4 KB through the thread pool on every hit.
    """
    path = static_dir.joinpath(*_FAVICON_RELATIVE_PATH)
    if not path.is_file():
        return None
    return path.read_bytes()


def render_robots(site_origin: str) -> str:
    allow = "\n".join(f"Allow: {path}" for path in ("/", *_ALLOWED))
    disallow = "\n".join(f"Disallow: {path}" for path in _DISALLOWED)
    return (
        "User-agent: *\n"
        f"{allow}\n"
        f"{disallow}\n"
        "\n"
        f"Sitemap: {site_origin}/sitemap.xml\n"
    )


SITEMAP_PAGES = (
    ("/", "weekly", "1.0"),
    ("/voice-input", "monthly", "0.8"),
    ("/auto-scan", "monthly", "0.8"),
    ("/localhost-preview", "monthly", "0.8"),
    ("/rich-answers", "monthly", "0.8"),
    *((page.path, "monthly", "0.8") for page in AGENT_PAGES),
    ("/privacy.html", "monthly", "0.3"),
)

LASTMOD_STATE_FILENAME = "site_lastmod.json"

# The ``?v=`` asset hash moves with CSS and images, which is not a text change.
_ASSET_QUERY = re.compile(r"\?v=[0-9A-Za-z._+-]+")


def stamp_lastmod(
    state_path: Path, pages: dict[str, str], now: datetime
) -> dict[str, str]:
    """Return each page's sitemap ``lastmod``: when its served text last changed.

    Google trusts ``lastmod`` only while it stays accurate, and the site goes
    live on a central-server deploy, not on a merge. So the date comes from the
    running server: a page keeps its recorded date while its fingerprint
    matches, and a new or changed page gets ``now``. A restart changes nothing.
    The record lives beside the database, on the volume that survives deploys.
    A missing or unreadable record restamps every page once.
    """
    try:
        record = json.loads(state_path.read_text(encoding="utf-8"))
        if not isinstance(record, dict):
            record = {}
    except (OSError, ValueError):
        record = {}

    stamp = now.replace(microsecond=0).isoformat()
    lastmods: dict[str, str] = {}
    updated: dict[str, dict[str, str]] = {}
    for path, text in pages.items():
        fingerprint = hashlib.sha256(
            _ASSET_QUERY.sub("", text).encode()
        ).hexdigest()
        entry = record.get(path)
        if (
            isinstance(entry, dict)
            and entry.get("sha256") == fingerprint
            and isinstance(entry.get("lastmod"), str)
        ):
            lastmods[path] = entry["lastmod"]
        else:
            lastmods[path] = stamp
        updated[path] = {"sha256": fingerprint, "lastmod": lastmods[path]}

    if updated != record:
        tmp = state_path.with_name(state_path.name + ".tmp")
        try:
            tmp.write_text(json.dumps(updated, indent=2), encoding="utf-8")
            os.replace(tmp, state_path)
        except OSError as exc:
            logger.warning(
                "sitemap.lastmod_not_saved "
                f"{state_path}: {exc}. Changed pages get a new lastmod on every "
                "restart until the record can be written."
            )
    return lastmods


def render_sitemap(site_origin: str, lastmods: dict[str, str]) -> str:
    """Sitemap covering the public, indexable pages; ``lastmods`` comes from
    :func:`stamp_lastmod`."""
    # XML-escaped, unlike the HTML path where Jinja autoescaping covers it. An
    # `&` in the configured origin would otherwise emit XML that every crawler
    # rejects outright.
    urls = "".join(
        f"<url><loc>{xml_escape(site_origin + path)}</loc>"
        f"<lastmod>{lastmods[path]}</lastmod>"
        f"<changefreq>{freq}</changefreq>"
        f"<priority>{priority}</priority></url>"
        for path, freq, priority in SITEMAP_PAGES
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"{urls}"
        "</urlset>"
    )
