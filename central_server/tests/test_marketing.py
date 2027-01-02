"""Tests for the public marketing site served off the apex domain.

Covers the contract documented in ``docs/website.md``: the landing page's
cache and hardening headers, CSP self-containment (no inline style/script, no
cross-origin subresource), the consent-gated Google tag, the install
one-liners rendered once each, absolute social URLs on ``site_base_url``,
``/robots.txt`` and ``/sitemap.xml``, the static cache tiers, and the
``/voice-input``, ``/auto-scan`` and ``/agents/<slug>`` pages under the strict
site policy.
"""
from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest

from central_server.app import create_app
from central_server.marketing.agent_pages import (
    AGENT_PAGES,
    AUTO_SCAN_CLIPS,
    AUTO_SCAN_SLUG,
    LOCALHOST_PREVIEW_CLIPS,
    LOCALHOST_PREVIEW_SLUG,
    RICH_ANSWERS_CLIPS,
    RICH_ANSWERS_SLUG,
    DemoClip,
)
from central_server.marketing.loader import (
    LASTMOD_STATE_FILENAME,
    asset_version,
    render_landing,
    stamp_lastmod,
)
from central_server.static_files import resolve_static_dir

# Byte-identical to ``security_headers._LANDING_CSP`` and to
# ``test_security_headers.LANDING_CSP`` on purpose — keep the three in sync by
# changing none of them. The Google origins admit only the consent-gated
# gtag.js load; ``TestConsentBanner`` pins that the served HTML never carries
# it.
EXPECTED_CSP = (
    "default-src 'self'; "
    "script-src 'self' https://www.googletagmanager.com"
    " https://www.googleadservices.com https://www.google.com"
    " https://pagead2.googlesyndication.com"
    " https://googleads.g.doubleclick.net; "
    "img-src 'self' https://www.googletagmanager.com"
    " https://googleads.g.doubleclick.net https://www.google.com"
    " https://www.googleadservices.com"
    " https://pagead2.googlesyndication.com; "
    "connect-src 'self' https://pagead2.googlesyndication.com"
    " https://www.googleadservices.com https://googleads.g.doubleclick.net"
    " https://ad.doubleclick.net https://www.google.com; "
    "frame-src https://www.googletagmanager.com; "
    "base-uri 'none'; "
    "form-action 'none'; "
    "object-src 'none'; "
    "frame-ancestors 'none'"
)

HARDENING_HEADERS = (
    ("Content-Security-Policy", EXPECTED_CSP),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "strict-origin-when-cross-origin"),
)

# Every path the marketing router owns.
MARKETING_PATHS = (
    "/", "/voice-input", "/auto-scan", "/localhost-preview", "/rich-answers",
    "/robots.txt", "/sitemap.xml", "/favicon.ico",
    *(page.path for page in AGENT_PAGES),
)

# Byte-identical to ``security_headers._SITE_CSP``: the voice page carries no
# consent banner, so it must not inherit the landing page's Google origins.
SITE_CSP = (
    "default-src 'self'; "
    "base-uri 'none'; "
    "form-action 'none'; "
    "object-src 'none'; "
    "frame-ancestors 'none'"
)

# The only two surfaces a crawler could reach; /privacy.html stays crawlable.
UNINDEXABLE_PATHS = ("/api/", "/portal/")

# Naming these in a public file would publish the admin login's location and
# undercut ``app._require_docs_admin``, which answers 404 on every rejection so
# that a probe cannot tell docs-enabled-but-gated from docs-disabled. Nothing
# public links to them, so a Disallow line would buy no crawl budget either.
PATHS_ROBOTS_MUST_NOT_NAME = ("/dashboard/", "/docs", "/redoc", "/openapi.json")

ABSOLUTE_URL_PATTERNS = (
    pytest.param(
        re.compile(r'<link rel="canonical" href="([^"]+)"'), id="canonical"
    ),
    pytest.param(
        re.compile(r'<meta property="og:url" content="([^"]+)"'), id="og:url"
    ),
    pytest.param(
        re.compile(r'<meta property="og:image" content="([^"]+)"'), id="og:image"
    ),
    pytest.param(
        re.compile(r'<meta name="twitter:image" content="([^"]+)"'),
        id="twitter:image",
    ),
)

