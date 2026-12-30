"""The relay's own pages on a preview host.

Small, fixed HTML with no script. Each answer that the relay makes there
carries the preview response headers plus a strict policy of its own, so a
page of the relay can neither be framed nor cached.
"""
from __future__ import annotations

from html import escape

# The colours of the product site (static/site/site.css); the CSP allows no
# web font, so the system font stays.
_STYLE = (
    "*{box-sizing:border-box}"
    "body{font:16px/1.5 system-ui,sans-serif;margin:0;padding:24px 16px;"
    # svh: Safari counts the area behind its toolbar into 100vh.
    "min-height:100vh;min-height:100svh;"
    "display:grid;align-items:center;background:#121212;color:#e9e5ef}"
    "main{width:100%;max-width:26em;margin:0 auto;padding:24px;background:#1c1b20;"
    "box-shadow:inset 0 0 0 2px #36323f,4px 4px 0 0 #000}"
    "h1{font-size:1.375em;line-height:1.3;margin:0 0 .5em;color:#d0bcff}"
    "p{margin:0 0 1em;overflow-wrap:anywhere}"
    "main>:last-child{margin-bottom:0}"
    ".mark{display:block;width:40px;height:40px;margin:0 0 16px;color:#d0bcff}"
    "dl{margin:0 0 20px;padding:4px 14px;background:#121212}"
    "dl div{display:flex;gap:16px;justify-content:space-between;padding:10px 0}"
    "dl div+div{border-top:1px solid #36323f}"
    "dt{color:#aaa4b5}"
    "dd{margin:0;min-width:0;text-align:right;font-weight:600;overflow-wrap:anywhere}"
    "ul{margin:0 0 24px;padding:0;list-style:none}"
    "li{display:flex;gap:12px;margin:0 0 14px}"
    "li svg{flex:none;width:20px;height:20px;margin-top:2px;color:#aaa4b5}"
    "li b{display:block}"
    "li span{color:#aaa4b5;font-size:.9375em}"
    "form{margin:0}"
    "button{font:inherit;font-weight:600;width:100%;min-height:48px;padding:10px 16px;border:0;"
    "border-radius:0;background:#6008ac;color:#fff;box-shadow:4px 4px 0 0 #2b0450;cursor:pointer}"
    "button:focus-visible{outline:2px solid #d0bcff;outline-offset:3px}"
)


def _icon(shapes: str, attributes: str = "") -> str:
    return (
        f'<svg{attributes} viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        f'stroke-width="2" aria-hidden="true">{shapes}</svg>'
    )


# The compass of "Preview…" in the apps.
_COMPASS = _icon(
    '<circle cx="12" cy="12" r="10"/>'
    '<path d="M17 7l-3.2 6.8L7 17l3.2-6.8z"/><path d="M17 7l-3.2 6.8-3.6-3.6z" fill="currentColor"/>',
    ' class="mark"',
)
_PERSON = _icon('<circle cx="12" cy="8" r="4"/><path d="M4 21c0-4.4 3.6-7 8-7s8 2.6 8 7"/>')
_OPEN_LOCK = _icon('<path d="M5 11h14v10H5z"/><path d="M8 11V7a4 4 0 0 1 7.7-1.5"/>')

# ``style-src 'unsafe-inline'`` is for the one inline ``<style>`` above; the
# pages load nothing else and run no script.
PAGE_CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
    "base-uri 'none'; frame-ancestors 'none'"
)

REOPEN = (
    "Open the preview again",
    (
        "This link expired, or this browser has not opened this preview.",
        "Open it again from Mobaide.",
    ),
)
OFFLINE = (
    "Computer not reachable",
    (
        "The computer is offline, or its preview connection is not up yet.",
        "Try again in a moment.",
    ),
)
UPSTREAM_ERROR = ("Dev server error", ("The dev server did not answer this request.",))
BUDGET = (
    "Preview limit reached",
    ("Today's preview limit is used up. It resets at 00:00 UTC.",),
)
BUSY = (
    "Preview busy",
    ("Too many requests to this preview at once. Try again in a moment.",),
)
HEADERS_TOO_LARGE = (
    "Request headers too large",
    (
        "The browser sent more request headers than a preview can pass on.",
        "If this page stores many cookies, clear them for this address. "
        "Then open the preview again from Mobaide.",
    ),
)
TOO_LARGE = ("Request too large", ("A preview request can carry at most 10 MiB.",))
CROSS_SITE = (
    "Request refused",
    ("This request came from another page, so the preview refused it.",),
)
BAD_TARGET = ("Address not valid", ("This address cannot be passed to the dev server.",))
NOT_FOUND = ("Not found", ("There is nothing at this address.",))


def not_answering(port: int) -> tuple[str, tuple[str, ...]]:
    return (
        "Dev server not running",
        (
            f"Nothing answers on port {port} on the computer.",
            "Start the dev server, then reload this page.",
        ),
    )


def render(page: tuple[str, tuple[str, ...]]) -> bytes:
    title, lines = page
    body = "".join(f"<p>{escape(line)}</p>" for line in lines)
    return _document(title, f"<h1>{escape(title)}</h1>{body}")


def render_launch(*, port: int, computer_name: str, code: str) -> bytes:
    computer = computer_name or "Your computer"
    body = (
        f"{_COMPASS}<h1>Open this preview?</h1>"
        "<p>You are about to see a page from a dev server on your computer.</p>"
        f"<dl><div><dt>Computer</dt><dd>{escape(computer)}</dd></div>"
        f"<div><dt>Port</dt><dd>{port}</dd></div></dl>"
        f"<ul><li>{_PERSON}<div><b>Only you can open it</b>"
        "<span>The preview works only for your Mobaide account.</span></div></li>"
        f"<li>{_OPEN_LOCK}<div><b>Not end-to-end encrypted</b>"
        "<span>The page passes through the Mobaide server on its way to you, "
        "so avoid pages that show passwords or keys.</span></div></li></ul>"
        '<form method="post" action="/__mobaide/launch">'
        f'<input type="hidden" name="code" value="{escape(code, quote=True)}">'
        '<button type="submit">Open preview</button>'
        "</form>"
    )
    return _document("Open preview", body)


def _document(title: str, body: str) -> bytes:
    return (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta name="robots" content="noindex">'
        f"<title>{escape(title)}</title><style>{_STYLE}</style></head>"
        f"<body><main>{body}</main></body></html>"
    ).encode("utf-8")
