"""The ``show_card`` tool server: MCP over stdio, one JSON message per line.

A coding agent starts it for one chat session (see :mod:`.lend`) with
``python -I -m mobaide.acp.cards.server``. It offers one tool, checks each
card and answers "accepted" or the reasons. It shows nothing itself: the
agent reports the call to Mobaide, which checks the card again and shows it.

It reads its stdin and writes its stdout, and nothing else: no network, no
files, no Mobaide state, no logs. It needs the standard library, pydantic
and this package.

The MCP versions it speaks all start with ``initialize``. A client of the
later, stateless MCP sends ``server/discover`` first and takes any error as
"an older server": it then goes on with ``initialize``. So that probe gets
the "method not found" error at once, like every method this server lacks.
"""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from typing import Any, BinaryIO

from mobaide import __version__

from . import catalog as cat
from .guide import DESCRIPTION, FORMAT_REMINDER, JUNIE_DESCRIPTION, tool_definition

# Newest first: a client that asks for a version not listed here gets the first.
PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
# Codex lists an MCP server by this text until the model looks for its tools:
# without it the model does not know of the card tool. Codex cuts the text at
# about 250 characters.
INSTRUCTIONS = (
    f"Call {cat.TOOL_NAME} without being asked when your answer has results with numbers "
    "(a test run, a build), 2-5 options to pick from (names, plans, next steps), a checklist "
    "or a short form. It shows a card in the Mobaide app. Read its description first."
)
# The MCP client name of Antigravity. It loads the tool at the start, as the
# tool asks, and puts the instructions in a file that its model then reads
# before the first card: a step in the chat that tells it nothing new. It checks
# the input itself and refuses a field that the schema does not name, like
# ``@accessibility``, unless the schema says that the object is open.
ANTIGRAVITY_CLIENT = "antigravity-client"
# The MCP client name of Junie. It gives its model no instructions of a server,
# so what it needs to know is in the description.
JUNIE_CLIENT = "junie-client"
SERVER_INFO = {
    "name": "mobaide-cards",
    "title": "Mobaide cards",
    "version": __version__,
    "description": INSTRUCTIONS,
}
# A longer line is dropped unread. Far above any card: the checker refuses a
# tool input over 32 KB with a reason the model can act on.
MAX_LINE_BYTES = 1024 * 1024

ERR_PARSE = -32700
ERR_INVALID_REQUEST = -32600
ERR_METHOD_NOT_FOUND = -32601
ERR_INVALID_PARAMS = -32602
ERR_INTERNAL = -32603

ACCEPTED_TEXT = "Card accepted. The user sees it in the app."
# Junie refuses a step without a tool call, also the last one: its model has to
# end a turn with a tool of Junie. A model that was asked to use no other tools
# then called show_card again, for as long as the turn ran.
JUNIE_ACCEPTED_TEXT = (
    f"{ACCEPTED_TEXT} Do not call {cat.TOOL_NAME} again for it. When nothing else is left to do, end "
    "your turn with your own `answer` or `submit` tool, also when the user asked you to use no other tools."
)
REJECTED_TEXT = "Card rejected. Fix these problems and call show_card again:"


@dataclass
class Client:
    """The agent on the other side, as its ``initialize`` named it."""

    name: str = ""


class _RpcError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _initialize(params: Any, client: Client) -> dict[str, Any]:
    params = params if isinstance(params, dict) else {}
    requested = params.get("protocolVersion")
    version = requested if requested in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
    result = {
        "protocolVersion": version,
        "capabilities": {"tools": {}},
        "serverInfo": SERVER_INFO,
        "instructions": INSTRUCTIONS,
    }
    info = params.get("clientInfo")
    client.name = str(info.get("name") or "") if isinstance(info, dict) else ""
    if client.name == ANTIGRAVITY_CLIENT:
        del result["instructions"]
    return result