_SCRIPT_OPEN_TAG_RE = re.compile(r"<script\b[^>]*>")
# Leading whitespace keeps this from matching `data-style=`-style attributes.
_INLINE_STYLE_RE = re.compile(r"\sstyle\s*=")

# Tags that cause the browser to FETCH something, so each one is subject to the
# response's `default-src 'self'`. <meta> is excluded on purpose: its OG/Twitter
# `content=` URLs are scraper metadata, never fetched by the page.
_SUBRESOURCE_TAG_RE = re.compile(r"<(?:link|script|img)\b[^>]*>")
_SUBRESOURCE_URL_RE = re.compile(r'\s(?:src|href)="([^"]*)"')

# The host install one-liners. Kept verbatim rather than imported: this is the
# public page a first-time user copies from, and a silent edit to either string
# sends people to a URL that does not serve an installer.
INSTALL_COMMANDS = (
    "curl -fsSL https://get.mobaide.com/install.sh | bash",
    "irm https://get.mobaide.com/install.ps1 | iex",
)

_COPY_BUTTON_RE = re.compile(r"<button\b[^>]*\bdata-copy\b[^>]*>")
# `on...=` in a tag. CSP blocks event-handler attributes exactly as it blocks an
# inline <script>, and the copy button is the page's first interactive control.
_INLINE_HANDLER_RE = re.compile(r"<[a-z][^>]*\son[a-z]+\s*=", re.IGNORECASE)


@pytest.fixture
async def landing(client) -> str:
    response = await client.get("/")
    assert response.status_code == 200, response.text
    return response.text


@pytest.fixture
async def voice_page(client) -> str:
    response = await client.get("/voice-input")
    assert response.status_code == 200, response.text
    return response.text


def _capture(body: str, pattern: re.Pattern[str]) -> str:
    match = pattern.search(body)
    assert match is not None, f"rendered page has no match for {pattern.pattern!r}"
    return match.group(1)


class TestLandingPageResponse:
    async def test_apex_serves_html_with_the_documented_cache_window(
        self, client
    ) -> None:
        """The apex used to answer ``{"detail":"Not Found"}`` — a 404 there is
        the regression this whole feature exists to prevent."""
        response = await client.get("/")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/html")
        assert response.headers["Cache-Control"] == "public, max-age=300"

    @pytest.mark.parametrize("header,value", HARDENING_HEADERS)
    async def test_hardening_headers_are_set_exactly(
        self, client, header, value
    ) -> None:
        response = await client.get("/")
        assert response.headers[header] == value


class TestLandingCspSelfContainment:
    async def test_no_inline_style_attributes(self, landing) -> None:
        """``style-src`` falls back to ``default-src 'self'``, so an inline
        ``style=`` attribute would be dropped by the browser."""
        assert _INLINE_STYLE_RE.search(landing) is None

    async def test_every_script_is_external_or_a_data_block(
        self, landing
    ) -> None:
        """A ``ld+json`` block is data, not executable script, so CSP allows it;
        an inline JS block would be blocked outright."""
        tags = _SCRIPT_OPEN_TAG_RE.findall(landing)
        assert tags, "landing page has no <script> tags at all"
        inline = [
            tag
            for tag in tags
            if "src=" not in tag and 'type="application/ld+json"' not in tag
        ]
        assert inline == []

    async def test_no_subresource_is_loaded_cross_origin(self, landing) -> None:
        """A remote stylesheet, script, or image is silently blocked by the
        policy unless its origin is one of the Google entries — and those exist
        solely for the consent-gated runtime injection, never for markup.
        Without this guard a copy edit that adds a CDN script or a remote badge
        image would ship broken (or, on a Google origin, consent-bypassing)
        with every other test still green.

        ``<link rel="canonical">`` is the one legitimate absolute URL here: it is
        metadata for crawlers, never a fetched subresource. OG/Twitter image URLs
        live in ``content=`` on ``<meta>`` tags, which this guard does not match.
        """
        offenders = []
        for tag in _SUBRESOURCE_TAG_RE.findall(landing):
            if 'rel="canonical"' in tag:
                continue
            url = _SUBRESOURCE_URL_RE.search(tag)
            if url is not None and url.group(1).startswith(("http://", "https://")):
                offenders.append(tag)
        assert offenders == []


