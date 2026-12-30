"""Entry point: python -m central_server"""
from __future__ import annotations

import uvicorn

from central_server.app import create_app
from central_server.ws_protocol import RelayWebSocketProtocol


def main() -> None:
    app = create_app()
    # access_log=False suppresses uvicorn's default access-log line, which
    # would otherwise write the full request line (including any query
    # string) for every HTTP call. The in-app structured middleware in
    # ``app.py`` already logs every request at INFO with method/path/status
    # while deliberately omitting query strings — important because the
    # public ``/portal/cancel-deletion?token=…`` URL carries a single-use
    # cancellation token that must not be persisted to operational logs.
    uvicorn.run(
        app,
        host=app.state.config.host,
        port=app.state.config.port,
        access_log=False,
        # Without this, uvicorn's default dictConfig gives the "uvicorn"
        # loggers their own plain-text handler with propagate=False, so their
        # records skip configure_logging's redaction. The WebSocket handshake
        # line ("WebSocket /path?token=…" [accepted]) is one of them.
        log_config=None,
        # Pinned rather than "auto", so ws_per_message_deflate below always
        # reaches an implementation that honours it. The class extends uvicorn's
        # "websockets-sansio" one with limits of its own and with what the
        # preview hosts need to know about a connection.
        ws=RelayWebSocketProtocol,
        # permessage-deflate keeps a zlib context per connection (~64 KiB at
        # default window bits vs ~14 KiB without). Relay payloads are small
        # PTY chunks and JSON envelopes, so compression buys little; the
        # memory goes to connection headroom instead (load model:
        # ~10k sockets at Tier B).
        ws_per_message_deflate=False,
        # A task that never ends (a socket that writes but never reads) would
        # hold shutdown until Docker's SIGKILL, skipping the lifespan shutdown
        # (heartbeat flush, db.close()). After this limit uvicorn cancels it.
        timeout_graceful_shutdown=5,
    )


if __name__ == "__main__":
    main()