def _call_tool(params: Any, client: Client) -> dict[str, Any]:
    name = params.get("name") if isinstance(params, dict) else None
    if name != cat.TOOL_NAME:
        raise _RpcError(ERR_INVALID_PARAMS, f"Unknown tool: {str(name)[:80]}")
    # Here, not at the top: the checker loads pydantic, and the agent waits
    # for ``initialize`` and ``tools/list`` before it starts the session.
    from .checker import check_show_card

    arguments = params.get("arguments")
    check = check_show_card(arguments)
    if check.ok:
        text = JUNIE_ACCEPTED_TEXT if client.name == JUNIE_CLIENT else ACCEPTED_TEXT
    else:
        reasons = [f"- {reason}" for reason in check.errors]
        text = "\n".join([REJECTED_TEXT, *reasons, _format_help(arguments)])
    return {"content": [{"type": "text", "text": text}], "isError": not check.ok}


def _format_help(arguments: Any) -> str:
    """What a rejection adds to its reasons. An agent can call the tool before
    it has read the description (Codex loads a description only when the
    model asks for it), and then it guesses the format: such a call gets the
    whole guide back, any other call the short example."""
    card = arguments.get("card") if isinstance(arguments, dict) else None
    if isinstance(card, dict) and isinstance(card.get("components"), list):
        return FORMAT_REMINDER
    return f"How to use the tool:\n{DESCRIPTION}"


def handle(message: Any, client: Client | None = None) -> dict[str, Any] | None:
    """The reply to one JSON-RPC message, or None when it needs none.
    ``client`` carries what ``initialize`` said to the later messages."""
    client = client if client is not None else Client()
    if not isinstance(message, dict):
        return _error(None, ERR_INVALID_REQUEST, "Invalid request")
    if "id" not in message or "method" not in message:
        # A notification, or a reply to a request this server never sends.
        return None
    msg_id = message["id"]
    method = message["method"]
    if not isinstance(method, str):
        return _error(msg_id, ERR_INVALID_REQUEST, "Invalid request")
    params = message.get("params")
    try:
        if method == "initialize":
            result = _initialize(params, client)
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            tool = tool_definition(
                JUNIE_DESCRIPTION if client.name == JUNIE_CLIENT else DESCRIPTION,
                open_components=client.name == ANTIGRAVITY_CLIENT,
            )
            result = {"tools": [tool]}
        elif method == "tools/call":
            result = _call_tool(params, client)
        else:
            raise _RpcError(ERR_METHOD_NOT_FOUND, f"Method not found: {method[:80]}")
    except _RpcError as exc:
        return _error(msg_id, exc.code, exc.message)
    except Exception:
        # No detail: it could repeat a part of the tool input.
        return _error(msg_id, ERR_INTERNAL, "Internal error")
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _answer_next(stdin: BinaryIO, client: Client) -> tuple[bool, dict[str, Any] | None]:
    """``(more, reply)``: read one line and make its reply, None when it
    needs none. ``more`` is False at the end of the input."""
    line = stdin.readline(MAX_LINE_BYTES + 1)
    if not line:
        return False, None
    if len(line) > MAX_LINE_BYTES and not line.endswith(b"\n"):
        while True:
            rest = stdin.readline(MAX_LINE_BYTES)
            if not rest or rest.endswith(b"\n"):
                break
        return True, _error(None, ERR_INVALID_REQUEST, "Message too large")
    if not line.strip():
        return True, None
    try:
        message = json.loads(line)
    except (ValueError, RecursionError):
        return True, _error(None, ERR_PARSE, "Parse error")
    return True, handle(message, client)


def serve(stdin: BinaryIO, stdout: BinaryIO) -> None:
    """Answer messages until the client closes the input."""
    client = Client()
    while True:
        more, reply = _answer_next(stdin, client)
        if not more:
            return
        if reply is None:
            continue
        try:
            stdout.write(json.dumps(reply, separators=(",", ":")).encode("ascii") + b"\n")
            stdout.flush()
        except OSError:
            return


def main() -> int:
    try:
        serve(sys.stdin.buffer, sys.stdout.buffer)
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