_CONSENT_BANNER_RE = re.compile(
    r"<aside\b[^>]*\bdata-consent-banner\b[^>]*>(.*?)</aside>", re.DOTALL
)
_CONSENT_BUTTON_RE = re.compile(
    r"<button\b[^>]*\bdata-consent-(accept|decline)\b[^>]*>"
)


class TestConsentBanner:
    """The Google Ads tag is consent-gated: the served HTML carries only a
    hidden banner, and ``site.js`` injects ``gtag.js`` after Accept. These pin
    the server-rendered half of that contract."""

    async def test_google_tag_is_never_server_rendered(self, landing) -> None:
        """The CSP admits ``googletagmanager.com`` for the *post-consent* load
        only. A server-rendered reference would run for every visitor and
        bypass the consent gate — exactly the "paste the snippet into <head>"
        edit Google's setup instructions invite."""
        assert "googletagmanager" not in landing

    async def test_banner_ships_hidden(self, landing) -> None:
        """``site.js`` owns the reveal: with no stored choice it clears
        ``hidden``, and with scripting off the tag can never load, so the
        banner must never render visible on its own."""
        match = _CONSENT_BANNER_RE.search(landing)
        assert match is not None, "landing page has no consent banner"
        opening_tag = match.group(0)[: match.group(0).index(">") + 1]
        assert " hidden" in opening_tag

    async def test_banner_carries_both_hooks_site_js_binds(
        self, landing
    ) -> None:
        """``site.js`` refuses to reveal a banner missing either button, so a
        renamed ``data-`` hook would fail silently as a banner that never
        appears — and a consent flow nobody can complete."""
        buttons = _CONSENT_BUTTON_RE.findall(landing)
        assert sorted(buttons) == ["accept", "decline"]
        assert all(
            'type="button"' in tag
            for tag in (m.group(0) for m in _CONSENT_BUTTON_RE.finditer(landing))
        )

    async def test_footer_carries_the_withdrawal_control(self, landing) -> None:
        """GDPR Art. 7(3): withdrawing must be as easy as the one-click
        Accept, so the footer ships the "Cookie settings" reopener the policy's
        Section 3.5 points visitors at. ``site.js`` reveals it only after
        wiring it, so the markup's job is to exist with the hook."""
        buttons = re.findall(r"<button\b[^>]*\bdata-consent-settings\b[^>]*>", landing)
        assert len(buttons) == 1
        assert 'type="button"' in buttons[0]


class TestLandingSocialMetadata:

    @pytest.mark.parametrize("pattern", ABSOLUTE_URL_PATTERNS)
    async def test_scraped_urls_are_absolute_on_the_site_origin(
        self, landing, config, pattern
    ) -> None:
        """Scrapers reject relative OG images, and ``public_base_url`` (the relay
        origin, ``api.mobaide.com`` in production) must never leak in here."""
        url = _capture(landing, pattern)
        assert url.startswith(f"{config.site_base_url}/"), url


