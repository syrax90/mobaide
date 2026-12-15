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
    "body{font:16px/1.5 system-ui,sans-serif;margin:0;padding:48px 20px;"
    "background:#121212;color:#e9e5ef}"
    "main{max-width:32em;margin:0 auto}"
    "h1{font-size:1.25em;margin:0 0 .75em;color:#d0bcff}"
    "p{margin:0 0 1em;overflow-wrap:anywhere}"
    "button{font:inherit;padding:9px 16px;border:0;border-radius:0;"
    "background:#6008ac;color:#fff;box-shadow:4px 4px 0 0 #2b0450;cursor:pointer}"
)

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
    computer = computer_name or "your computer"
    body = (
        "<h1>Open preview</h1>"
        f"<p>Preview of port {port} on {escape(computer)}.</p>"
        "<p>Only your account can open it.</p>"
        "<p>Preview pages pass the Mobaide relay without end-to-end encryption.</p>"
        '<form method="post" action="/__mobaide/launch">'
        f'<input type="hidden" name="code" value="{escape(code, quote=True)}">'
        '<button type="submit">Continue</button>'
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