class TestCrawlerFiles:
    async def test_robots_txt_points_at_the_sitemap(self, client, config) -> None:
        response = await client.get("/robots.txt")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/plain")
        assert f"Sitemap: {config.site_base_url}/sitemap.xml" in response.text

    @pytest.mark.parametrize("path", UNINDEXABLE_PATHS)
    async def test_robots_txt_disallows_non_public_surfaces(
        self, client, path
    ) -> None:
        response = await client.get("/robots.txt")
        assert f"Disallow: {path}" in response.text

    @pytest.mark.parametrize("path", PATHS_ROBOTS_MUST_NOT_NAME)
    async def test_robots_txt_does_not_disclose_gated_surfaces(
        self, client, path
    ) -> None:
        """robots.txt is public, so listing an auth-gated path only discloses it."""
        response = await client.get("/robots.txt")
        assert path not in response.text

    async def test_robots_txt_keeps_the_deletion_page_crawlable(
        self, client
    ) -> None:
        """``/portal/delete-account-info`` is anonymous, is the URL submitted to
        Play Console's Data Safety form, and is linked from this site's own
        footer — the blanket ``Disallow: /portal/`` must not swallow it. The
        ``Allow`` has to precede the disallows for longest-match to apply."""
        body = (await client.get("/robots.txt")).text
        assert "Allow: /portal/delete-account-info" in body
        assert body.index("Allow: /portal/delete-account-info") < body.index(
            "Disallow: /portal/"
        )

    async def test_sitemap_is_valid_xml_listing_the_apex(
        self, client, config
    ) -> None:
        response = await client.get("/sitemap.xml")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("application/xml")
        locs = [
            element.text
            for element in ET.fromstring(response.text).findall(".//{*}loc")
        ]
        assert f"{config.site_base_url}/" in locs
        assert f"{config.site_base_url}/voice-input" in locs
        assert f"{config.site_base_url}/auto-scan" in locs
        assert f"{config.site_base_url}/localhost-preview" in locs
        assert f"{config.site_base_url}/rich-answers" in locs
        for page in AGENT_PAGES:
            assert f"{config.site_base_url}{page.path}" in locs


class TestSitemapLastmod:
    """Google trusts ``lastmod`` only while it stays accurate: it must move when
    a deploy changes a page's text, and never on a plain restart."""

    def test_lastmod_moves_only_when_the_page_text_changes(
        self, tmp_path
    ) -> None:
        state = tmp_path / "site_lastmod.json"
        day1 = datetime(2026, 11, 19, 10, 0, tzinfo=UTC)
        day2 = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
        day3 = datetime(2026, 11, 21, 10, 0, tzinfo=UTC)
        pages = {"/": "<a href=/s.css?v=aaa>one</a>", "/p": "policy"}

        assert stamp_lastmod(state, pages, day1) == {
            "/": "2026-11-19T10:00:00+00:00",
            "/p": "2026-11-19T10:00:00+00:00",
        }
        # A restart, and a CSS-only change that moves the ``?v=`` hash.
        restarted = {**pages, "/": "<a href=/s.css?v=bbb>one</a>"}
        assert stamp_lastmod(state, restarted, day2) == {
            "/": "2026-11-19T10:00:00+00:00",
            "/p": "2026-11-19T10:00:00+00:00",
        }
        changed = {**restarted, "/": "<a href=/s.css?v=bbb>two</a>"}
        assert stamp_lastmod(state, changed, day3) == {
            "/": "2026-11-21T10:00:00+00:00",
            "/p": "2026-11-19T10:00:00+00:00",
        }

        state.write_text("{not json")
        assert set(stamp_lastmod(state, changed, day3).values()) == {
            "2026-11-21T10:00:00+00:00"
        }

    async def test_every_sitemap_url_carries_a_lastmod(
        self, client, config
    ) -> None:
        root = ET.fromstring((await client.get("/sitemap.xml")).text)
        for url in root.findall("{*}url"):
            assert url.findtext("{*}lastmod"), url.findtext("{*}loc")
        assert (Path(config.db_path).parent / LASTMOD_STATE_FILENAME).is_file()


class TestAssetVersion:
    """The ``?v=`` query is what makes the 7-day site-asset TTL safe."""

    @staticmethod
    def _tree(root: Path) -> Path:
        site = root / "site"
        (site / "img").mkdir(parents=True)
        (site / "site.css").write_text("a{}")
        (site / "site.js").write_text("//")
        (site / "img" / "wordmark.png").write_bytes(b"\x89PNG-one")
        return site

    def test_version_tracks_asset_bytes_not_the_package_version(
        self, tmp_path
    ) -> None:
        """`deploy_central.py` ships the working tree while ``__version__`` only
        moves on a release, so two deploys can carry different assets under one
        version — and a repeat visitor would then pair fresh HTML with week-stale
        CSS. The query has to change when the bytes do."""
        site = self._tree(tmp_path)
        before = asset_version(tmp_path, "fallback")

        (site / "site.css").write_text("b{}")
        after = asset_version(tmp_path, "fallback")

        assert before != after
        assert "fallback" not in (before, after)

    def test_version_covers_images_not_just_css_and_js(self, tmp_path) -> None:
        """The template stamps ``?v=`` on the images too, so an image-only deploy
        must bust them — hashing an enumerated list of files would silently miss
        whatever the list drifted away from."""
        site = self._tree(tmp_path)
        before = asset_version(tmp_path, "fallback")

        (site / "img" / "wordmark.png").write_bytes(b"\x89PNG-two")

        assert asset_version(tmp_path, "fallback") != before

    def test_missing_tree_degrades_to_the_fallback(self, tmp_path) -> None:
        """A partial checkout must not fail startup."""
        assert asset_version(tmp_path, "fallback") == "fallback"


class TestPublicRouteMethods:
    @pytest.mark.parametrize("path", MARKETING_PATHS)
    async def test_public_routes_answer_head(self, client, path) -> None:
        """Directory validators, link checkers and uptime monitors lead with
        HEAD, and FastAPI's ``APIRoute`` does not imply it — a bare
        ``@router.get`` answers 405 to every one of them."""
        response = await client.request("HEAD", path)
        assert response.status_code == 200


class TestStaticAssetCaching:
    async def test_site_assets_get_the_long_tier(self, client) -> None:
        response = await client.get("/static/site/site.css")
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "public, max-age=604800"

    async def test_other_static_assets_get_the_short_tier(self, client) -> None:
        """The ADMIN DASHBOARD sheet carries no ``?v=`` query, so its TTL has to
        be short enough for a deploy to propagate on its own. The end-user portal
        is deliberately not on this tier — it loads the two versioned sheets
        under ``static/site/``."""
        response = await client.get("/static/style.css")
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "public, max-age=3600"

    async def test_the_sri_pinned_bundle_gets_the_revalidate_tier(self, client) -> None:
        """``portal_base.html`` pins an SRI ``integrity`` hash on this bundle and
        the filename carries no version. If a client could reuse a cached copy
        without revalidating, the next htmx upgrade would pair new HTML (new
        hash) with stale JS, the browser would block htmx, and every portal form
        would silently stop working until the entry expired.

        ``dashboard.js`` shares this ``_MUST_REVALIDATE_ASSETS`` tier for an
        unrelated reason — a ``data-`` attribute contract with per-request
        markup, not SRI — covered instead by
        ``test_security_headers.TestExternalisedBundlesAreServed``."""
        response = await client.get("/static/htmx.min.js")
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-cache"

    async def test_revalidation_keeps_the_cache_header(self, client) -> None:
        """Wrapping ``get_response`` rather than ``file_response`` is what makes
        the 304 path carry ``Cache-Control`` too — without it a revalidating
        client would forget the TTL and re-ask on every view."""
        first = await client.get("/static/site/site.css")
        second = await client.get(
            "/static/site/site.css",
            headers={"If-None-Match": first.headers["etag"]},
        )
        assert second.status_code == 304
        assert second.headers["Cache-Control"] == "public, max-age=604800"

    async def test_missing_asset_is_not_cached(self, client) -> None:
        """A negative-cache window would make a newly deployed asset
        unreachable for an hour."""
        response = await client.get("/static/site/not-a-real-asset.css")
        assert response.status_code == 404
        assert "Cache-Control" not in response.headers


class TestMarketingLoader:
    def test_render_landing_raises_when_the_template_is_missing(
        self, tmp_path: Path
    ) -> None:
        """Fail loud during ``create_app`` rather than boot and serve an empty
        home page — same contract as ``render_privacy``."""
        with pytest.raises(FileNotFoundError):
            render_landing(
                "https://example.test",
                "https://app.example.test",
                "0.0.0",
                templates_dir=tmp_path,
            )


class TestSiteOriginNormalisation:
    def test_trailing_slash_in_site_base_url_is_stripped(self, config) -> None:
        """``SITE_BASE_URL=https://mobaide.com/`` is an easy operator mistake and
        would otherwise publish ``https://mobaide.com//`` canonical and OG URLs.

        ``object.__setattr__`` is how this frozen dataclass is poked in tests
        (see ``test_api_docs_exposure.py``).
        """
        object.__setattr__(config, "site_base_url", "https://example.test/")
        app = create_app(config=config)
        assert "<loc>https://example.test/</loc>" in app.state.marketing_sitemap
        assert "https://example.test//" not in app.state.marketing_html
        assert "https://example.test//" not in app.state.marketing_robots


class TestLandingInstallCommands:
    """The two install one-liners and the copy button beside each.

    Ported from the clients' install sheets — Android's ``InstallCommandCard``
    is the closest mirror, an icon-only button whose ``contentDescription``
    names the OS.
    """

    @pytest.mark.parametrize("command", INSTALL_COMMANDS)
    async def test_each_command_appears_exactly_once(self, landing, command) -> None:
        """``site.js`` reads the text out of the ``<code>`` element, so the
        button carries a bare ``data-copy`` hook and no copy of the string.

        A second occurrence means someone reintroduced ``data-copy="..."`` (or
        an equivalent duplicate), and the copied text can then silently drift
        from the text on screen — the failure mode a visitor cannot see.
        """
        assert landing.count(command) == 1

    async def test_every_command_has_its_own_copy_button(self, landing) -> None:
        buttons = _COPY_BUTTON_RE.findall(landing)
        assert len(buttons) == len(INSTALL_COMMANDS)
        assert all('type="button"' in button for button in buttons)

    async def test_no_inline_event_handler_attributes(self, landing) -> None:
        """``onclick=`` is blocked by ``default-src 'self'`` just as an inline
        ``<script>`` is, and it fails silently in the browser — the behaviour
        belongs in ``static/site/site.js``."""
        assert _INLINE_HANDLER_RE.search(landing) is None



def _function_body(source: str, name: str) -> str:
    """The text of one top-level ``site.js`` function (up to the next one)."""
    start = source.index(f"function {name}(")
    end = source.find("\n  function ", start + 1)
    return source[start : end if end != -1 else len(source)]


class TestAttributionCookie:
    """Accept also records the landing click id in a first-party cookie the
    web app forwards at sign-up (privacy policy §3.5); Decline removes it."""

    def _source(self) -> str:
        return (resolve_static_dir() / "site" / "site.js").read_text()

    async def test_site_js_requests_the_attribution_cookie_inside_the_gated_flow(
        self,
    ) -> None:
        """The cookie is minted and signed by the server — script never
        writes it — so the page's job is one same-origin POST carrying the
        click id and the page-load time, and only when there is something
        new to record."""
        source = self._source()
        assert 'ADS_COOKIE_NAME = "mobaide_ads"' in source
        assert "LANDING_ARRIVED_AT = Math.floor(Date.now() / 1000)" in source
        for param in ("gclid", "wbraid", "gbraid"):
            assert f'"{param}"' in source
        requester = _function_body(source, "requestAdsCookie")
        # A return visit without a click id must not renew the lifetime.
        assert "readAdsCookie() !== null" in requester
        assert '.fetch("/api/ads/consent"' in requester
        assert "arrived_at: LANDING_ARRIVED_AT" in requester
        assert 'credentials: "same-origin"' in requester
        assert "document.cookie =" not in requester
        # A Decline that lands while the request is in flight must win over
        # the response's Set-Cookie.
        assert 'readAdsConsent() !== "granted"' in requester
        assert requester.index(".then(") < requester.index("clearAdsCookie()")
        # Both call sites live inside the hostname-gated function, after
        # the gate: Accept and the stored-"granted" page load.
        banner = _function_body(source, "setUpConsentBanner")
        assert banner.index('hostname !== "mobaide.com"') < banner.index("requestAdsCookie()")
        assert banner.count("requestAdsCookie()") == 2

    async def test_site_js_clears_the_attribution_cookie_on_withdrawal(self) -> None:
        """Decline reports the withdrawal to the server (so an account created
        with the cookie loses its stored attribution too) *before* deleting
        the cookie it needs for that, then deletes it."""
        source = self._source()
        withdrawal = _function_body(source, "withdrawGoogleTag")
        assert "clearAdsCookie()" in withdrawal
        assert '.fetch("/api/ads/consent/withdraw"' in withdrawal
        assert withdrawal.index("readAdsCookie()") < withdrawal.index("/api/ads/consent/withdraw")
        assert withdrawal.index("/api/ads/consent/withdraw") < withdrawal.index("clearAdsCookie()")


class TestVoiceInputPage:
    """``/voice-input``: the feature page the landing page links to."""

    async def test_takes_the_strict_site_policy(self, client) -> None:
        """No banner here means no consent, so none of the landing page's
        Google origins may be admitted."""
        response = await client.get("/voice-input")
        assert response.headers["Content-Security-Policy"] == SITE_CSP

    async def test_microphone_stays_denied(self, client) -> None:
        """The page describes dictation; it never records. Only the browser
        client's origin may ask for the microphone."""
        response = await client.get("/voice-input")
        assert "microphone=()" in response.headers["Permissions-Policy"]

    async def test_carries_no_consent_banner_or_google_tag(self, voice_page) -> None:
        assert "data-consent-banner" not in voice_page
        assert "data-consent-settings" not in voice_page
        assert "googletagmanager" not in voice_page

    async def test_no_inline_style_or_script(self, voice_page) -> None:
        assert _INLINE_STYLE_RE.search(voice_page) is None
        assert _INLINE_HANDLER_RE.search(voice_page) is None
        inline = [
            tag
            for tag in _SCRIPT_OPEN_TAG_RE.findall(voice_page)
            if "src=" not in tag and 'type="application/ld+json"' not in tag
        ]
        assert inline == []

    async def test_no_subresource_is_loaded_cross_origin(self, voice_page) -> None:
        offenders = []
        for tag in _SUBRESOURCE_TAG_RE.findall(voice_page):
            if 'rel="canonical"' in tag:
                continue
            url = _SUBRESOURCE_URL_RE.search(tag)
            if url is not None and url.group(1).startswith(("http://", "https://")):
                offenders.append(tag)
        assert offenders == []

    async def test_every_image_resolves_to_a_shipped_asset(
        self, voice_page
    ) -> None:
        """A renamed or missing screenshot would 404 silently behind a 7-day
        cached page; the files must ship in ``static/site/img``."""
        static_dir = resolve_static_dir()
        sources = re.findall(r'<img\b[^>]*\ssrc="/static/([^"?]+)', voice_page)
        assert sources
        missing = [src for src in sources if not (static_dir / src).is_file()]
        assert missing == []


_JSON_LD_RE = re.compile(
    r'<script type="application/ld\+json">(.*?)</script>', re.DOTALL
)
# Everything the page makes the browser or a scraper fetch from this host:
# images, the demo clips and their posters, and the social card.
_SAME_ORIGIN_ASSET_RE = re.compile(
    r'\s(?:src|poster|content)="(?:https?://[^/"]+)?/static/([^"?]+)'
)


class TestRichAnswersPage:
    """``/rich-answers``: clips and captures under the strict site policy."""

    async def test_fits_the_strict_site_policy(self, client) -> None:
        """The page has no consent banner, so it gets no Google origin: what
        the policy would block must not be in the markup at all."""
        response = await client.get("/rich-answers")
        assert response.status_code == 200
        assert response.headers["Content-Security-Policy"] == SITE_CSP
        page = response.text
        assert _INLINE_STYLE_RE.search(page) is None
        assert _INLINE_HANDLER_RE.search(page) is None
        inline = [
            tag
            for tag in _SCRIPT_OPEN_TAG_RE.findall(page)
            if "src=" not in tag and 'type="application/ld+json"' not in tag
        ]
        assert inline == []
        offenders = []
        for tag in _SUBRESOURCE_TAG_RE.findall(page):
            if 'rel="canonical"' in tag:
                continue
            url = _SUBRESOURCE_URL_RE.search(tag)
            if url is not None and url.group(1).startswith(("http://", "https://")):
                offenders.append(tag)
        assert offenders == []

    async def test_every_asset_ships_and_the_json_ld_parses(self, client) -> None:
        """A missing capture would 404 behind a 7-day cached page, and one
        double quote in the title breaks the whole data block."""
        page = (await client.get("/rich-answers")).text
        static_dir = resolve_static_dir()
        assets = _SAME_ORIGIN_ASSET_RE.findall(page)
        assert "site/img/og-rich-answers.png" in assets
        assert [src for src in assets if not (static_dir / src).is_file()] == []
        block = _JSON_LD_RE.search(page)
        assert block is not None
        json.loads(block.group(1))


@dataclass(frozen=True)
class DemoPage:
    path: str
    slug: str
    clips: tuple[DemoClip, ...]


# Every page with the demo clip switch: one per built-in agent, plus Auto Scan,
# the localhost preview and the rich answers.
DEMO_PAGES = (
    *(DemoPage(page.path, page.slug, page.clips) for page in AGENT_PAGES),
    DemoPage("/auto-scan", AUTO_SCAN_SLUG, AUTO_SCAN_CLIPS),
    DemoPage("/localhost-preview", LOCALHOST_PREVIEW_SLUG, LOCALHOST_PREVIEW_CLIPS),
    DemoPage("/rich-answers", RICH_ANSWERS_SLUG, RICH_ANSWERS_CLIPS),
)


@pytest.mark.parametrize("page", DEMO_PAGES, ids=lambda page: page.slug)
class TestDemoPages:
    """``/agents/<slug>``, ``/auto-scan``, ``/localhost-preview`` and
    ``/rich-answers``: each the target of searches for its agent or feature, so
    it must index cleanly."""

    async def test_takes_the_strict_policy_without_a_google_tag(
        self, client, page
    ) -> None:
        """No consent banner here, so none of the landing page's Google origins
        may be admitted; the clips load under ``default-src 'self'``."""
        response = await client.get(page.path)
        assert response.status_code == 200
        assert response.headers["Content-Security-Policy"] == SITE_CSP
        body = response.text
        assert "data-consent-banner" not in body
        assert "googletagmanager" not in body
        assert _INLINE_STYLE_RE.search(body) is None
        assert _INLINE_HANDLER_RE.search(body) is None
        inline = [
            tag
            for tag in _SCRIPT_OPEN_TAG_RE.findall(body)
            if "src=" not in tag and 'type="application/ld+json"' not in tag
        ]
        assert inline == []

    async def test_every_referenced_asset_ships(self, client, page) -> None:
        """A renamed clip, poster or social card would 404 silently behind a
        cached page; each must exist under ``static/``. Every client has its
        clip."""
        body = (await client.get(page.path)).text
        static_dir = resolve_static_dir()
        assets = set(_SAME_ORIGIN_ASSET_RE.findall(body))
        for clip in page.clips:
            assert f"site/video/{page.slug}-{clip.platform}.mp4" in assets
            assert f"site/video/{page.slug}-{clip.platform}.webp" in assets
        assert f"site/img/og-{page.slug}.png" in assets
        missing = [src for src in assets if not (static_dir / src).is_file()]
        assert missing == []

    async def test_structured_data_parses(self, client, page, config) -> None:
        """Copy lands inside the JSON-LD block (title, description); one stray
        double quote would void every rich result for the page."""
        body = (await client.get(page.path)).text
        graph = json.loads(_capture(body, _JSON_LD_RE))["@graph"]
        videos = [node for node in graph if node["@type"] == "VideoObject"]
        assert len(videos) == len(page.clips)
        for video in videos:
            assert video["contentUrl"].startswith(f"{config.site_base_url}/static/")


async def test_unknown_agent_page_is_not_found(client) -> None:
    response = await client.get("/agents/not-an-agent")
    assert response.status_code == 404
