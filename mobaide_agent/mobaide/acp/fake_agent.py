"""A scripted ACP agent for tests and for UI checks on a local stack.

Run with ``python -m mobaide.acp.fake_agent [--flavor codex|antigravity|opencode|copilot|cursor|junie|pi]``.
``MOBAIDE_ENV=test`` makes the chat sessions use it instead of a real agent,
so every chat UI state can be reached without an account or network. The
flavor picks the config options and names of the agent it stands in for. The
prompt text picks the scenario:

* ``tools`` — read, edit (with a diff) and execute tool calls (the Codex
  flavor streams the command output as terminal ``_meta``; the Antigravity
  flavor reports it as one "Command exited with code N" text; the Copilot
  flavor sends the output so far, then a last ``<shellId: …>`` line; the
  Cursor flavor sends it as ``rawOutput`` when the command ends, and also
  creates a file; the Junie flavor sends a shortened copy as ``content`` and
  the whole output as ``rawOutput``; the Pi
  flavor sends the output so far as terminal ``_meta``);
* ``permission`` — a command that waits for approval;
* ``readonly`` — the Copilot flavor runs ``git status``. As Copilot 1.0.127+,
  it asks first unless the client sent ``approveReadOnlyShellCommands`` or the
  session's allow-all is on (the other flavors: a short echo);
* ``question`` — a form with single choice, multiple choice and text (the
  Cursor flavor asks with ``cursor/ask_question``);
* ``async question`` — the Codex flavor asks the way codex-acp relays
  ``request_user_input_async``: the question as an agent message, then a
  form (``_meta.codex.delivery: "async"``) that does not hold the turn. The
  turn works on, uses an accepted answer, and when it ends unanswered
  withdraws the form with ``$/cancel_request``;
* ``plan`` — a plan that progresses step by step (the Cursor flavor asks to
  accept it with ``cursor/create_plan``, then reports its tasks with
  ``cursor/update_todos``; in Plan mode it stops after the accept, and the
  prompt ``Implement the plan.`` does the work; the Junie flavor asks
  "Implement this plan?" and then does the work in the same turn);
* ``nomodel`` — the Junie flavor refuses the prompt: no model can take it;
* ``markdown`` — a long Markdown answer (headings, lists, code, table);
* ``slow`` — a slow stream, to try Stop, the message queue and Send now
  (``_session/steering``; the Antigravity flavor takes a second
  ``session/prompt`` instead, as agy does: the running prompt answers
  ``end_turn`` at once and the reply goes on under the new one, and while
  a permission or question waits the new prompt is refused);
* ``external`` — after the answer, a turn that another app on the PC
  started (thread status ``_meta`` as Codex sends it);
* ``background`` — work that outlives the answer: the OpenCode flavor starts
  a subagent (``opencode/session/child_update``, when the client opts in)
  that ends a moment after the answer and wakes the parent; the Copilot
  flavor keeps the prompt open on an async shell after ``assistant.idle``;
  the other flavors leave a command running that ends after the answer and
  wakes the agent, with no prompt pending;
* ``detached`` — the Copilot flavor's detached shell: it ends after the
  answer and wakes the agent (the other flavors: as ``background``);
* ``subagent`` — subagent sessions, when the client declares
  ``clientCapabilities.subagents``. The Claude and Codex flavors use the
  stable form (``subagent_update``, ``session_message``): a foreground
  subagent with a tool call and a checklist answers, then a background one
  runs a command for ``MOBAIDE_FAKE_ACP_SUBAGENT_DELAY`` seconds after the
  prompt's answer (default 3); ``session/cancel`` with its id stops it. The
  Claude flavor sends the foreground answer as a ``session_message``. The
  Codex flavor does too, as codex-acp ≥ 2.13: it also links the two views of
  the task with a message that has no ``content``, sends a follow-up to the
  running subagent and a progress message before the answer. With
  ``MOBAIDE_FAKE_ACP_CODEX_LAST_MESSAGE=1`` it answers only with the
  subagent's own last message, as earlier codex-acp. It grants ``cancel``
  only while a subagent runs. With ``permission`` in the prompt the
  foreground subagent asks to run a command first. The Cursor flavor uses the
  draft form (``subagent_spawned``, ``subagent_state_update``) and its
  prompt waits for the background subagent. Without the capability the
  subagent's tool calls come flat in the parent stream;
* ``retry`` — the OpenCode flavor waits on two model retries after a rate
  limit (``session_info_update._meta["opencode/retry"]``, attempts 1 and 2,
  ``MOBAIDE_FAKE_ACP_RETRY_DELAY`` seconds apart, default 3), clears it with
  ``null``, then answers;
* ``fail`` — the turn fails with an error;
* ``usagelimit [N]`` — the Claude, Codex and OpenCode flavors refuse this
  prompt and the next N-1 ones (default 1) for a usage limit that resets in
  ``MOBAIDE_FAKE_ACP_LIMIT_RESET`` seconds (default 5), each with the error
  of its adapter: the ``-32003`` error of claude-agent-acp ≥ 0.117 (which
  keeps the older ``rateLimit`` data) or of codex-acp ≥ 2.14, or the
  ``provider.quota`` data of OpenCode ≥ 2.5.1; ``weeklylimit`` does the same
  for a limit that resets in 7 days;
* ``quota 92 [70]`` — the Claude and Codex flavors set the used percent of the
  5-hour limit (and the weekly one) and push it with
  ``quota/status_update``; ``quota none`` reports no limits, as for an API
  key. Both advertise ``agentCapabilities.quota`` and answer
  ``quota/status`` in the shape of their adapter (claude-agent-acp ≥ 0.118,
  codex-acp ≥ 2.15), first with 42 and 64. The 5-hour limit resets
  ``MOBAIDE_FAKE_ACP_QUOTA_RESET`` seconds after the process starts
  (default 7200). ``MOBAIDE_FAKE_ACP_NO_QUOTA=1`` stands in for an older
  adapter;
* ``suggest`` — the Claude flavor, when the client declares
  ``clientCapabilities.session.promptSuggestions``, sends a predicted next
  prompt (``prompt_suggestions_update``) a moment after the reply. The next
  prompt withdraws it (an empty list) before its turn starts;
* ``card`` — every flavor calls ``show_card`` of the card server
  lent in ``mcpServers`` (the OpenCode flavor: in its inline config), in the
  form of its agent (see :mod:`.cards.forms`), with the tool server's own
  answer: two valid cards that use all 19 blocks, a card the tool refuses (an
  unknown block), and a form, whose input the Claude and Codex flavors send
  partial first, then whole. With ``permission`` in the prompt, those two,
  Copilot and OpenCode ask to run the form's call first, as a rule of the user
  would make them. Cursor, Antigravity and Junie ask for every call, and so
  does Copilot when it was not started with ``--allow-tool`` for the tool. With
  ``deferred`` in the prompt the Antigravity flavor reads the tool's
  description from a file and uses ``call_mcp_tool``, as for a tool it did not
  load at the start. With ``subagent`` in the prompt a child session of the
  OpenCode flavor or a subagent of the Junie flavor shows the first card.
  Without a lent card server the agent says so;
* ``fail`` — the turn fails (the Codex flavor first streams the provider's
  reason as text, then fails the prompt, as codex-acp ≥ 2.16);
* ``crash`` — the process exits;
* anything else — a short echo with a thought.

``session/delete`` (the Claude, Codex, OpenCode and Junie flavors) hides
a stored session from later ``session/list`` answers of the same process;
an unknown id gets ``-32002``.

``session/fork`` (all flavors but Copilot and Cursor) copies the
messages of a session this process holds into a new one, saved under
``MOBAIDE_FAKE_ACP_STORE`` (default: a folder in the temp dir) so that
``session/load`` in another process replays it. With
``_meta.jetbrains.air.fork`` the Claude flavor keeps the messages up to that
one and the Codex flavor the turns up to the one that holds it (by message id,
else by text fingerprint and occurrence; neither matches: ``-32602``); the
OpenCode, Antigravity and Pi flavors ignore the point and copy all, as those
agents do.

The Codex flavor, like Codex, saves each thread after every turn (so another
process can fork it) and stays the only writer of every thread it opens until
it exits: ``session/load`` of such a thread in another process fails with
"thread … already has an active writer", even after ``session/close``.

While the file named by ``MOBAIDE_FAKE_ACP_SIGNED_OUT`` exists the agent is
signed out: the Claude flavor pushes ``_auth/status_update`` and fails each
prompt, the others fail ``session/new``. ``fake_agent.py login [--flavor F]
[--device]`` is its login command: it prints a sign-in page and reads a code
(any code but ``bad``), or with ``--device`` shows a one-time code (the Cursor
flavor: only the page) and finishes alone; on success it removes that file.
The Antigravity flavor also lists agy's ``gemini-api-key`` sign-in method and
takes ``authenticate`` with ``_meta.apiKey`` (or ``GEMINI_API_KEY``), which
signs that process in.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
import tempfile
import threading
import time
import uuid
from datetime import UTC, datetime
from typing import Any

# How long the ``background`` scenario's work runs on after the answer.
WAKE_DELAY = float(os.environ.get("MOBAIDE_FAKE_ACP_WAKE_DELAY") or 1.0)
# How long the ``async question`` scenario works before it gives up on an answer.
ASYNC_QUESTION_WORK = float(os.environ.get("MOBAIDE_FAKE_ACP_ASYNC_WORK") or 3.0)
# How long the ``subagent`` scenario's background subagent runs.
SUBAGENT_DELAY = float(os.environ.get("MOBAIDE_FAKE_ACP_SUBAGENT_DELAY") or 3.0)
# Seconds between two model retries of the OpenCode flavor's ``retry`` prompt.
RETRY_DELAY = float(os.environ.get("MOBAIDE_FAKE_ACP_RETRY_DELAY") or 3.0)
# The Codex flavor's subagents answer as codex-acp before 2.13.0 did: only
# with the child's own last message.
CODEX_LAST_MESSAGE_ANSWER = os.environ.get("MOBAIDE_FAKE_ACP_CODEX_LAST_MESSAGE") == "1"

MODES = [
    {"value": "default", "name": "Ask first", "description": "Ask before edits and commands"},
    {"value": "acceptEdits", "name": "Accept edits", "description": "Edit files without asking"},
    {"value": "plan", "name": "Plan", "description": "Plan before changing anything"},
    {"value": "bypassPermissions", "name": "Bypass permissions", "description": "Never ask"},
]
MODELS = [
    {"value": "fast", "name": "Fast model", "description": "Quick answers"},
    {"value": "smart", "name": "Smart model", "description": "Best quality"},
]
EFFORTS = [{"value": v, "name": v.capitalize()} for v in ("low", "medium", "high", "max")]
# The prompt the ``suggest`` scenario predicts.
SUGGESTED_PROMPT = "Run the tests and fix what breaks"

CODEX_MODES = [
    {"value": "read-only", "name": "Read-only", "description": "Requires approval to edit files and access the internet."},
    {"value": "workspace-write", "name": "Workspace access", "description": "Edit workspace files; ask before writing outside the workspace or accessing the network."},
    {"value": "agent", "name": "Auto review", "description": "Only ask for actions detected as potentially unsafe"},
    {"value": "agent-full-access", "name": "Full access", "description": "Unrestricted access to the internet and any file on your computer"},
]
CODEX_COLLABORATION = [{"value": "default", "name": "Default"}, {"value": "plan", "name": "Plan"}]
CODEX_MODELS = [
    {"value": "gpt-5.6-terra", "name": "5.6 Terra"},
    {"value": "gpt-6.1-sol", "name": "6.1 Sol"},
]
CODEX_EFFORTS = [{"value": v, "name": v.capitalize()} for v in ("low", "medium", "high", "xhigh")]
CODEX_SPEEDS = [
    {"value": "off", "name": "Standard", "description": "Default speed, normal usage"},
    {"value": "fast", "name": "Fast", "description": "1.5x speed, increased usage"},
    {"value": "ultrafast", "name": "Ultrafast", "description": "The fastest available responses for latency-sensitive work."},
]

AGY_MODES = [
    {"value": "default", "name": "Default", "description": "Ask before edits and commands, per your permission settings."},
    {"value": "accept-edits", "name": "Accept edits", "description": "Approve file edits in the workspace without asking."},
    {"value": "plan", "name": "Plan", "description": "Plan carefully before executing a task."},
]
AGY_MODELS = [
    {"value": "gemini-3.8-flash", "name": "Gemini 3.8 Flash"},
    {"value": "claude-sonnet-4-6", "name": "Claude Sonnet 4.6 (Thinking)"},
]
OPENCODE_MODES = [
    {"value": "build", "name": "Build", "description": "The default agent. Executes tools based on configured permissions."},
    {"value": "plan", "name": "Plan", "description": "Read-only agent for exploring the codebase and planning work before implementation."},
]
OPENCODE_MODELS = [
    {"value": "opencode/big-pickle", "name": "opencode/Big Pickle"},
    {"value": "anthropic/claude-sonnet-5-5", "name": "anthropic/Claude Sonnet 5.5"},
]
OPENCODE_EFFORTS = [{"value": v, "name": v.capitalize()} for v in ("default", "low", "high")]
COPILOT_MODE_PREFIX = "https://agentclientprotocol.com/protocol/session-modes#"
COPILOT_MODES = [
    {"value": COPILOT_MODE_PREFIX + "agent", "name": "Agent", "description": "Default agent mode for conversational interactions"},
    {"value": COPILOT_MODE_PREFIX + "plan", "name": "Plan", "description": "Plan mode for creating and executing multi-step plans"},
    {"value": COPILOT_MODE_PREFIX + "autopilot", "name": "Autopilot", "description": "Autonomous mode that enables allow-all and runs until task completion without user interaction (experimental)"},
]
COPILOT_ALLOW_ALL = [
    {"value": "off", "name": "Manual", "description": "Require approval for tool, path, and URL requests"},
    {"value": "auto", "name": "Assisted", "description": "LLM review approves requests it judges safe; prompts otherwise. Not a security boundary."},
    {"value": "on", "name": "Allow All", "description": "Automatically approve all tool, path, and URL requests"},
]
CURSOR_MODES = [
    {"value": "agent", "name": "Agent", "description": "Full agent capabilities with tool access"},
    {"value": "plan", "name": "Plan", "description": "Read-only mode for planning and designing before implementation"},
    {"value": "ask", "name": "Ask", "description": "Q&A mode - no edits or command execution"},
]
CURSOR_MODELS = [
    {"value": "default", "name": "Auto"},
    {"value": "composer-2.5", "name": "Composer 2.5"},
    {"value": "claude-opus-5-5", "name": "Claude Opus 5.5"},
]
CURSOR_EFFORTS = [
    {"value": "low", "name": "Low"},
    {"value": "medium", "name": "Medium"},
    {"value": "high", "name": "High"},
]
CURSOR_FAST = [{"value": "false", "name": "Off"}, {"value": "true", "name": "Fast"}]
JUNIE_MODES = [
    {"value": "default", "name": "Default", "description": "Junie plans and implements as needed"},
    {"value": "plan", "name": "Plan", "description": "Junie prepares a plan and waits for your approval before implementing"},
    {"value": "goal", "name": "Goal", "description": "Junie works autonomously toward a configured goal"},
]
# Junie groups its models by provider.
JUNIE_MODELS = [
    {"group": "jetbrains-ai", "name": "JetBrains AI", "options": [
        {"value": "v1:7:jetbrains-ai:claude-sonnet-5-5", "name": "Claude Sonnet 5.5", "description": ""},
        {"value": "v1:7:jetbrains-ai:gpt-6.1-sol", "name": "GPT-6.1 Sol", "description": ""},
    ]},
]
JUNIE_EFFORTS = [{"value": v, "name": n} for v, n in (("low", "◎ Low effort"), ("medium", "◐ Medium effort"), ("high", "◕ High effort"))]
JUNIE_BRAVE = [{"value": "brave-auto", "name": "Auto"}, {"value": "on", "name": "Brave"}, {"value": "off", "name": "Safe"}]
PI_MODELS = [
    {"value": "openai-codex/gpt-6.1-sol", "name": "GPT-6.1 Sol"},
    {"value": "openai-codex/gpt-5.6-luna", "name": "GPT-5.6 Luna"},
    {"value": "openrouter/anthropic/claude-sonnet-5.5", "name": "Claude Sonnet 5.5"},
]
PI_LEVELS = [
    {"value": v, "name": n}
    for v, n in (("off", "Off"), ("low", "Low"), ("medium", "Medium"), ("high", "High"), ("xhigh", "Extra high"))
]
SIGNED_OUT_ENV = "MOBAIDE_FAKE_ACP_SIGNED_OUT"
STORE_ENV = "MOBAIDE_FAKE_ACP_STORE"
# The stored sessions ``session/list`` returns (the Antigravity flavor adds one).
STORED_SESSION_IDS = frozenset({"external-1111", "external-2222", "external-3333"})
LIMIT_RESET_ENV = "MOBAIDE_FAKE_ACP_LIMIT_RESET"
QUOTA_RESET_ENV = "MOBAIDE_FAKE_ACP_QUOTA_RESET"
NO_QUOTA_ENV = "MOBAIDE_FAKE_ACP_NO_QUOTA"
AUTH_REQUIRED = -32000
QUOTA_EXCEEDED = -32003


def store_dir() -> str:
    return os.environ.get(STORE_ENV) or os.path.join(tempfile.gettempdir(), "mobaide-fake-acp")


def load_stored(sid: str) -> list[dict[str, Any]] | None:
    """The turns of a fork saved by ``session/fork``, or None."""
    if not sid.startswith("fork-"):
        return None
    return read_thread(sid)


def read_thread(sid: str) -> list[dict[str, Any]] | None:
    """The turns saved for ``sid`` (a fork, or a Codex thread), or None."""
    try:
        with open(os.path.join(store_dir(), f"{sid}.json"), encoding="utf-8") as f:
            turns = json.load(f).get("turns")
    except (OSError, ValueError):
        return None
    return turns if isinstance(turns, list) else None


def save_thread(sid: str, turns: list[dict[str, Any]]) -> None:
    os.makedirs(store_dir(), exist_ok=True)
    with open(os.path.join(store_dir(), f"{sid}.json"), "w", encoding="utf-8") as f:
        json.dump({"turns": turns}, f)


def lock_thread(sid: str) -> Any | None:
    """An exclusive lock on ``sid`` that lasts while the file stays open (and
    so until this process exits), or None when another process holds it."""
    os.makedirs(store_dir(), exist_ok=True)
    f = open(os.path.join(store_dir(), f"{sid}.lock"), "a+b")
    try:
        if os.name == "nt":
            import msvcrt

            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def fork_point(turns: list[dict[str, Any]], point: dict[str, Any]) -> tuple[int, int] | None:
    """(turn, message) of the fork point: by message id, else by the text
    fingerprint and its 1-based occurrence, as both adapters do."""
    places = [(t, m) for t, turn in enumerate(turns) for m in range(len(turn["messages"]))]
    for t, m in places:
        if turns[t]["messages"][m]["id"] == point.get("messageId"):
            return t, m
    fingerprint = point.get("messageFingerprint")
    matches = [
        (t, m) for t, m in places
        if "sha256:" + hashlib.sha256(turns[t]["messages"][m]["text"].encode("utf-8")).hexdigest() == fingerprint
    ]
    occurrence = point.get("messageOccurrence") or 1
    return matches[occurrence - 1] if isinstance(occurrence, int) and 0 < occurrence <= len(matches) else None


def signed_out() -> bool:
    marker = os.environ.get(SIGNED_OUT_ENV)
    return bool(marker) and os.path.exists(marker)


AGY_LEVELS = [{"value": v, "name": v.capitalize()} for v in ("low", "medium", "high")]
# ``models.availableModels`` of ``session/new``: one entry per thinking level.
AGY_AVAILABLE_MODELS = [
    *({"modelId": f"gemini-3.8-flash-{lvl}", "name": f"Gemini 3.8 Flash ({lvl.capitalize()})"} for lvl in ("high", "medium", "low")),
    {"modelId": "claude-sonnet-4-6", "name": "Claude Sonnet 4.6 (Thinking)"},
]

# The ``card`` scenario's calls: a card with the first 14 blocks, a card with
# the other five and every option of a block, a block the catalog does not
# have, and a short form.
CARD_ALL_BLOCKS: dict[str, Any] = {
    "title": "Release check",
    "text": (
        "Release check: 128 tests passed, 2 failed (test_login on Windows, test_upload).\n"
        "The docs are out of date.\n"
        "Next step: fix the failures or ship anyway."
    ),
    "card": {
        "components": [
            {"id": "root", "component": "Column",
             "children": ["head", "summary", "stats", "box", "rule", "fails", "next", "notify", "note", "go"]},
            {"id": "head", "component": "Heading", "text": "Release check", "level": 1},
            {"id": "summary", "component": "Text", "text": "The build is **green**, but two tests fail."},
            {"id": "stats", "component": "Row", "children": ["passed", "failed"]},
            {"id": "passed", "component": "Stat", "text": "128", "label": "Passed", "tone": "ok"},
            {"id": "failed", "component": "Stat", "text": "2", "label": "Failed", "tone": "bad"},
            {"id": "box", "component": "Card", "child": "docs_row"},
            {"id": "docs_row", "component": "Row", "children": ["docs_icon", "docs"]},
            {"id": "docs_icon", "component": "Icon", "name": "warning", "@accessibility": {"label": "Warning"}},
            {"id": "docs", "component": "Tag", "text": "Docs out of date", "tone": "warn"},
            {"id": "rule", "component": "Divider"},
            {"id": "fails", "component": "List", "children": ["fail_login", "fail_upload"]},
            {"id": "fail_login", "component": "Text", "text": "`test_login` fails on Windows", "variant": "caption"},
            {"id": "fail_upload", "component": "Text", "text": "`test_upload` times out", "variant": "caption"},
            {"id": "next", "component": "ChoicePicker", "label": "Next step",
             "options": [{"label": "Fix the failures", "value": "fix"}, {"label": "Ship anyway", "value": "ship"}],
             "value": {"@path": "/next"}},
            {"id": "notify", "component": "CheckBox", "label": "Tell the team", "value": {"@path": "/notify"}},
            {"id": "note", "component": "TextField", "label": "Note", "value": {"@path": "/note"}},
            {"id": "go", "component": "Button", "label": "Continue"},
        ],
        "dataModel": {"next": ["fix"], "notify": True},
    },
}
CARD_MORE_BLOCKS: dict[str, Any] = {
    "title": "Rollout plan",
    "text": (
        "Rollout plan: 75% of the checks are done.\n"
        "Canary: 2 days, low risk. Blue-green: 4 hours, medium risk. All at once: 10 minutes, high risk.\n"
        "Pick the share of users, the start, the regions and the budget."
    ),
    "card": {
        "components": [
            {"id": "root", "component": "Column",
             "children": ["ready", "compare", "plans", "share", "start", "regions", "budget", "notes", "go"]},
            {"id": "ready", "component": "Progress", "label": "Checks done", "percent": 75, "tone": "ok"},
            {"id": "compare", "@accessibility": {"label": "Rollout plans compared"}, "component": "Table",
             "columns": ["Plan", "Time", "Risk", "Rollback"],
             "rows": [["Canary", "2 days", "Low", "One command"],
                      ["Blue-green", "4 hours", "Medium", "Switch the traffic back"],
                      ["All at once", "10 minutes", "High", ""]]},
            {"id": "plans", "component": "Tabs",
             "tabs": [{"title": "Canary", "child": "canary"}, {"title": "Blue-green", "child": "blue_green"}]},
            {"id": "canary", "component": "Column", "children": ["canary_text", "canary_ready"]},
            {"id": "canary_text", "component": "Text", "text": "A **small share** of users gets the new version first."},
            {"id": "canary_ready", "component": "Progress", "label": "Canary hosts ready", "percent": 100},
            {"id": "blue_green", "component": "Column", "children": ["blue_green_text", "blue_green_go"]},
            {"id": "blue_green_text", "component": "Text",
             "text": "Two full copies run, and the traffic moves in one step."},
            {"id": "blue_green_go", "component": "Button", "label": "Use blue-green"},
            {"id": "share", "component": "Slider", "label": "Share of users in %", "max": 100, "steps": 20,
             "value": {"@path": "/share"}},
            {"id": "start", "component": "DateTimeInput", "label": "Start", "enableDate": True, "enableTime": True,
             "value": {"@path": "/start"}},
            {"id": "regions", "component": "ChoicePicker", "label": "Regions", "variant": "multipleSelection",
             "displayStyle": "chips", "filterable": True,
             "options": [{"label": "US East", "value": "us_east"}, {"label": "US West", "value": "us_west"},
                         {"label": "Canada", "value": "canada"}, {"label": "Brazil", "value": "brazil"},
                         {"label": "Ireland", "value": "ireland"}, {"label": "Frankfurt", "value": "frankfurt"},
                         {"label": "Stockholm", "value": "stockholm"}, {"label": "Bahrain", "value": "bahrain"},
                         {"label": "Mumbai", "value": "mumbai"}, {"label": "Singapore", "value": "singapore"},
                         {"label": "Sydney", "value": "sydney"}, {"label": "Tokyo", "value": "tokyo"},
                         {"label": "Seoul", "value": "seoul"}, {"label": "Cape Town", "value": "cape_town"}],
             "value": {"@path": "/regions"}},
            {"id": "budget", "component": "TextField", "label": "Budget in $", "variant": "number",
             "placeholder": "For example 250", "value": {"@path": "/budget"}},
            {"id": "notes", "component": "TextField", "label": "Notes", "variant": "longText",
             "placeholder": "What must the team know?", "value": {"@path": "/notes"}},
            {"id": "go", "component": "Button", "label": "Start the rollout", "variant": "primary"},
        ],
        "dataModel": {"share": 25, "start": "2027-01-15T09:30", "regions": ["frankfurt", "us_east"],
                      "notes": "Watch the error rate.\nStop at 1%."},
    },
}
CARD_UNKNOWN_BLOCK: dict[str, Any] = {
    "title": "Office map",
    "text": "A map of the office.",
    "card": {"components": [{"id": "root", "component": "Map"}]},
}
CARD_FORM: dict[str, Any] = {
    "title": "Pick a planet",
    "text": "Pick a planet: Mercury, Venus or Mars. Say if you want its moons too.",
    "card": {
        "components": [
            {"id": "root", "component": "Column", "children": ["planet", "moons", "pick"]},
            {"id": "planet", "component": "ChoicePicker", "label": "Planet",
             "options": [{"label": "Mercury", "value": "mercury"}, {"label": "Venus", "value": "venus"},
                         {"label": "Mars", "value": "mars"}],
             "value": {"@path": "/planet"}},
            {"id": "moons", "component": "CheckBox", "label": "Show moons", "value": {"@path": "/moons"}},
            {"id": "pick", "component": "Button", "label": "Pick"},
        ],
    },
}
CARD_SERVER_PREFIX = "mobaide_cards_"

MARKDOWN = """## Result

Here is a **summary** of the change, with `inline code` and a [link](https://example.com).

1. Parse the input
2. Validate each field
   - reject empty names
   - trim whitespace
3. Save the record

```python
def save(record: dict) -> None:
    if not record.get("name"):
        raise ValueError("name is required")
    db.insert(record)
```

| File | Lines |
|------|------:|
| `app.py` | 120 |
| `models.py` | 48 |

> Note: run the tests before you merge.

---

That's all."""


class FakeAgent:
    def __init__(self, loop: asyncio.AbstractEventLoop, flavor: str = "claude") -> None:
        self.loop = loop
        self.codex = flavor == "codex"
        self.agy = flavor == "antigravity"
        # Signed in with a Gemini API key (``authenticate``), whatever the
        # signed-out marker says.
        self.key_auth = False
        self.opencode = flavor == "opencode"
        self.copilot = flavor == "copilot"
        self.cursor = flavor == "cursor"
        self.junie = flavor == "junie"
        self.pi = flavor == "pi"
        self.steers: dict[str, list[str]] = {}
        self.write_lock = threading.Lock()
        self.next_id = 1000
        self.pending: dict[int, asyncio.Future[Any]] = {}
        # Stored sessions removed by ``session/delete`` (this process only).
        self.deleted: set[str] = set()
        self.sessions: dict[str, dict[str, Any]] = {}
        self.cancelled: set[str] = set()
        self.turns: dict[str, asyncio.Task[Any]] = {}
        # agy: the answer of the prompt the running turn goes on under.
        self.answers: dict[str, asyncio.Future[Any]] = {}
        # Sessions whose turn waits for the client to answer a request.
        self.asking: dict[str, int] = {}
        self.tool_seq = 0
        # ``clientCapabilities._meta`` of ``initialize``.
        self.client_meta: dict[str, Any] = {}
        # The client declared ``clientCapabilities.subagents``.
        self.subagents = False
        # The client declared ``clientCapabilities.session.promptSuggestions``.
        self.prompt_suggestions = False
        # Sessions whose client holds a suggestion from this process.
        self.suggested: set[str] = set()
        # The messages of each session this process holds, per turn:
        # ``{"user": text, "messages": [{"id": messageId, "text": text}]}``.
        self.history: dict[str, list[dict[str, Any]]] = {}
        # Codex: the locks of the threads this process opened.
        self.writers: dict[str, Any] = {}
        self.reports_quota = flavor in ("claude", "codex") and os.environ.get(NO_QUOTA_ENV) != "1"
        # Used percent of the 5-hour and the weekly limit; None: no plan.
        self.quota_used: tuple[int, int] | None = (42, 64)
        self.quota_resets_at = time.time() + float(os.environ.get(QUOTA_RESET_ENV) or 7200)

    def hold_writer(self, sid: str) -> None:
        """Codex: the app-server that opens a thread stays its only writer
        until it exits; ``session/close`` does not let it go."""
        if not self.codex or sid in self.writers:
            return
        lock = lock_thread(sid)
        if lock is None:
            raise _RpcError(-32600, f"Invalid request: thread {sid} already has an active writer")
        self.writers[sid] = lock

    def send(self, message: dict[str, Any]) -> None:
        data = (json.dumps(message) + "\n").encode("utf-8")
        with self.write_lock:
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()

    def update(self, sid: str, update: dict[str, Any]) -> None:
        self.record(sid, update)
        self.send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": sid, "update": update}})

    def record(self, sid: str, update: dict[str, Any]) -> None:
        """Keep the messages a fork copies (a session's own, not a subagent's)."""
        turns = self.history.get(sid)
        content = update.get("content")
        if turns is None or not isinstance(content, dict) or content.get("type") != "text":
            return
        kind = update.get("sessionUpdate")
        if kind == "user_message_chunk":
            turns.append({"user": content.get("text") or "", "messages": []})
        elif kind == "agent_message_chunk" and turns:
            messages = turns[-1]["messages"]
            mid = update.get("messageId") or ""
            if messages and messages[-1]["id"] == mid:
                messages[-1]["text"] += content.get("text") or ""
            else:
                messages.append({"id": mid, "text": content.get("text") or ""})

    def fork(self, params: dict[str, Any]) -> dict[str, Any]:
        source = str(params.get("sessionId"))
        turns = self.history.get(source)
        if turns is None and self.codex:
            # Codex forks a thread it has not opened from its saved copy.
            turns = read_thread(source)
        if turns is None:
            raise _RpcError(-32002, f"Session {source} not found")
        meta = params.get("_meta")
        air = meta.get("jetbrains", {}).get("air", {}) if isinstance(meta, dict) else {}
        point = air.get("fork") if isinstance(air, dict) else None
        kept = [{"user": t["user"], "messages": list(t["messages"])} for t in turns]
        if isinstance(point, dict) and point.get("version") == 1 and not (self.opencode or self.agy or self.pi):
            at = fork_point(turns, point)
            if at is None:
                raise _RpcError(-32602, f"Fork point message {point.get('messageId')} was not found in session {source}")
            turn, message = at
            kept = kept[: turn + 1]
            if not self.codex:
                kept[turn]["messages"] = kept[turn]["messages"][: message + 1]
        fork_id = f"fork-{uuid.uuid4().hex}"
        save_thread(fork_id, kept)
        self.hold_writer(fork_id)
        # Like the real adapters, the fork is open in this process too.
        self.new_session(params.get("cwd") or os.getcwd(), sid=fork_id)
        self.history[fork_id] = kept
        return {"sessionId": fork_id, "configOptions": self.config(fork_id)}

    async def replay_stored(self, sid: str, turns: list[dict[str, Any]]) -> None:
        for i, turn in enumerate(turns):
            self.update(sid, {"sessionUpdate": "user_message_chunk", "messageId": f"{sid}-u{i}",
                              "content": {"type": "text", "text": turn["user"]}})
            for message in turn["messages"]:
                self.update(sid, {"sessionUpdate": "agent_message_chunk", "messageId": message["id"],
                                  "content": {"type": "text", "text": message["text"]}})
        title = (turns[0]["user"][:40] if turns else "") or "Forked session"
        self.sessions[sid]["title"] = title
        self.update(sid, {"sessionUpdate": "session_info_update", "title": title})

    async def call(self, method: str, params: dict[str, Any]) -> Any:
        self.next_id += 1
        req_id = self.next_id
        fut: asyncio.Future[Any] = self.loop.create_future()
        self.pending[req_id] = fut
        sid = params.get("sessionId")
        if isinstance(sid, str):
            self.asking[sid] = self.asking.get(sid, 0) + 1
        try:
            self.send({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
            return await fut
        finally:
            if isinstance(sid, str):
                self.asking[sid] -= 1

    def config(self, sid: str) -> list[dict[str, Any]]:
        s = self.sessions[sid]
        if self.agy:
            options = [
                {"id": "model", "name": "Model", "category": "model", "type": "select", "currentValue": s["model"], "options": AGY_MODELS},
                {"id": "thought_level", "name": "Thinking Level", "category": "thought_level", "type": "select", "currentValue": s["thought_level"], "options": AGY_LEVELS},
                {"id": "mode", "name": "Mode", "category": "mode", "type": "select", "currentValue": s["mode"], "options": AGY_MODES},
            ]
            # Like agy: a model without thinking levels drops the option.
            if s["model"] != "gemini-3.8-flash":
                options.pop(1)
            return options
        if self.opencode:
            options = [
                {"id": "model", "name": "Model", "category": "model", "type": "select", "currentValue": s["model"], "options": OPENCODE_MODELS},
                {"id": "effort", "name": "Effort", "category": "thought_level", "type": "select", "currentValue": s["effort"], "options": OPENCODE_EFFORTS},
                {"id": "mode", "name": "Session Mode", "category": "mode", "type": "select", "currentValue": s["mode"], "options": OPENCODE_MODES},
            ]
            # Like OpenCode: only a model with variants has the effort option.
            if s["model"] == "opencode/big-pickle":
                options.pop(1)
            return options
        if self.pi:
            # Like Pi: a model and a thinking level, and no mode to pick.
            return [
                {"id": "model", "name": "Model", "category": "model", "type": "select", "currentValue": s["model"], "options": PI_MODELS},
                {"id": "thought_level", "name": "Thinking", "category": "thought_level", "type": "select", "currentValue": s["thought_level"], "options": PI_LEVELS},
            ]
        if self.copilot:
            # Like Copilot on a plan with one model: no model option.
            return [
                {"id": "mode", "name": "Mode", "category": "mode", "type": "select", "currentValue": s["mode"], "options": COPILOT_MODES},
                {"id": "allow_all", "name": "Permissions", "category": "permissions", "type": "select", "currentValue": s["allow_all"], "options": COPILOT_ALLOW_ALL},
            ]
        if self.cursor:
            options = [
                {"id": "mode", "name": "Mode", "category": "mode", "type": "select", "currentValue": s["mode"], "options": CURSOR_MODES},
                {"id": "model", "name": "Model", "category": "model", "type": "select", "currentValue": s["model"], "options": CURSOR_MODELS},
            ]
            # Like Cursor: the settings of the picked model are options too.
            if s["model"] == "claude-opus-5-5":
                options.append({"id": "effort", "name": "Effort", "category": "thought_level", "type": "select", "currentValue": s["effort"], "options": CURSOR_EFFORTS})
            if s["model"] != "default":
                options.append({"id": "fast", "name": "Fast", "category": "model_config", "type": "select", "currentValue": s["fast"], "options": CURSOR_FAST})
            return options
        if self.junie:
            # Like Junie: its own modes have no category; Brave mode has "mode".
            return [
                {"id": "mode", "name": "Mode", "type": "select", "currentValue": s["mode"], "options": JUNIE_MODES},
                {"id": "model", "name": "Model", "category": "model", "type": "select", "currentValue": s["model"], "options": JUNIE_MODELS},
                {"id": "effort", "name": "Effort", "category": "thought_level", "type": "select", "currentValue": s["effort"], "options": JUNIE_EFFORTS},
                {"id": "brave_mode", "name": "Brave Mode", "category": "mode", "type": "select", "currentValue": s["brave_mode"], "options": JUNIE_BRAVE},
            ]
        if self.codex:
            return [
                {"id": "mode", "name": "Mode", "category": "mode", "type": "select", "currentValue": s["mode"], "options": CODEX_MODES},
                {"id": "collaboration_mode", "name": "Collaboration mode", "category": "collaboration_mode", "type": "select", "currentValue": s["collaboration_mode"], "options": CODEX_COLLABORATION},
                {"id": "model", "name": "Model", "category": "model", "type": "select", "currentValue": s["model"], "options": CODEX_MODELS},
                {"id": "reasoning_effort", "name": "Reasoning effort", "category": "thought_level", "type": "select", "currentValue": s["reasoning_effort"], "options": CODEX_EFFORTS},
                {"id": "fast-mode", "name": "Speed", "description": "Response speed and usage", "category": "speed", "type": "select", "currentValue": s["fast-mode"], "options": CODEX_SPEEDS},
            ]
        return [
            {"id": "mode", "name": "Mode", "category": "mode", "type": "select", "currentValue": s["mode"], "options": MODES},
            {"id": "model", "name": "Model", "category": "model", "type": "select", "currentValue": s["model"], "options": MODELS},
            {"id": "effort", "name": "Effort", "category": "thought_level", "type": "select", "currentValue": s["effort"], "options": EFFORTS},
            {"id": "fast", "name": "Fast mode", "category": "model_config", "type": "boolean", "currentValue": s["fast"]},
        ]

    def new_session(self, cwd: str, sid: str | None = None, title: str | None = None) -> str:
        sid = sid or str(uuid.uuid4())
        self.sessions[sid] = {
            "cwd": cwd,
            "mode": "default",
            "model": "smart",
            "effort": "high",
            "fast": False,
            "title": title,
            "used": 1200,
        }
        if self.codex:
            self.sessions[sid].update(
                {"mode": "agent", "collaboration_mode": "default", "model": "gpt-5.6-terra",
                 "reasoning_effort": "medium", "fast-mode": "off"}
            )
        if self.agy:
            self.sessions[sid].update({"model": "gemini-3.8-flash", "thought_level": "high"})
        if self.opencode:
            self.sessions[sid].update(
                {"mode": "build", "model": "opencode/big-pickle", "effort": "default"}
            )
        if self.copilot:
            self.sessions[sid].update({"mode": COPILOT_MODE_PREFIX + "agent", "allow_all": "off"})
        if self.cursor:
            self.sessions[sid].update({"mode": "agent", "model": "default", "effort": "medium", "fast": "false"})
        if self.junie:
            self.sessions[sid].update(
                {"model": "v1:7:jetbrains-ai:claude-sonnet-5-5", "effort": "medium", "brave_mode": "brave-auto"}
            )
        if self.pi:
            self.sessions[sid].update({"model": "openai-codex/gpt-6.1-sol", "thought_level": "medium"})
        return sid

    def models_block(self, sid: str) -> dict[str, Any]:
        """agy's ``models`` field of ``session/new`` and ``session/load``."""
        if not self.agy:
            return {}
        s = self.sessions[sid]
        current = s["model"] if s["model"] != "gemini-3.8-flash" else f"gemini-3.8-flash-{s['thought_level']}"
        return {"models": {"availableModels": AGY_AVAILABLE_MODELS, "currentModelId": current}}

    def config_ids(self) -> tuple[str, ...]:
        if self.agy:
            return ("model", "thought_level", "mode")
        if self.codex:
            return ("mode", "collaboration_mode", "model", "reasoning_effort", "fast-mode")
        if self.opencode:
            return ("model", "effort", "mode")
        if self.copilot:
            return ("mode", "allow_all")
        if self.pi:
            return ("model", "thought_level")
        if self.junie:
            return ("mode", "model", "effort", "brave_mode")
        return ("mode", "model", "effort", "fast")

    def commands(self, sid: str) -> None:
        if self.agy:
            available = [
                {"name": "goal", "description": "Run until the specified goal is completely finished."},
                {"name": "compact", "description": "Compact the conversation now (summarize history to free up the context window)."},
                {"name": "plan", "description": "Plan carefully before executing a task."},
                {"name": "browser", "description": "Invoke a browser agent for web tasks."},
                {"name": "learn", "description": "Reflect on recent successes or corrections to capture reusable skills or rules."},
            ]
        elif self.opencode:
            available = [
                {"name": "compact", "description": "Compact the session"},
                {"name": "init", "description": "Create or update AGENTS.md"},
                {"name": "review", "description": "Review changes [commit|branch|pr], defaults to uncommitted"},
            ]
        elif self.pi:
            available = [
                {"name": "compact", "description": "Summarize the conversation so far to free up context", "input": {"hint": "what the summary must keep (optional)"}},
                {"name": "mcp", "description": "Manage MCP servers: sign in, reconnect, enable or disable, and change exposure"},
            ]
        elif self.copilot:
            available = [
                {"name": "compact", "description": "Summarize conversation history to reduce context window usage. Optionally provide focus instructions.", "input": {"hint": "focus instructions"}},
                {"name": "model", "description": "Select the AI model for this session (use 'auto' to let Copilot pick automatically).", "input": {"hint": "model"}},
                {"name": "review", "description": "Run code review agent to analyze changes", "input": {"hint": "additional instructions"}},
                {"name": "usage", "description": "Display session usage metrics and statistics"},
            ]
        elif self.cursor:
            available = [
                {"name": "copy-request-id", "description": "Copy the last request ID to clipboard"},
                {"name": "create-rule", "description": "Create Cursor rules for persistent AI guidance. (builtin skill)"},
                {"name": "goal", "description": "Set a goal that Cursor will pursue to completion. (builtin skill)"},
            ]
        elif self.junie:
            available = [
                {"name": "compress", "description": "Compress context before the next task, which may discard some information"},
                {"name": "rollback", "description": "Roll back the last turns: the agent's context and the files its edit tools changed", "input": {"type": "unstructured", "hint": "number of turns (default 1)"}},
                {"name": "review", "description": "Review code changes (pick a git revision, or describe what to review)", "input": {"type": "unstructured", "hint": "commit, branch, range, or what to review (optional)"}},
            ]
        elif self.codex:
            available = [
                {"name": "plan", "description": "Turn plan mode on.", "input": None},
                {"name": "review", "description": "Review uncommitted changes, or review with custom instructions.", "input": {"hint": "optional review instructions"}},
                {"name": "status", "description": "Display session configuration and token usage.", "input": None},
                {"name": "compact", "description": "Summarize conversation to avoid hitting the context limit.", "input": None},
            ]
        else:
            available = [
                {"name": "review", "description": "Review the current changes", "input": {"hint": "what to focus on"}},
                {"name": "test", "description": "Run the project tests"},
                {"name": "compact", "description": "Compact the conversation context"},
            ]
        self.update(sid, {"sessionUpdate": "available_commands_update", "availableCommands": available})

    async def handle(self, msg: dict[str, Any]) -> None:
        method = msg.get("method")
        msg_id = msg.get("id")
        if method is None:
            fut = self.pending.pop(msg_id, None) if isinstance(msg_id, int) else None
            if fut is not None and not fut.done():
                fut.set_result(msg.get("result") if "result" in msg else {"error": msg.get("error")})
            return
        params = msg.get("params") or {}
        try:
            result = await self.dispatch(method, params)
        except _RpcError as exc:
            if msg_id is not None:
                error: dict[str, Any] = {"code": exc.code, "message": exc.message}
                if exc.data is not None:
                    error["data"] = exc.data
                self.send({"jsonrpc": "2.0", "id": msg_id, "error": error})
            return
        if msg_id is not None:
            self.send({"jsonrpc": "2.0", "id": msg_id, "result": result})

    def authenticate(self, params: dict[str, Any]) -> dict[str, Any]:
        """agy's ``gemini-api-key`` method: the key comes in ``_meta.apiKey``,
        or from ``GEMINI_API_KEY``. Set ``MOBAIDE_FAKE_AGY_NO_META=1`` to stand
        in for a build that reads the env only."""
        if params.get("methodId") != "gemini-api-key":
            raise _RpcError(-32602, "Unsupported authentication method")
        meta = params.get("_meta")
        key = meta.get("apiKey") if isinstance(meta, dict) else None
        if os.environ.get("MOBAIDE_FAKE_AGY_NO_META"):
            key = None
        if not key:
            key = os.environ.get("GEMINI_API_KEY")
        if not key:
            raise _RpcError(
                -32602,
                "GEMINI_API_KEY is not set; pass an API key in _meta.apiKey or set the "
                "GEMINI_API_KEY environment variable.",
            )
        self.key_auth = True
        return {}

    async def dispatch(self, method: str, params: dict[str, Any]) -> Any:
        if method == "initialize" and signed_out() and not (
            self.codex or self.agy or self.copilot or self.cursor or self.junie or self.pi
        ):
            # claude-agent-acp reports a missing login right after initialize.
            self.loop.call_later(0.05, lambda: self.send({
                "jsonrpc": "2.0", "method": "_auth/status_update",
                "params": {"authStatus": {"kind": "none", "label": "Not logged in"}},
            }))
        if method == "authenticate" and self.agy:
            return self.authenticate(params)
        if method in ("session/new", "session/load") and signed_out() and not self.key_auth and (
            self.codex or self.agy or self.copilot or self.cursor or self.junie or self.pi
        ):
            raise _RpcError(AUTH_REQUIRED, "Authentication required")
        if method == "session/list" and signed_out() and self.cursor:
            # Cursor lists its sessions only when it is signed in.
            raise _RpcError(AUTH_REQUIRED, "Authentication required")
        if method == "initialize":
            caps = params.get("clientCapabilities")
            meta = caps.get("_meta") if isinstance(caps, dict) else None
            self.client_meta = meta if isinstance(meta, dict) else {}
            self.subagents = isinstance(caps, dict) and isinstance(caps.get("subagents"), dict)
            session_caps = caps.get("session") if isinstance(caps, dict) else None
            self.prompt_suggestions = isinstance(session_caps, dict) and isinstance(
                session_caps.get("promptSuggestions"), dict
            )
            if self.agy:
                return {
                    "protocolVersion": 1,
                    "agentCapabilities": {
                        "loadSession": True,
                        "promptCapabilities": {"image": True, "audio": False, "embeddedContext": True},
                        "sessionCapabilities": {"resume": {}, "close": {}, "load": {}, "list": {}, "additionalDirectories": {}, "fork": {}},
                    },
                    "agentInfo": {"name": "Antigravity ACP Server", "version": "1.5.26"},
                    "authMethods": [
                        {"id": "oauth-personal", "name": "Google (personal)"},
                        {"id": "gemini-api-key", "name": "Gemini API key"},
                    ],
                }
            if self.opencode:
                return {
                    "protocolVersion": 1,
                    "agentCapabilities": {
                        "loadSession": True,
                        "promptCapabilities": {"image": True, "embeddedContext": True},
                        "sessionCapabilities": {"additionalDirectories": {}, "close": {}, "delete": {}, "fork": {}, "list": {}, "resume": {}},
                    },
                    "agentInfo": {"name": "OpenCode", "version": "2.2.5"},
                    "authMethods": [],
                }
            if self.copilot:
                return {
                    "protocolVersion": 1,
                    "agentCapabilities": {
                        "auth": {"logout": {}},
                        "loadSession": True,
                        "promptCapabilities": {"image": True, "audio": False, "embeddedContext": True},
                        "sessionCapabilities": {"close": {}, "list": {}},
                    },
                    "agentInfo": {"name": "Copilot", "title": "Copilot", "version": "1.0.129"},
                    "authMethods": [],
                    "_meta": {"steering": {"supported": True}},
                }
            if self.cursor:
                # Cursor sends no ``agentInfo``.
                return {
                    "protocolVersion": 1,
                    "agentCapabilities": {
                        "loadSession": True,
                        "mcpCapabilities": {"http": True, "sse": True},
                        "promptCapabilities": {"audio": False, "embeddedContext": False, "image": True},
                        "sessionCapabilities": {"list": {}},
                    },
                    "authMethods": [{"id": "cursor_login", "name": "Cursor Login"}],
                }
            if self.junie:
                return {
                    "protocolVersion": 1,
                    "agentCapabilities": {
                        "loadSession": True,
                        "promptCapabilities": {"audio": False, "image": True, "embeddedContext": True},
                        "mcpCapabilities": {"http": True, "sse": True},
                        "sessionCapabilities": {"fork": {}, "list": {}, "resume": {}, "delete": {}, "close": {}, "additionalDirectories": {}},
                        "auth": {"logout": {}},
                    },
                    "authMethods": [{"type": "agent", "id": "jetbrains-account", "name": "Junie Account", "description": "Log in via Junie Account in a browser."}],
                    "agentInfo": {"name": "@jetbrains/junie", "version": "26.11.1 (4020.10)", "title": "Junie"},
                    "_meta": {"steering": {"supported": True}},
                }
            if self.pi:
                return {
                    "protocolVersion": 1,
                    "agentCapabilities": {
                        "loadSession": True,
                        "promptCapabilities": {"image": True},
                        "sessionCapabilities": {"list": {}, "close": {}, "fork": {}},
                    },
                    "agentInfo": {"name": "pi", "title": "Pi", "version": "1.5.2"},
                    "authMethods": [],
                    "_meta": {"steering": {"supported": True}},
                }
            info = (
                {"name": "fake-codex-acp", "title": "Codex", "version": "1.0.0"}
                if self.codex
                else {"name": "fake-acp-agent", "title": "Fake Agent", "version": "1.0.0"}
            )
            return {
                "protocolVersion": 1,
                "agentCapabilities": {
                    "loadSession": True,
                    "promptCapabilities": {"image": True, "embeddedContext": True},
                    "sessionCapabilities": {"list": {}, "close": {}, "delete": {}, "fork": {}, "resume": {}, "systemPrompt": {}},
                    **({"quota": {}} if self.reports_quota else {}),
                },
                "agentInfo": info,
                "authMethods": [],
                "_meta": {"steering": {"supported": True}},
            }
        if method == "quota/status" and self.reports_quota:
            return self.quota()
        if method == "session/new":
            # agy works in its own working directory, whatever ``cwd`` says.
            sid = self.new_session(os.getcwd() if self.agy else params.get("cwd") or os.getcwd())
            self.note_card_server(sid, params)
            self.hold_writer(sid)
            self.history[sid] = []
            self.loop.call_later(0.05, self.commands, sid)
            return {"sessionId": sid, "configOptions": self.config(sid), **self.models_block(sid)}
        if method == "session/list" and self.agy:
            # Like agy: every folder's conversations, not newest first, and
            # the ``cwd`` filter ignored.
            here = os.getcwd()
            return {
                "sessions": [
                    {"sessionId": "external-3333", "cwd": "/elsewhere/other-project", "title": "Write release notes", "updatedAt": "2026-11-08T09:00:00Z"},
                    {"sessionId": "external-2222", "cwd": params.get("cwd") or here, "title": "Fix flaky upload test", "updatedAt": "2026-11-08T10:00:00Z"},
                    {"sessionId": "external-1111", "cwd": params.get("cwd") or here, "title": "Refactor the login flow", "updatedAt": "2026-11-09T08:30:00Z"},
                ]
            }
        if method == "session/delete":
            sid = str(params.get("sessionId"))
            if sid not in STORED_SESSION_IDS or sid in self.deleted:
                raise _RpcError(-32002, "Resource not found")
            self.deleted.add(sid)
            return {}
        if method == "session/list":
            cwd = params.get("cwd") or os.getcwd()
            now = datetime.now(UTC).isoformat()
            titles = (
                ("Add retries to the sync job", "Explain the cache layer")
                if self.codex
                else ("Refactor the login flow", "Fix flaky upload test")
            )
            rows = [
                {"sessionId": "external-1111", "cwd": cwd, "title": titles[0], "updatedAt": now},
                {"sessionId": "external-2222", "cwd": cwd, "title": titles[1], "updatedAt": now},
            ]
            return {"sessions": [r for r in rows if r["sessionId"] not in self.deleted]}
        if method == "session/fork" and not (self.copilot or self.cursor):
            return self.fork(params)
        if method == "session/load":
            sid = params["sessionId"]
            if read_thread(sid) is not None:
                self.hold_writer(sid)
            self.new_session(params.get("cwd") or os.getcwd(), sid=sid, title="Earlier session")
            self.note_card_server(sid, params)
            self.history[sid] = []
            stored = load_stored(sid)
            if stored is not None:
                await self.replay_stored(sid, stored)
            else:
                await self.replay(sid)
            self.commands(sid)
            return {"configOptions": self.config(sid), **self.models_block(sid)}
        if method == "session/resume":
            sid = params["sessionId"]
            if read_thread(sid) is not None:
                self.hold_writer(sid)
            self.new_session(params.get("cwd") or os.getcwd(), sid=sid)
            return {"configOptions": self.config(sid)}
        if method == "session/close":
            self.sessions.pop(str(params.get("sessionId")), None)
            return {}
        if method == "session/set_config_option":
            sid = params["sessionId"]
            s = self.sessions.get(sid)
            if s is None:
                raise _RpcError(-32002, "Unknown session")
            config_id = params.get("configId")
            if config_id not in self.config_ids():
                raise _RpcError(-32602, "Unknown config option")
            if config_id == "fast-mode" and params.get("value") not in {v["value"] for v in CODEX_SPEEDS}:
                # As codex-acp: the values of the former toggle are refused too.
                raise _RpcError(-32602, "Invalid params")
            s[config_id] = params.get("value")
            return {"configOptions": self.config(sid)}
        if method == "session/set_mode":
            s = self.sessions[params["sessionId"]]
            s["mode"] = params.get("modeId")
            return {}
        if method == "session/prompt":
            sid = params["sessionId"]
            if sid not in self.sessions:
                raise _RpcError(-32002, "Unknown session")
            running = self.turns.get(sid)
            if self.agy and running is not None and not running.done():
                return await self.agy_steer(sid, running, params.get("prompt") or [])
            self.cancelled.discard(sid)
            prompt = params.get("prompt") or []
            if sid in self.history:
                text = " ".join(b.get("text", "") for b in prompt if b.get("type") == "text").strip()
                self.history[sid].append({"user": text, "messages": []})
            self.withdraw_suggestion(sid)
            task = asyncio.ensure_future(self.prompt_turn(sid, prompt))
            self.turns[sid] = task
            if self.agy:
                return await self.agy_answer(sid, task)
            result = await task
            if self.codex and sid in self.history:
                save_thread(sid, self.history[sid])
            self.suggest_later(sid, prompt, result)
            return result
        if method == "session/cancel":
            self.cancelled.add(str(params.get("sessionId")))
            return None
        if method == "_session/steering" and not (self.agy or self.cursor):
            sid = params.get("sessionId")
            turn = self.turns.get(sid) if isinstance(sid, str) else None
            if turn is None or turn.done():
                return {"outcome": "promptRequired", "reason": "noRunningTurn"}
            text = " ".join(b.get("text", "") for b in params.get("prompt") or [] if b.get("type") == "text")
            self.steers.setdefault(sid, []).append(text.strip())
            return {"outcome": "injected"}
        raise _RpcError(-32601, f"Method not found: {method}")

    async def agy_steer(self, sid: str, running: asyncio.Task[Any], prompt: list[dict[str, Any]]) -> Any:
        """A prompt during a turn steers it, as agy does (no ``_session/steering``)."""
        if self.asking.get(sid):
            raise _RpcError(-32603, f"Can't add this prompt to session {sid}: the running prompt is waiting "
                                    "for a permission or question answer; answer it or send session/cancel, "
                                    "then send this prompt again")
        text = " ".join(b.get("text", "") for b in prompt if b.get("type") == "text")
        self.steers.setdefault(sid, []).append(text.strip())
        before = self.answers.get(sid)
        if before is not None and not before.done():
            before.set_result({"stopReason": "end_turn"})
        return await self.agy_answer(sid, running)

    async def agy_answer(self, sid: str, task: asyncio.Task[Any]) -> Any:
        answer: asyncio.Future[Any] = self.loop.create_future()
        self.answers[sid] = answer

        def settle(t: asyncio.Task[Any]) -> None:
            if answer.done():
                return
            if t.cancelled():
                answer.cancel()
            elif t.exception() is not None:
                answer.set_exception(t.exception())  # type: ignore[arg-type]
            else:
                answer.set_result(t.result())

        task.add_done_callback(settle)
        return await answer

    async def replay(self, sid: str) -> None:
        self.update(sid, {"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": "Can you check the login handler?"}})
        self.update(sid, {"sessionUpdate": "agent_message_chunk", "messageId": "r1", "content": {"type": "text", "text": "Sure — I read the handler and fixed the null check."}})
        self.update(sid, {"sessionUpdate": "tool_call", "toolCallId": "replay-edit", "title": "Edit login.py", "kind": "edit", "status": "completed",
                          "locations": [{"path": "/project/login.py", "line": 12}],
                          "content": [{"type": "diff", "path": "/project/login.py", "oldText": "if user:\n    login(user)\n", "newText": "if user is not None:\n    login(user)\n"}]})
        if self.cursor:
            # Cursor replays a plan as its tool call only: the plan is in the
            # input, and ``cursor/create_plan`` is not asked again.
            self.update(sid, {"sessionUpdate": "tool_call", "toolCallId": "replay-plan", "title": "Create Plan: Fix the login", "kind": "other", "status": "completed",
                              "rawInput": {"_toolName": "createPlan", "name": "Fix the login", "plan": "## Steps\n\n1. Read the code\n2. Write the fix\n"}})
        if self.subagents and self.cursor:
            # Cursor replays a finished subagent with its final state.
            child = "replay-agent"
            self.update(sid, {"sessionUpdate": "subagent_spawned", "subagentSessionId": child, "name": "explore",
                              "task": "Find the login handler", "capabilities": {}})
            self.update(sid, {"sessionUpdate": "subagent_state_update", "subagentSessionId": child, "state": "completed"})
        elif self.subagents and (self.codex or not (self.agy or self.opencode or self.copilot or self.junie or self.pi)):
            # A replayed subagent: idle, with no capabilities.
            child = f"{sid}-replay-agent"
            self.update(sid, {"sessionUpdate": "subagent_update", "sessionId": child, "title": "Find the login handler",
                              "description": "Explore", "state": {"state": "idle", "stopReason": "end_turn"}})
            self.update(child, {"sessionUpdate": "session_message", "messageId": "replay-task", "senderSessionId": sid,
                                "recipientSessionId": child, "content": [{"type": "text", "text": "Find the login handler."}]})
            self.update(child, {"sessionUpdate": "tool_call", "toolCallId": "replay-read", "title": "Read login.py",
                                "kind": "read", "status": "completed"})
        if not self.copilot:
            # Copilot replays a stored session without its title.
            self.update(sid, {"sessionUpdate": "session_info_update", "title": "Earlier session"})

    def suggest_later(self, sid: str, prompt: list[dict[str, Any]], result: Any) -> None:
        """Claude Code's predicted next prompt, as claude-agent-acp sends it:
        a moment after the reply, only to a client that declared the
        capability, and only after a turn that ended normally."""
        if not self.prompt_suggestions or self.codex or self.agy or self.opencode or self.copilot \
                or self.cursor or self.junie or self.pi:
            return
        text = " ".join(b.get("text", "") for b in prompt if b.get("type") == "text").lower()
        if "suggest" not in text or not isinstance(result, dict) or result.get("stopReason") != "end_turn":
            return

        def send() -> None:
            if sid in self.sessions and not (sid in self.turns and not self.turns[sid].done()):
                self.suggested.add(sid)
                self.update(sid, {"sessionUpdate": "prompt_suggestions_update",
                                  "suggestions": [{"prompt": [{"type": "text", "text": SUGGESTED_PROMPT}]}]})
        self.loop.call_later(0.05, send)

    def withdraw_suggestion(self, sid: str) -> None:
        """A prompt spends the suggestion: the adapter withdraws its list."""
        if sid in self.suggested:
            self.suggested.discard(sid)
            self.update(sid, {"sessionUpdate": "prompt_suggestions_update", "suggestions": []})

    def stopped(self, sid: str) -> bool:
        return sid in self.cancelled

    async def stream(self, sid: str, text: str, kind: str = "agent_message_chunk", delay: float = 0.02, message_id: str | None = None) -> bool:
        mid = message_id or str(uuid.uuid4())
        words = text.split(" ")
        for i, word in enumerate(words):
            if self.stopped(sid):
                return False
            steers = self.steers.pop(sid, None)
            chunk = word if i == 0 else " " + word
            if steers:
                # A message that streams goes on before the agent reads the new one.
                goes_on = i > 0 and not self.agy
                if goes_on:
                    self.update(sid, {"sessionUpdate": kind, "messageId": mid, "content": {"type": "text", "text": chunk}})
                mid = str(uuid.uuid4())
                for note in steers:
                    self.update(sid, {"sessionUpdate": kind, "messageId": mid,
                                      "content": {"type": "text", "text": f"(Noted mid-turn: {note}) "}})
                if goes_on:
                    continue
            self.update(sid, {"sessionUpdate": kind, "messageId": mid, "content": {"type": "text", "text": chunk}})
            await asyncio.sleep(delay)
        return True

    async def prompt_turn(self, sid: str, prompt: list[dict[str, Any]]) -> dict[str, Any]:
        self.copilot_event(sid, "assistant.turn_start")
        try:
            return await self.turn(sid, prompt)
        finally:
            self.copilot_event(sid, "assistant.idle", {"aborted": True} if self.stopped(sid) else {})
            self.copilot_event(sid, "session.idle")

    def copilot_event(self, sid: str, kind: str, data: dict[str, Any] | None = None) -> None:
        """A Copilot session event, sent only to a client that opted in."""
        meta = self.client_meta.get("github.com/copilot")
        events = meta.get("events") if isinstance(meta, dict) else None
        if not self.copilot or not isinstance(events, list) or kind not in events:
            return
        self.send({"jsonrpc": "2.0", "method": "github.com/copilot/sessionEvent",
                   "params": {"sessionId": sid, "type": kind, "timestamp": datetime.now(UTC).isoformat(), "data": data or {}}})

    def child_update(self, sid: str, child: str, event: dict[str, Any]) -> None:
        self.send({"jsonrpc": "2.0", "method": "opencode/session/child_update",
                   "params": {"rootSessionId": sid, "childSessionId": child, "parentSessionId": sid,
                              "depth": 1, "title": "Explore", **event}})

    async def wake_later(self, sid: str) -> bool:
        """A command that ends after the answer and wakes the agent."""
        run = self.tool_id("exec")
        ok = await self.stream(sid, "I started the tests in the background.")
        rest = {"kind": "execute", "title": "Run tests in the background",
                "rawInput": {"command": "sleep 1 && echo done", "detach": True}}
        if self.copilot:
            self.update(sid, {"sessionUpdate": "tool_call", "toolCallId": run, "status": "pending", **rest})
            self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": run, "status": "completed",
                              "content": [{"type": "content", "content": {"type": "text", "text": "<command started in detached background with shellId: 0>"}}]})
        else:
            self.update(sid, {"sessionUpdate": "tool_call", "toolCallId": run, "status": "in_progress", **rest})
        if ok:
            self.loop.call_later(WAKE_DELAY, lambda: asyncio.ensure_future(self.woken_turn(sid, run)))
        return ok

    async def woken_turn(self, sid: str, run: str) -> None:
        if sid not in self.sessions:
            return
        if self.copilot:
            self.update(sid, {"sessionUpdate": "tool_call", "toolCallId": self.tool_id("read"), "title": "Reading shell output",
                              "kind": "read", "status": "completed",
                              "content": [{"type": "content", "content": {"type": "text", "text": "done\n<detached command with shellId: 0 completed with exit code 0>"}}]})
        else:
            self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": run, "status": "completed",
                              "content": [{"type": "content", "content": {"type": "text", "text": "done"}}]})
        self.copilot_event(sid, "assistant.turn_start")
        await self.stream(sid, "The background tests passed.")
        self.copilot_event(sid, "assistant.idle")
        self.copilot_event(sid, "session.idle")

    async def opencode_background(self, sid: str) -> bool:
        """A subagent that runs on after the answer and wakes the parent."""
        if self.client_meta.get("opencode/child-session-updates") is not True:
            # OpenCode before 2.3 ran the subagent inside the turn.
            return await self.stream(sid, "The subagent finished: the code looks fine.")
        child = f"ses_child{self.tool_id('c')}"
        read = f"{child}:{self.tool_id('read')}"
        meta = {"opencode/child-session": {"id": child, "parentID": sid, "depth": 1, "title": "Explore"}}
        self.child_update(sid, child, {"type": "status", "status": "created"})
        self.child_update(sid, child, {"type": "status", "status": "running"})
        self.child_update(sid, child, {"type": "update", "update": {
            "sessionUpdate": "tool_call", "toolCallId": read, "title": "Explore: Read app.py", "kind": "read",
            "status": "in_progress", "_meta": meta}})
        # Only its tool calls show in the parent chat.
        self.child_update(sid, child, {"type": "update", "update": {
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "child text"}, "_meta": meta}})
        ok = await self.stream(sid, "I started a subagent to explore the code.")

        async def finish() -> None:
            await asyncio.sleep(WAKE_DELAY)
            if sid not in self.sessions:
                return
            self.child_update(sid, child, {"type": "update", "update": {
                "sessionUpdate": "tool_call_update", "toolCallId": read, "status": "completed", "_meta": meta}})
            self.child_update(sid, child, {"type": "status", "status": "completed"})
            await asyncio.sleep(0.2)
            await self.stream(sid, "The subagent finished: the code looks fine.")

        if ok:
            asyncio.ensure_future(finish())
        return ok

    def subagent_state(self, sid: str, child: str, state: dict[str, Any], **extra: Any) -> None:
        self.update(sid, {"sessionUpdate": "subagent_update", "sessionId": child, "state": state, **extra})

    def subagent_task(self, sid: str, child: str, message_id: str, text: str) -> None:
        """A task as claude-agent-acp and codex-acp ≥ 2.13 send it: the
        parent's outgoing view and the child's incoming one, linked."""
        content = [{"type": "text", "text": text}]
        self.update(sid, {"sessionUpdate": "session_message", "messageId": message_id, "senderSessionId": sid,
                          "recipientSessionId": child, "recipientMessageId": message_id, "content": content})
        self.update(child, {"sessionUpdate": "session_message", "messageId": message_id, "senderSessionId": sid,
                            "recipientSessionId": child, "senderMessageId": message_id, "content": content})

    async def rfd_subagents(self, sid: str, ask: bool) -> bool:
        """Subagent sessions in the stable form, as claude-agent-acp and
        codex-acp send them."""
        if not self.subagents:
            # Without the capability the adapter flattens them into the parent stream.
            launch = self.tool_id("task")
            self.update(sid, {"sessionUpdate": "tool_call", "toolCallId": launch, "title": "Find the login code",
                              "kind": "think", "status": "in_progress",
                              "rawInput": {"subagent_type": "Explore", "description": "Find the login code"}})
            self.update(sid, {"sessionUpdate": "tool_call", "toolCallId": self.tool_id("read"), "title": "Read login.py",
                              "kind": "read", "status": "completed", "_meta": {"claudeCode": {"parentToolUseId": launch}}})
            self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": launch, "status": "completed",
                              "content": [{"type": "content", "content": {"type": "text", "text": "The handler checks the user."}}]})
            return await self.stream(sid, "The subagent found the login handler.")
        # codex-acp grants cancel only while a child's turn runs.
        idle_caps: dict[str, Any] = {"capabilities": None} if self.codex else {}
        child = f"{sid}-agent-{self.tool_id('a')}"
        launch = self.tool_id("task")
        self.update(sid, {"sessionUpdate": "subagent_update", "sessionId": child, "title": "Find the login code",
                          "description": "Explore", "capabilities": {"cancel": {}}, "state": {"state": "running"}})
        self.subagent_task(sid, child, launch, "Find where the login handler checks the user.")
        codex_messages = self.codex and not CODEX_LAST_MESSAGE_ANSWER
        if codex_messages:
            # codex-acp ≥ 2.13 links the two views of a message with no content.
            self.update(sid, {"sessionUpdate": "session_message", "messageId": launch, "senderSessionId": sid,
                              "recipientSessionId": child, "recipientMessageId": launch})
        read = self.tool_id("read")
        self.update(child, {"sessionUpdate": "tool_call", "toolCallId": read, "title": "Read login.py", "kind": "read",
                            "status": "in_progress"})
        steps = ["Find the handler", "Check the user test"]
        self.update(child, {"sessionUpdate": "plan", "entries": [
            {"content": step, "priority": "medium", "status": "in_progress" if i == 0 else "pending"}
            for i, step in enumerate(steps)]})
        if codex_messages:
            self.subagent_task(sid, child, self.tool_id("followup"), "Also check the logout handler.")
            self.update(sid, {"sessionUpdate": "session_message", "messageId": self.tool_id("progress"),
                              "senderSessionId": child, "recipientSessionId": sid,
                              "content": [{"type": "text", "text": "Reading login.py now."}]})
        if ask:
            perm = self.tool_id("perm")
            self.update(child, {"sessionUpdate": "tool_call", "toolCallId": perm, "title": "rm -rf build/",
                                "kind": "execute", "status": "pending"})
            self.subagent_state(sid, child, {"state": "requires_action"})
            asked = asyncio.ensure_future(self.call("session/request_permission", {
                "sessionId": child,
                "toolCall": {"toolCallId": perm, "title": "rm -rf build/", "kind": "execute"},
                "options": [{"optionId": "allow", "name": "Allow once", "kind": "allow_once"},
                            {"optionId": "reject", "name": "Reject", "kind": "reject_once"}],
            }))
            while not asked.done():
                if self.stopped(sid) or self.stopped(child):
                    # As claude-agent-acp: a stop ends the child, which the
                    # client takes as the end of its open requests.
                    self.subagent_state(sid, child, {"state": "idle", "stopReason": "cancelled"}, **idle_caps)
                    break
                await asyncio.sleep(0.05)
            result = await asked
            outcome = (result or {}).get("outcome") or {}
            allowed = outcome.get("outcome") == "selected" and outcome.get("optionId") == "allow"
            if not (self.stopped(child) or self.stopped(sid)):
                self.subagent_state(sid, child, {"state": "running"})
                self.update(child, {"sessionUpdate": "tool_call_update", "toolCallId": perm,
                                    "status": "completed" if allowed else "failed"})
        for _ in range(4):
            if self.stopped(child) or self.stopped(sid):
                # A parent's cancel stops the foreground subagent it waits on.
                self.subagent_state(sid, child, {"state": "idle", "stopReason": "cancelled"}, **idle_caps)
                return False if self.stopped(sid) else await self.stream(sid, "The subagent was stopped.")
            await asyncio.sleep(0.05)
        self.update(child, {"sessionUpdate": "tool_call_update", "toolCallId": read, "status": "completed"})
        self.update(child, {"sessionUpdate": "plan", "entries": [
            {"content": step, "priority": "medium", "status": "completed"} for step in steps]})
        answer = "The login handler checks the user in login.py, line 12."
        self.update(child, {"sessionUpdate": "agent_message_chunk", "messageId": str(uuid.uuid4()),
                            "content": {"type": "text", "text": answer}})
        if not self.codex or codex_messages:
            # The launch's result (Codex: its final answer) as the child's message to the parent.
            self.update(sid, {"sessionUpdate": "session_message", "messageId": f"{launch}:reply",
                              "senderSessionId": child, "recipientSessionId": sid,
                              "content": [{"type": "text", "text": answer}]})
        self.subagent_state(sid, child, {"state": "idle", "stopReason": "end_turn"}, **idle_caps)
        background = f"{sid}-agent-{self.tool_id('a')}"
        self.update(sid, {"sessionUpdate": "subagent_update", "sessionId": background, "title": "Run the tests",
                          "description": "general-purpose", "capabilities": {"cancel": {}}, "state": {"state": "running"}})
        self.subagent_task(sid, background, self.tool_id("task"), "Run the test suite and report failures.")
        run = self.tool_id("exec")
        self.update(background, {"sessionUpdate": "tool_call", "toolCallId": run, "title": "pytest -q", "kind": "execute",
                                 "status": "in_progress", "rawInput": {"command": "pytest -q"}})
        asyncio.ensure_future(self.background_subagent(sid, background, run, idle_caps))
        return await self.stream(sid, "The login handler checks the user. The tests run in the background.")

    async def background_subagent(self, sid: str, child: str, run: str, idle_caps: dict[str, Any]) -> None:
        for _ in range(max(1, int(SUBAGENT_DELAY / 0.05))):
            if sid not in self.sessions:
                return
            if self.stopped(child):
                self.subagent_state(sid, child, {"state": "idle", "stopReason": "cancelled"}, **idle_caps)
                return
            await asyncio.sleep(0.05)
        self.update(child, {"sessionUpdate": "tool_call_update", "toolCallId": run, "status": "completed",
                            "content": [{"type": "content", "content": {"type": "text", "text": "12 passed"}}]})
        self.update(child, {"sessionUpdate": "agent_message_chunk", "messageId": str(uuid.uuid4()),
                            "content": {"type": "text", "text": "All 12 tests passed."}})
        self.subagent_state(sid, child, {"state": "idle", "stopReason": "end_turn"}, **idle_caps)

    async def cursor_subagents(self, sid: str) -> bool:
        """A background subagent in Cursor's draft form: the prompt waits for it."""
        launch = self.tool_id("task")
        self.update(sid, {"sessionUpdate": "tool_call", "toolCallId": launch, "title": "Run the tests", "kind": "other",
                          "status": "in_progress", "rawInput": {"_toolName": "task", "description": "Run the tests"}})
        if not self.subagents:
            # Without the capability the prompt ends while the subagent runs.
            return await self.stream(sid, "A subagent runs the tests in the background.")
        child = f"agent-{self.tool_id('a')}"
        meta = {"cursor": {"toolCallId": launch, "agentId": child}}
        self.update(sid, {"sessionUpdate": "subagent_spawned", "subagentSessionId": child, "name": "shell",
                          "task": "Run the test suite and report failures.", "capabilities": {}, "_meta": meta})
        run = self.tool_id("exec")
        self.update(child, {"sessionUpdate": "tool_call", "toolCallId": run, "title": "pytest -q", "kind": "execute",
                            "status": "in_progress", "rawInput": {"command": "pytest -q"}})
        if not await self.stream(sid, "A subagent runs the tests in the background."):
            self.update(sid, {"sessionUpdate": "subagent_state_update", "subagentSessionId": child,
                              "state": "cancelled", "_meta": meta})
            return False
        for _ in range(max(1, int(SUBAGENT_DELAY / 0.05))):
            if self.stopped(sid):
                # Stop ends the prompt and its subagents.
                self.update(sid, {"sessionUpdate": "subagent_state_update", "subagentSessionId": child,
                                  "state": "cancelled", "_meta": meta})
                return False
            await asyncio.sleep(0.05)
        self.update(child, {"sessionUpdate": "tool_call_update", "toolCallId": run, "status": "completed",
                            "content": [{"type": "content", "content": {"type": "text", "text": "12 passed"}}]})
        self.update(sid, {"sessionUpdate": "subagent_state_update", "subagentSessionId": child,
                          "state": "completed", "_meta": meta})
        self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": launch, "status": "completed",
                          "content": [{"type": "content", "content": {"type": "text", "text": "All 12 tests passed."}}]})
        return await self.stream(sid, "The subagent finished: all 12 tests passed.")

    async def opencode_retry(self, sid: str) -> bool:
        """Rate-limited model calls: two retry waits, then the answer."""
        for attempt in (1, 2):
            at = datetime.fromtimestamp(time.time() + RETRY_DELAY, UTC).isoformat(timespec="milliseconds")
            retry = {"attempt": attempt, "nextRetryAt": at.replace("+00:00", "Z"),
                     "error": {"type": "APIError", "message": "Rate limit exceeded", "status": 429,
                               "retryAfterMs": int(RETRY_DELAY * 1000), "response": {"body": "{\"error\":\"rate_limit\"}"}}}
            self.update(sid, {"sessionUpdate": "session_info_update", "_meta": {"opencode/retry": retry}})
            for _ in range(max(1, int(RETRY_DELAY / 0.05))):
                if self.stopped(sid):
                    return False
                await asyncio.sleep(0.05)
        self.update(sid, {"sessionUpdate": "session_info_update", "_meta": {"opencode/retry": None}})
        return await self.stream(sid, "The model answered after two retries.")

    async def copilot_background(self, sid: str) -> bool:
        """An async shell: the prompt stays open after the foreground settled."""
        run = self.tool_id("exec")
        self.update(sid, {"sessionUpdate": "tool_call", "toolCallId": run, "kind": "execute", "status": "pending",
                          "title": "Run tests in the background", "rawInput": {"command": "sleep 1 && echo done", "mode": "async"}})
        self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": run, "status": "completed",
                          "content": [{"type": "content", "content": {"type": "text", "text": "<command started in background with shellId: 0>"}}]})
        if not await self.stream(sid, "I started the tests in the background."):
            return False
        self.copilot_event(sid, "assistant.idle")
        for _ in range(int(WAKE_DELAY / 0.05)):
            if self.stopped(sid):
                return False
            await asyncio.sleep(0.05)
        self.update(sid, {"sessionUpdate": "tool_call", "toolCallId": self.tool_id("read"), "title": "Reading shell output",
                          "kind": "read", "status": "completed",
                          "content": [{"type": "content", "content": {"type": "text", "text": "done\n<shellId: 0 completed with exit code 0>"}}]})
        self.copilot_event(sid, "assistant.turn_start")
        return await self.stream(sid, "The background tests passed.")

    async def turn(self, sid: str, prompt: list[dict[str, Any]]) -> dict[str, Any]:
        text = " ".join(b.get("text", "") for b in prompt if b.get("type") == "text").strip()
        images = sum(1 for b in prompt if b.get("type") == "image")
        lower = text.lower()
        s = self.sessions[sid]
        if not s.get("title"):
            s["title"] = (text[:40] or "Image question").strip()
            self.update(sid, {"sessionUpdate": "session_info_update", "title": s["title"]})
        if "crash" in lower:
            await asyncio.sleep(0.2)
            sys.stderr.write("fake agent: crashing on purpose\n")
            sys.stderr.flush()
            os._exit(3)
        if "fail" in lower:
            await asyncio.sleep(0.2)
            reason = "The model request failed (fake error)"
            if self.codex:
                self.update(sid, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": f"{reason}\n\n"}})
                raise _RpcError(-32603, "Internal error", {"message": "Codex turn failed.", "codexErrorInfo": "serverOverloaded"})
            raise _RpcError(-32603, reason)
        if not (self.agy or self.copilot or self.cursor or self.junie or self.pi):
            await self.usage_limit(sid, s, lower)
        if signed_out() and not self.key_auth:
            await asyncio.sleep(0.2)
            raise _RpcError(AUTH_REQUIRED, "Authentication required")
        if self.reports_quota and "quota" in lower.split():
            self.set_quota(lower)
        if self.junie and "nomodel" in lower:
            raise _RpcError(-32002, "No models are currently available for submission", {"reason": "model_not_available"})
        ok = True
        words = {word.strip(".,:;!?") for word in lower.split()}
        if words & {"card", "cards"}:
            ok = await self.cards(
                sid, ask="permission" in lower, deferred="deferred" in words, subagent="subagent" in lower
            )
        elif "subagent" in lower and self.cursor:
            ok = await self.cursor_subagents(sid)
        elif "subagent" in lower:
            ok = await self.rfd_subagents(sid, ask="permission" in lower)
        elif "retry" in lower and self.opencode:
            ok = await self.opencode_retry(sid)
        elif "background" in lower and self.opencode:
            ok = await self.opencode_background(sid)
        elif "background" in lower and self.copilot:
            ok = await self.copilot_background(sid)
        elif "background" in lower or "detached" in lower:
            ok = await self.wake_later(sid)
        elif "tool" in lower and self.agy:
            ok = await self.agy_tools(sid)
        elif "tool" in lower:
            ok = await self.tools(sid)
        elif "permission" in lower:
            ok = await self.permission(sid)
        elif "readonly" in lower and self.copilot:
            ok = await self.copilot_readonly(sid)
        elif self.codex and "async question" in lower:
            ok = await self.async_question(sid)
        elif "question" in lower:
            ok = await (self.cursor_question(sid) if self.cursor else self.question(sid))
        elif self.cursor and lower.startswith("implement the plan"):
            ok = await self.cursor_build(sid)
        elif "plan" in lower and self.junie:
            ok = await self.junie_plan(sid)
        elif "plan" in lower:
            ok = await (self.cursor_plan(sid) if self.cursor else self.plan(sid))
        elif "markdown" in lower:
            ok = await self.stream(sid, MARKDOWN, delay=0.01)
        elif "slow" in lower:
            ok = await self.stream(sid, "Working slowly " + "and steadily " * 40 + "— done.", delay=0.15)
        elif "external" in lower:
            ok = await self.stream(sid, "Sure. Watch for a message from your PC next.")
            self.loop.call_later(1.0, lambda: asyncio.ensure_future(self.external_turn(sid)))
        else:
            ok = await self.stream(sid, "Let me think about that.", kind="agent_thought_chunk")
            if ok:
                reply = f"You said: {text}" if text else "You sent no text."
                if images:
                    reply += f" (with {images} image{'s' if images > 1 else ''})"
                ok = await self.stream(sid, reply)
        s["used"] += 2500
        if self.agy:
            # agy reports token counts in the prompt result only.
            return {"stopReason": "end_turn" if ok else "cancelled",
                    "usage": {"inputTokens": s["used"], "outputTokens": 120, "totalTokens": s["used"] + 120}}
        if self.cursor:
            # Cursor reports no usage.
            return {"stopReason": "end_turn" if ok else "cancelled"}
        if self.pi:
            # The Pi bridge reports the context use, then the session cost.
            # It sends no cost for a ChatGPT login: a subscription.
            self.update(sid, {"sessionUpdate": "usage_update", "used": s["used"], "size": 500000})
            if not str(s["model"]).startswith("openai-codex/"):
                self.update(sid, {"sessionUpdate": "usage_update", "used": s["used"], "size": 500000, "cost": {"amount": round(s["used"] / 1e6, 4), "currency": "USD"}})
            return {"stopReason": "end_turn" if ok else "cancelled"}
        if self.copilot or self.junie:
            # Copilot and Junie report the context use, but no cost.
            self.update(sid, {"sessionUpdate": "usage_update", "used": s["used"], "size": 128000})
            return {"stopReason": "end_turn" if ok else "cancelled",
                    "usage": {"inputTokens": s["used"], "outputTokens": 120, "totalTokens": s["used"] + 120}}
        self.update(sid, {"sessionUpdate": "usage_update", "used": s["used"], "size": 200000, "cost": {"amount": round(s["used"] / 1e6, 4), "currency": "USD"}})
        return {"stopReason": "end_turn" if ok else "cancelled"}

    async def usage_limit(self, sid: str, s: dict[str, Any], lower: str) -> None:
        """Refuse the prompt for a usage limit, with the error of the flavor's adapter."""
        words = lower.split()
        if "weeklylimit" in words:
            s["limit_left"], s["limit_type"] = 1, "seven_day"
        elif "usagelimit" in words:
            at = words.index("usagelimit")
            count = words[at + 1] if at + 1 < len(words) else ""
            s["limit_left"] = int(count) if count.isdigit() and int(count) > 0 else 1
            s["limit_type"] = "five_hour"
        if not s.get("limit_left"):
            return
        s["limit_left"] -= 1
        weekly = s["limit_type"] == "seven_day"
        delay = 7 * 86400 if weekly else float(os.environ.get(LIMIT_RESET_ENV) or 5)
        resets_at = int(time.time() + delay)
        reset = datetime.fromtimestamp(resets_at, UTC)
        when = reset.strftime("%H:%M UTC")
        reset_iso = reset.isoformat(timespec="milliseconds").replace("+00:00", "Z")
        await asyncio.sleep(0.2)
        if self.codex:
            reason = f"You've hit your usage limit. Try again at {when}."
            self.update(sid, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": f"{reason}\n\n"}})
            raise _RpcError(
                QUOTA_EXCEEDED,
                reason,
                {
                    "poolId": "codex",
                    "meterId": "secondary" if weekly else "primary",
                    "resetsAt": reset_iso,
                },
            )
        if self.opencode:
            raise _RpcError(
                -32603,
                f"Usage limit reached. It resets at {when}.",
                {"service": "session", "errorName": "provider.quota", "status": 429,
                 "retryAfterMs": max(1, int(delay * 1000))},
            )
        raise _RpcError(
            QUOTA_EXCEEDED,
            f"You've hit your {'weekly' if weekly else 'session'} limit · resets {when}",
            {
                "poolId": "plan",
                "meterId": s["limit_type"],
                "resetsAt": reset_iso,
                "errorKind": "rate_limit",
                "rateLimit": {"status": "rejected", "rateLimitType": s["limit_type"], "resetsAt": resets_at},
            },
        )

    def quota(self) -> dict[str, Any]:
        """The ``quota/status`` snapshot, in the shape of the flavor's adapter."""
        if self.quota_used is None:
            return {"pools": []}
        ids = ("primary", "secondary") if self.codex else ("five_hour", "seven_day")
        labels = ("5h limit", "Weekly limit") if self.codex else ("5-hour limit", "Weekly limit")
        resets = (self.quota_resets_at, self.quota_resets_at + 3 * 86400)
        meters: list[dict[str, Any]] = []
        for meter_id, label, used, window, resets_at in zip(ids, labels, self.quota_used, ("PT5H", "P7D"), resets):
            meter = {
                "meterId": meter_id, "label": label, "usedPercent": used, "window": window,
                "resetsAt": datetime.fromtimestamp(resets_at, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            }
            if used >= 100:
                meter["status"] = "exceeded"
            elif not self.codex:
                meter["status"] = "warning" if used >= 80 else "ok"
            meters.append(meter)
        if self.codex:
            return {"pools": [
                {"poolId": "codex", "state": "available", "meters": meters},
                {"poolId": "credits", "label": "Credits", "state": "exhausted",
                 "meters": [{"meterId": "balance", "remaining": 0, "unit": "credits", "status": "exceeded"}]},
            ]}
        return {"pools": [
            {"poolId": "plan", "label": "Plan usage", "url": "https://claude.ai/settings/usage", "state": "available", "meters": meters},
            {"poolId": "seven_day_opus", "label": "Opus weekly", "state": "available",
             "meters": [{"meterId": "seven_day", "label": "Weekly limit", "usedPercent": 12.4, "window": "P7D", "resetsAt": meters[1]["resetsAt"]}]},
            {"poolId": "extra_usage", "label": "Extra usage", "state": "unavailable", "meters": []},
        ]}

    def set_quota(self, prompt: str) -> None:
        words = prompt.split()
        numbers = [int(w) for w in words[words.index("quota") + 1:] if w.isdigit()]
        if "none" in words:
            self.quota_used = None
        elif numbers:
            weekly = self.quota_used[1] if self.quota_used is not None else 64
            self.quota_used = (numbers[0], numbers[1] if len(numbers) > 1 else weekly)
        self.send({"jsonrpc": "2.0", "method": "quota/status_update", "params": self.quota()})

    def thread_status(self, sid: str, kind: str) -> None:
        status: dict[str, Any] = {"type": kind}
        if kind == "active":
            status["activeFlags"] = []
        self.update(sid, {"sessionUpdate": "session_info_update", "_meta": {"codex": {"threadStatus": status}}})

    async def external_turn(self, sid: str) -> None:
        self.thread_status(sid, "active")
        await asyncio.sleep(0.3)
        await self.stream(sid, "This answer is for a message typed into Codex on the PC.", delay=0.05)
        self.thread_status(sid, "idle")

    def tool_id(self, name: str) -> str:
        self.tool_seq += 1
        return f"{name}-{self.tool_seq}"

    def note_card_server(self, sid: str, params: dict[str, Any]) -> None:
        """The card server that the client lent, if any."""
        if self.opencode:
            # Like OpenCode 2: Code Mode hides the tools of any other server.
            try:
                config = json.loads(os.environ.get("OPENCODE_CONFIG_CONTENT") or "{}")
                servers = config["mcp"]["servers"].items()
            except (ValueError, KeyError, TypeError, AttributeError):
                servers = []
            names = [name for name, server in servers if server.get("codemode") is False]
        else:
            names = [server.get("name") for server in params.get("mcpServers") or [] if isinstance(server, dict)]
        for name in names:
            if isinstance(name, str) and name.startswith(CARD_SERVER_PREFIX):
                self.sessions[sid]["card_server"] = name

    async def cards(self, sid: str, *, ask: bool, deferred: bool, subagent: bool) -> bool:
        server = self.sessions[sid].get("card_server")
        if server is None:
            return await self.stream(sid, "This chat has no card tool.")
        if not await self.stream(sid, "Here is the release check."):
            return False
        if self.copilot:
            await self.copilot_finds_card_tool(sid, server)
        if self.agy and deferred:
            self.agy_reads_card_tool(sid, server)
        for arguments in (CARD_ALL_BLOCKS, CARD_MORE_BLOCKS, CARD_UNKNOWN_BLOCK, CARD_FORM):
            partial = arguments is CARD_FORM
            if self.cursor:
                ok = await self.cursor_card_call(sid, server, arguments)
            elif self.agy:
                ok = await self.agy_card_call(sid, server, arguments, deferred=deferred)
            elif self.copilot:
                ok = await self.copilot_card_call(sid, server, arguments, ask=ask and partial)
            elif self.opencode:
                child = f"ses_child{self.tool_id('c')}" if subagent and arguments is CARD_ALL_BLOCKS else None
                ok = await self.opencode_card_call(sid, server, arguments, ask=ask and partial, child=child)
            elif self.pi:
                ok = await self.pi_card_call(sid, server, arguments)
            elif self.junie:
                ok = await self.junie_card_call(sid, server, arguments, subagent=subagent and arguments is CARD_ALL_BLOCKS)
            else:
                ok = await self.card_call(sid, server, arguments, partial=partial, ask=ask and partial)
            if not ok:
                return False
        return await self.stream(sid, "Pick a planet in the card.")

    @staticmethod
    def card_result(arguments: dict[str, Any]) -> dict[str, Any]:
        """The answer of the tool server's own code."""
        from mobaide.acp.cards.server import handle

        reply = handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                        "params": {"name": "show_card", "arguments": arguments}})
        return (reply or {}).get("result") or {}

    async def allowed(self, sid: str, params: dict[str, Any]) -> bool:
        """Ask for permission; whether the client picked an allow option."""
        result = await self.call("session/request_permission", {"sessionId": sid, **params})
        outcome = (result or {}).get("outcome") or {}
        allow = {option["optionId"] for option in params["options"] if option["kind"].startswith("allow_")}
        return outcome.get("outcome") == "selected" and outcome.get("optionId") in allow

    async def cursor_card_call(self, sid: str, server: str, arguments: dict[str, Any]) -> bool:
        """Cursor names the tool first, then its input, asks for every MCP
        call, and never reports the tool's answer or the user's."""
        tool = self.tool_id("card")
        self.update(sid, {"sessionUpdate": "tool_call", "toolCallId": tool, "title": "MCP: tool", "kind": "other", "status": "pending", "rawInput": {}})
        self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": tool, "title": f"{server}: show_card",
                          "rawInput": {"providerIdentifier": server, "toolName": "show_card", "args": arguments}})
        self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": tool, "status": "in_progress"})
        text = f"```json\n{json.dumps(arguments, indent=2)}\n```"
        await self.allowed(sid, {
            "toolCall": {"toolCallId": tool, "title": f"{server}-show_card: show_card", "kind": "other", "status": "pending",
                         "content": [{"type": "content", "content": {"type": "text", "text": text}}]},
            "options": [{"optionId": "allow-once", "name": "Allow once", "kind": "allow_once"},
                        {"optionId": "allow-always", "name": "Allow always", "kind": "allow_always"},
                        {"optionId": "reject-once", "name": "Reject", "kind": "reject_once"}],
        })
        await asyncio.sleep(0.1)
        self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": tool, "status": "completed", "rawOutput": {"success": True}})
        return not self.stopped(sid)

    def agy_reads_card_tool(self, sid: str, server: str) -> None:
        """What agy does first for a tool that it did not load at the start."""
        path = os.path.join(os.path.expanduser("~"), ".gemini", "antigravity-cli", "mcp", server, "show_card.json")
        self.update(sid, {"sessionUpdate": "tool_call", "toolCallId": self.tool_id("read"), "name": "read_file", "args": {"Path": path},
                          "status": "completed", "kind": "read", "title": f"File {path}", "rawInput": {"Path": path}})

    async def agy_card_call(self, sid: str, server: str, arguments: dict[str, Any], *, deferred: bool) -> bool:
        """agy repeats the name and the input in every update, adds a field
        of its own to the input, checks the input itself, and asks for every
        MCP call. ``deferred``: a tool that agy did not load at the start."""
        tool = self.tool_id("card")
        if deferred:
            raw = {"ServerName": server, "ToolName": "show_card", "Arguments": arguments}
            call = {"toolCallId": tool, "name": "call_mcp_tool", "args": raw, "rawInput": raw, "kind": "execute", "title": "MCP Tool show_card"}
        else:
            name = f"mcp_{server}_show_card"
            raw = {**arguments, "toolSummary": "Show a card"}
            call = {"toolCallId": tool, "name": name, "args": raw, "rawInput": raw, "kind": "other", "title": f"Run {name}"}

        def done(status: str, text: str) -> dict[str, Any]:
            return {**call, "status": status, "rawOutput": text,
                    "content": [{"type": "content", "content": {"type": "text", "text": text}}]}

        result = self.card_result(arguments)
        text = result["content"][0]["text"]
        if result.get("isError"):
            self.update(sid, {"sessionUpdate": "tool_call", **done("failed", f"invalid arguments:\n{text}")})
            return not self.stopped(sid)
        self.update(sid, {"sessionUpdate": "tool_call", **call, "status": "in_progress"})
        self.update(sid, {"sessionUpdate": "tool_call_update", **call, "status": "pending"})
        allowed = await self.allowed(sid, {
            "toolCall": {"sessionUpdate": "tool_call", **call, "status": "pending"},
            "options": [{"optionId": "allow", "name": "Allow", "kind": "allow_once"},
                        {"optionId": "deny", "name": "Deny", "kind": "reject_once"}],
        })
        if allowed:
            self.update(sid, {"sessionUpdate": "tool_call_update", **call, "status": "in_progress"})
            await asyncio.sleep(0.1)
        end = done("completed", text) if allowed else done("failed", "The user denied the call.")
        self.update(sid, {"sessionUpdate": "tool_call_update", **end})
        return not self.stopped(sid)

    async def copilot_finds_card_tool(self, sid: str, server: str) -> None:
        """Copilot loads a tool of a server it does not know with a search."""
        tool = self.tool_id("search")
        self.update(sid, {"sessionUpdate": "tool_call", "toolCallId": tool, "title": "tool_search_tool", "kind": "search",
                          "status": "pending", "rawInput": {"query": "show_card"}})
        await asyncio.sleep(0.1)
        text = f"Loaded 1 matching tool(s) for the next step:\n- {server}-show_card"
        self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": tool, "status": "completed",
                          "content": [{"type": "content", "content": {"type": "text", "text": text}}], "rawOutput": {"content": text}})

    async def copilot_card_call(self, sid: str, server: str, arguments: dict[str, Any], *, ask: bool) -> bool:
        """Copilot names the tool in the title alone, and asks unless the
        process was started with a rule that allows the tool."""
        tool = self.tool_id("card")
        self.update(sid, {"sessionUpdate": "tool_call", "toolCallId": tool, "title": f"{server}-show_card", "kind": "other",
                          "status": "pending", "rawInput": arguments})
        await asyncio.sleep(0.1)
        if ask or f"--allow-tool={server}(show_card)" not in sys.argv:
            allowed = await self.allowed(sid, {
                "toolCall": {"toolCallId": tool, "title": "Show a card", "kind": "other", "status": "pending", "rawInput": arguments},
                "options": [{"optionId": "allow_once", "kind": "allow_once", "name": "Allow once"},
                            {"optionId": "allow_always", "kind": "allow_always", "name": "Always allow"},
                            {"optionId": "reject_once", "kind": "reject_once", "name": "Deny"}],
            })
            if not allowed:
                self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": tool, "status": "failed",
                                  "rawOutput": {"message": "The user rejected this tool call.", "code": "rejected"}})
                return not self.stopped(sid)
        result = self.card_result(arguments)
        text = result["content"][0]["text"]
        if result.get("isError"):
            end: dict[str, Any] = {"status": "failed", "rawOutput": {"message": f"MCP server '{server}': {text}", "code": "failure"}}
        else:
            end = {"status": "completed", "content": [{"type": "content", "content": block} for block in result["content"]],
                   "rawOutput": {"content": text, "detailedContent": text, "contents": result["content"]}}
        self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": tool, **end})
        return not self.stopped(sid)

    async def opencode_card_call(
        self, sid: str, server: str, arguments: dict[str, Any], *, ask: bool, child: str | None
    ) -> bool:
        """OpenCode 2 names the tool first, then sends its input. ``child``:
        the child session that makes the call."""
        name = f"{server}_show_card"
        tool = self.tool_id("card")
        call: dict[str, Any] = {"toolCallId": tool, "title": name, "kind": "other", "locations": []}
        if child is not None:
            call["toolCallId"], call["title"] = f"{child}:{tool}", f"Explore: {name}"
            call["_meta"] = {"opencode/child-session": {"id": child, "parentID": sid, "depth": 1, "title": "Explore"}}

        def report(kind: str, **fields: Any) -> None:
            update = {"sessionUpdate": kind, **call, **fields}
            if child is None:
                self.update(sid, update)
            else:
                self.child_update(sid, child, {"type": "update", "update": update})

        report("tool_call", name=name, status="pending", rawInput={})
        report("tool_call_update", status="in_progress", rawInput=arguments)
        await asyncio.sleep(0.1)
        if ask and not await self.allowed(sid, {
            "toolCall": {**call, "name": name, "status": "pending", "rawInput": arguments},
            "options": [{"optionId": "once", "kind": "allow_once", "name": "Allow once"},
                        {"optionId": "always", "kind": "allow_always", "name": "Always allow"},
                        {"optionId": "reject", "kind": "reject_once", "name": "Reject"}],
        }):
            text = "The user declined this tool call"
            report("tool_call_update", status="failed", rawInput=arguments,
                   content=[{"type": "content", "content": {"type": "text", "text": text}}])
            return not self.stopped(sid)
        result = self.card_result(arguments)
        report("tool_call_update", status="failed" if result.get("isError") else "completed",
               content=[{"type": "content", "content": block} for block in result["content"]])
        return not self.stopped(sid)

    async def pi_card_call(self, sid: str, server: str, arguments: dict[str, Any]) -> bool:
        """The bridge names the tool first, then sends its input. Pi never asks."""
        tool, name = self.tool_id("card"), f"mcp__{server}__show_card"
        self.update(sid, {"sessionUpdate": "tool_call", "toolCallId": tool, "name": name, "title": name, "kind": "other", "status": "pending"})
        self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": tool, "title": name, "rawInput": arguments, "locations": []})
        self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": tool, "status": "in_progress"})
        await asyncio.sleep(0.1)
        result = self.card_result(arguments)
        self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": tool,
                          "status": "failed" if result.get("isError") else "completed",
                          "content": [{"type": "content", "content": block} for block in result["content"]]})
        return not self.stopped(sid)

    async def junie_card_call(self, sid: str, server: str, arguments: dict[str, Any], *, subagent: bool) -> bool:
        """Junie sends the input as JSON text with every update, asks for
        every MCP call, and ends with a short summary, also for a card that
        the tool refused. The call of a ``subagent`` has no mark and no end."""
        def text(value: str) -> list[dict[str, Any]]:
            return [{"type": "content", "content": {"type": "text", "text": value}}]

        owner = {"toolCallId": self.tool_id("subagent"), "title": "Subagent junie-cli-docs", "kind": "think"}
        if subagent:
            self.update(sid, {"sessionUpdate": "tool_call", **owner, "status": "in_progress", "content": [], "locations": []})
        source = text("\n" + json.dumps(arguments, indent=4))
        call = {"toolCallId": self.tool_id("card"), "title": f"{server}/show_card", "_meta": {"is_mcp_tool_call": True}}
        running = {**call, "kind": "other", "status": "in_progress", "content": source, "locations": []}
        self.update(sid, {"sessionUpdate": "tool_call", **running})
        await asyncio.sleep(0.1)
        allowed = await self.allowed(sid, {
            "toolCall": {**call, "status": "pending", "content": source},
            "options": [{"optionId": "Yes", "name": "Yes", "kind": "allow_once"},
                        {"optionId": "No", "name": "No", "kind": "reject_once"},
                        {"optionId": "always-tool", "name": "Always allow (this tool)", "kind": "allow_always"},
                        {"optionId": "always-server", "name": "Always allow (all tools of the server)", "kind": "allow_always"}],
        })
        if allowed:
            self.update(sid, {"sessionUpdate": "tool_call_update", **running})
            await asyncio.sleep(0.1)
        if subagent:
            self.update(sid, {"sessionUpdate": "tool_call_update", **owner, "status": "completed", "content": text("The card is shown.")})
        else:
            end = {"status": "completed", "content": text("Show a card")} if allowed else {"status": "failed", "content": source}
            self.update(sid, {"sessionUpdate": "tool_call_update", **running, **end})
        return not self.stopped(sid)

    async def card_call(self, sid: str, server: str, arguments: dict[str, Any], *, partial: bool, ask: bool) -> bool:
        """One ``show_card`` call of the Claude or the Codex flavor."""
        tool = self.tool_id("card")
        title = f"{server}: show_card"
        name = f"mcp__{server}__show_card"
        first = {"title": arguments["title"]} if partial else arguments

        def raw_input(args: dict[str, Any]) -> dict[str, Any]:
            return {"server": server, "tool": "show_card", "arguments": args} if self.codex else args

        start: dict[str, Any] = {"sessionUpdate": "tool_call", "toolCallId": tool, "title": title,
                                 "kind": "execute" if self.codex else "other", "status": "pending",
                                 "rawInput": raw_input(first)}
        if not self.codex:
            start.update({"name": name, "_meta": {"claudeCode": {"toolName": name}}})
        self.update(sid, start)
        await asyncio.sleep(0.1)
        if partial:
            self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": tool, "rawInput": raw_input(arguments)})
            await asyncio.sleep(0.1)
        if ask and not await self.ask_card(sid, tool, title, name, server, arguments):
            self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": tool, "status": "failed",
                              "rawOutput": "The user refused the card"})
            return not self.stopped(sid)
        self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": tool, "status": "in_progress"})
        result = self.card_result(arguments)
        status = "failed" if result.get("isError") else "completed"
        if self.codex:
            done: dict[str, Any] = {"rawOutput": {"result": result}}
        else:
            done = {"content": [{"type": "content", "content": block} for block in result.get("content") or []]}
        self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": tool, "status": status, **done})
        return not self.stopped(sid)

    async def ask_card(self, sid: str, tool: str, title: str, name: str, server: str, arguments: dict[str, Any]) -> bool:
        """Ask to run a card call, as each adapter asks for an MCP tool."""
        if self.codex:
            params: dict[str, Any] = {
                "toolCall": {"toolCallId": tool, "kind": "execute", "status": "pending"},
                "_meta": {"is_mcp_tool_approval": True},
                "options": [{"optionId": "approve_once", "name": "Allow", "kind": "allow_once"},
                            {"optionId": "cancel", "name": "Cancel", "kind": "reject_once"}],
            }
        else:
            params = {
                "toolCall": {"toolCallId": tool, "title": title, "kind": "other", "rawInput": arguments,
                             "_meta": {"claudeCode": {"toolName": name, "mcpServer": {"name": server, "source": "dynamic"}}}},
                "options": [{"optionId": "allow", "name": "Allow once", "kind": "allow_once"},
                            {"optionId": "reject", "name": "Reject", "kind": "reject_once"}],
            }
        return await self.allowed(sid, params)

    async def tools(self, sid: str) -> bool:
        read, edit, run, search = (self.tool_id(n) for n in ("read", "edit", "exec", "search"))
        cwd = self.sessions[sid]["cwd"]
        path = os.path.join(cwd, "app.py")
        await self.stream(sid, "I'll look at the code first.")
        self.update(sid, {"sessionUpdate": "tool_call", "toolCallId": read, "title": "Read app.py", "kind": "read", "status": "in_progress",
                          "rawInput": {"file_path": path}, "locations": [{"path": path}]})
        await asyncio.sleep(0.4)
        self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": read, "status": "completed",
                          "content": [{"type": "content", "content": {"type": "text", "text": "```python\ndef main():\n    print('hi')\n```"}}]})
        self.update(sid, {"sessionUpdate": "tool_call", "toolCallId": edit, "title": "Edit app.py", "kind": "edit", "status": "pending",
                          "rawInput": {"file_path": path}, "locations": [{"path": path, "line": 2}]})
        await asyncio.sleep(0.3)
        self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": edit, "status": "completed",
                          "content": [{"type": "diff", "path": path, "oldText": "def main():\n    print('hi')\n", "newText": "def main() -> None:\n    print('hello, world')\n    return None\n"}]})
        if self.cursor:
            # Cursor names the tool first, then its input, and sends the
            # output once, as ``rawOutput``. It builds the texts of a new
            # file from a diff and keeps the diff's two file lines in them.
            self.update(sid, {"sessionUpdate": "tool_call", "toolCallId": run, "title": "Terminal", "kind": "execute", "status": "pending", "rawInput": {}})
            self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": run, "title": "`pytest -q`", "rawInput": {"command": "pytest -q"}})
            self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": run, "status": "in_progress"})
            await asyncio.sleep(0.6)
            if self.stopped(sid):
                return False
            self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": run, "status": "completed",
                              "rawOutput": {"exitCode": 0, "stdout": "....\n4 passed in 0.12s\n", "stderr": ""}})
            notes = os.path.join(cwd, "notes.txt")
            create = self.tool_id("edit")
            self.update(sid, {"sessionUpdate": "tool_call", "toolCallId": create, "title": "Edit File", "kind": "edit", "status": "pending", "rawInput": {}})
            self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": create, "title": f"Edit `{notes}`",
                              "rawInput": {"path": notes}, "locations": [{"path": notes}]})
            self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": create, "status": "completed",
                              "content": [{"type": "diff", "path": notes, "oldText": "-- /dev/null", "newText": f"++ b/{notes}\nThe tests pass."}]})
        elif self.junie:
            # Junie shows a shortened copy of the output in ``content`` and
            # sends the whole output, then the exit code, as ``rawOutput``.
            self.update(sid, {"sessionUpdate": "tool_call", "toolCallId": run, "title": "pytest -q", "kind": "execute", "status": "in_progress",
                              "content": [], "locations": [], "rawInput": {"command": "pytest -q", "cwd": cwd}})
            output = ""
            for chunk in ("============ test session starts ============\n", "collected 4 items\n\n", "tests/test_app.py ....\n", "4 passed in 0.12s"):
                await asyncio.sleep(0.25)
                output += chunk
                short = output if output.count("\n") < 2 else output.split("\n", 1)[0] + "\n...\n" + output.rsplit("\n", 1)[-1]
                self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": run, "status": "in_progress",
                                  "content": [{"type": "content", "content": {"type": "text", "text": short}}],
                                  "rawInput": {"command": "pytest -q", "cwd": cwd}, "rawOutput": {"output": output}})
            if self.stopped(sid):
                return False
            self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": run, "status": "completed",
                              "content": [{"type": "content", "content": {"type": "text", "text": short}}],
                              "rawInput": {"command": "pytest -q", "cwd": cwd}, "rawOutput": {"output": output, "exitCode": 0}})
        elif self.copilot:
            # Copilot keeps the tool ``pending`` while the command runs and
            # sends the whole output so far in each update.
            self.update(sid, {"sessionUpdate": "tool_call", "toolCallId": run, "title": "Run the tests", "kind": "execute", "status": "pending",
                              "rawInput": {"command": "pytest -q", "description": "Run the tests", "mode": "sync", "initial_wait": 30}})
            output = ""
            for chunk in ("....\n", "4 passed in 0.12s\n"):
                await asyncio.sleep(0.3)
                output += chunk
                self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": run,
                                  "content": [{"type": "content", "content": {"type": "text", "text": output}}]})
            if self.stopped(sid):
                return False
            done = output + "<shellId: 0 completed with exit code 0>"
            self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": run, "status": "completed",
                              "content": [{"type": "content", "content": {"type": "text", "text": done}}],
                              "rawOutput": {"content": done, "contents": [{"type": "shell_exit", "shellId": "0", "exitCode": 0, "cwd": cwd}]}})
        elif self.pi:
            # The Pi bridge sends the whole output so far as terminal ``_meta``.
            self.update(sid, {"sessionUpdate": "tool_call", "toolCallId": run, "title": "pytest -q", "kind": "execute", "status": "in_progress",
                              "rawInput": {"command": "pytest -q", "timeout": 120}})
            output = ""
            for chunk in ("....\n", "4 passed in 0.12s\n"):
                await asyncio.sleep(0.3)
                output += chunk
                self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": run,
                                  "_meta": {"terminal_output": {"data": output}}})
            if self.stopped(sid):
                return False
            self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": run, "status": "completed",
                              "_meta": {"terminal_output": {"data": output}, "terminal_exit": {"exit_code": 0}}})
        elif self.codex:
            self.update(sid, {"sessionUpdate": "tool_call", "toolCallId": run, "title": "pytest -q", "kind": "execute", "status": "in_progress",
                              "rawInput": {"command": "pytest -q", "cwd": cwd}, "content": [{"type": "terminal", "terminalId": run}]})
            for chunk in ("============ test session starts ============\n", "collected 4 items\n\n", "tests/test_app.py \x1b[32m....\x1b[0m"):
                await asyncio.sleep(0.25)
                self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": run,
                                  "_meta": {"terminal_output_delta": {"terminal_id": run, "data": chunk}}})
            await asyncio.sleep(0.3)
            if self.stopped(sid):
                return False
            self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": run, "status": "completed",
                              "_meta": {"terminal_output_delta": {"terminal_id": run, "data": "\n\n4 passed in 0.12s\n"},
                                        "terminal_exit": {"terminal_id": run, "exit_code": 0, "signal": None}}})
        else:
            self.update(sid, {"sessionUpdate": "tool_call", "toolCallId": run, "title": "pytest -q", "kind": "execute", "status": "in_progress",
                              "rawInput": {"command": "pytest -q", "description": "Run the tests"}})
            await asyncio.sleep(0.6)
            if self.stopped(sid):
                return False
            self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": run, "status": "completed",
                              "content": [{"type": "content", "content": {"type": "text", "text": "```console\n....\n4 passed in 0.12s\n```"}}]})
        self.update(sid, {"sessionUpdate": "tool_call", "toolCallId": search, "title": "Search for TODO", "kind": "search", "status": "failed",
                          "rawInput": {"pattern": "TODO"}, "rawOutput": "rg: permission denied: secrets/"})
        return await self.stream(sid, "Done: I updated `main()` and the tests pass.")

    async def agy_call(self, sid: str, tool: str, name: str, kind: str, title: str, args: dict[str, Any],
                       *, locations: list[dict[str, Any]] | None = None, ask: bool = False,
                       content: list[dict[str, Any]] | None = None, output: str | None = None,
                       exit_code: int = 0) -> bool:
        """One tool call the way agy reports it: ``tool_call`` in progress,
        ``pending`` while it asks, then ``completed`` with its content."""
        base = {"toolCallId": tool, "name": name, "args": args, "kind": kind, "title": title, "rawInput": args}
        if locations:
            base["locations"] = locations
        self.update(sid, {"sessionUpdate": "tool_call", **base, "status": "in_progress"})
        if ask:
            self.update(sid, {"sessionUpdate": "tool_call_update", **base, "status": "pending"})
            result = await self.call("session/request_permission", {
                "sessionId": sid,
                "toolCall": {"sessionUpdate": "tool_call", **base, "status": "pending", **({"content": content} if content else {})},
                "options": [
                    {"optionId": "allow", "name": "Allow", "kind": "allow_once"},
                    {"optionId": "deny", "name": "Deny", "kind": "reject_once"},
                ],
            })
            outcome = (result or {}).get("outcome") or {}
            if outcome.get("outcome") != "selected" or outcome.get("optionId") != "allow":
                self.update(sid, {"sessionUpdate": "tool_call_update", **base, "status": "failed"})
                return False
            self.update(sid, {"sessionUpdate": "tool_call_update", **base, "status": "in_progress"})
        await asyncio.sleep(0.3)
        done: dict[str, Any] = {"sessionUpdate": "tool_call_update", **base, "status": "completed", "rawOutput": {}}
        if output is not None:
            body = f"Command exited with code {exit_code}.\n\n" + (
                f"Command output:\n{output}" if output else "No output from the command."
            )
            done["content"] = [{"type": "content", "content": {"type": "text", "text": body}}]
            done["rawOutput"] = {"output": body, "exit_code": exit_code}
        elif content:
            done["content"] = content
        self.update(sid, done)
        return True

    async def agy_tools(self, sid: str) -> bool:
        cwd = self.sessions[sid]["cwd"]
        path = os.path.join(cwd, "app.py")
        await self.stream(sid, "I'll look at the code first.")
        await self.agy_call(sid, self.tool_id("read"), "read_file", "read", "File app.py", {"Path": path},
                            locations=[{"path": path}])
        diff = [{"type": "diff", "path": path, "oldText": "def main():\n    print('hi')\n",
                 "newText": "def main() -> None:\n    print('hello, world')\n"}]
        if not await self.agy_call(sid, self.tool_id("edit"), "edit_file", "edit", "File app.py",
                                   {"Path": path, "ReplacementContent": "..."}, locations=[{"path": path}],
                                   ask=True, content=diff):
            return await self.stream(sid, "OK, I left the file as it was.")
        if self.stopped(sid):
            return False
        if not await self.agy_call(sid, self.tool_id("exec"), "run_command", "execute", "pytest -q",
                                   {"CommandLine": "pytest -q", "WaitMsBeforeAsync": 5000, "toolSummary": "Run the tests"},
                                   ask=True, output="....\r\n4 passed in 0.12s\r\n"):
            return await self.stream(sid, "OK, I did not run the tests.")
        await self.agy_call(sid, self.tool_id("exec"), "run_command", "execute", "git diff --quiet",
                            {"CommandLine": "git diff --quiet", "toolSummary": "Check for changes"},
                            output="", exit_code=1)
        return await self.stream(sid, "Done: I updated `main()` and the tests pass.")

    async def permission(self, sid: str) -> bool:
        await self.stream(sid, "I need to run a command that changes files.")
        tool = self.tool_id("perm")
        self.update(sid, {"sessionUpdate": "tool_call", "toolCallId": tool, "title": "rm -rf build/", "kind": "execute", "status": "pending",
                          "rawInput": {"command": "rm -rf build/", "description": "Delete the build folder"}})
        options = (
            # Junie answers only yes or no.
            [{"optionId": "Yes", "name": "Yes", "kind": "allow_once"},
             {"optionId": "No", "name": "No", "kind": "reject_once"}]
            if self.junie
            else [
                {"optionId": "allow", "name": "Allow once", "kind": "allow_once"},
                {"optionId": "always", "name": "Always allow rm in this project", "kind": "allow_always"},
                {"optionId": "reject", "name": "Reject", "kind": "reject_once"},
            ]
        )
        result = await self.call("session/request_permission", {
            "sessionId": sid,
            "toolCall": {"toolCallId": tool, "title": "rm -rf build/", "kind": "execute"},
            "options": options,
        })
        outcome = (result or {}).get("outcome") or {}
        if outcome.get("outcome") != "selected" or outcome.get("optionId") in ("reject", "No"):
            self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": tool, "status": "failed", "rawOutput": "The user rejected the command"})
            if self.stopped(sid):
                return False
            return await self.stream(sid, "OK, I won't delete it.")
        self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": tool, "status": "in_progress"})
        await asyncio.sleep(0.3)
        self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": tool, "status": "completed",
                          "content": [{"type": "content", "content": {"type": "text", "text": "```console\nremoved build/\n```"}}]})
        return await self.stream(sid, "The build folder is gone.")

    async def copilot_readonly(self, sid: str) -> bool:
        """A shell command that Copilot's own classifier marks as read-only."""
        meta = self.client_meta.get("github.com/copilot")
        approved = isinstance(meta, dict) and meta.get("approveReadOnlyShellCommands") is True
        tool = self.tool_id("exec")
        call = {"toolCallId": tool, "title": "git status", "kind": "execute", "status": "pending"}
        self.update(sid, {"sessionUpdate": "tool_call", **call,
                          "rawInput": {"command": "git status", "description": "Show the changes", "mode": "sync", "initial_wait": 30}})
        if not approved and self.sessions[sid]["allow_all"] != "on":
            result = await self.call("session/request_permission", {
                "sessionId": sid,
                "toolCall": {**call, "rawInput": {"command": "git status", "commands": ["git status"]}},
                "options": [
                    {"optionId": "allow_once", "kind": "allow_once", "name": "Allow once"},
                    {"optionId": "reject_once", "kind": "reject_once", "name": "Deny"},
                ],
                "_meta": {"github.com/copilot": {"readOnly": True}},
            })
            outcome = (result or {}).get("outcome") or {}
            if outcome.get("outcome") != "selected" or outcome.get("optionId") != "allow_once":
                self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": tool, "status": "failed"})
                return False if self.stopped(sid) else await self.stream(sid, "OK, I did not run it.")
        self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": tool, "status": "completed",
                          "content": [{"type": "content", "content": {"type": "text", "text": "nothing to commit, working tree clean\n<shellId: 0 completed with exit code 0>"}}]})
        return await self.stream(sid, "The working tree is clean.")

    async def question(self, sid: str) -> bool:
        result = await self.call("elicitation/create", {
            "sessionId": sid,
            "mode": "form",
            "message": "How should I set up the project?",
            "requestedSchema": {
                "type": "object",
                "properties": {
                    "framework": {"type": "string", "title": "Framework", "oneOf": [
                        {"const": "react", "title": "React", "description": "Component UI"},
                        {"const": "vue", "title": "Vue"},
                    ]},
                    "extras": {"type": "array", "title": "Extras", "items": {"anyOf": [
                        {"const": "lint", "title": "Linting"},
                        {"const": "tests", "title": "Tests"},
                    ]}},
                    "name": {"type": "string", "title": "Project name", "description": "Lowercase, no spaces"},
                    "strict": {"type": "boolean", "title": "Strict mode", "default": True},
                },
                "required": ["framework"],
            },
        })
        action = (result or {}).get("action")
        if action != "accept":
            return await self.stream(sid, f"No problem — you chose to {action or 'skip'} the question.")
        content = (result or {}).get("content") or {}
        return await self.stream(sid, f"Got it: {json.dumps(content, sort_keys=True)}")

    async def async_question(self, sid: str) -> bool:
        ok = await self.stream(sid, "Which environment should I deploy to? Staging or Production.")
        if not ok:
            return False
        req_id = self.next_id + 1
        answer = asyncio.ensure_future(self.call("elicitation/create", {
            "sessionId": sid,
            "mode": "form",
            "message": "Codex keeps working while you answer. An answer sent after it finishes is not delivered.",
            "requestedSchema": {
                "type": "object",
                "properties": {
                    "question_0": {"type": "string", "title": "Which environment?", "oneOf": [
                        {"const": "Staging", "title": "Staging"},
                        {"const": "Production", "title": "Production"},
                        {"const": "None of the above", "title": "None of the above",
                         "description": "Provide a different answer in the note field."},
                    ], "_meta": {"codex": {"isOther": True, "isSecret": False}}},
                    "question_0_note": {"type": "string", "title": "Additional answer or note",
                                        "_meta": {"codex": {"questionId": "question_0", "role": "user_note",
                                                            "isSecret": False}}},
                },
            },
            "_meta": {"codex": {"delivery": "async"}},
        }))
        deadline = self.loop.time() + ASYNC_QUESTION_WORK
        while not answer.done() and self.loop.time() < deadline:
            if not await self.stream(sid, "Working… ", delay=0.05):
                break
        if not answer.done():
            # As codex-acp: the turn that asked ends, so its form is withdrawn.
            self.send({"jsonrpc": "2.0", "method": "$/cancel_request", "params": {"requestId": req_id}})
            if self.stopped(sid):
                return False
            return await self.stream(sid, "No answer came, so I used Staging.")
        result = answer.result() or {}
        if result.get("action") != "accept":
            return await self.stream(sid, "No answer, so I used Staging.")
        content = result.get("content") or {}
        return await self.stream(sid, f"Using your answer: {json.dumps(content, sort_keys=True)}")

    async def cursor_question(self, sid: str) -> bool:
        result = await self.call("cursor/ask_question", {
            "toolCallId": self.tool_id("ask"),
            "title": "How should I set up the project?",
            "questions": [
                {"id": "framework", "prompt": "Which framework?", "allowMultiple": False,
                 "options": [{"id": "react", "label": "React"}, {"id": "vue", "label": "Vue"}]},
                {"id": "extras", "prompt": "Which extras?", "allowMultiple": True,
                 "options": [{"id": "lint", "label": "Linting"}, {"id": "tests", "label": "Tests"}]},
            ],
        })
        outcome = (result or {}).get("outcome") or {}
        if outcome.get("outcome") != "answered":
            return await self.stream(sid, f"No problem — the questions were {outcome.get('outcome') or 'skipped'}.")
        answers = {a["questionId"]: a["selectedOptionIds"] for a in outcome.get("answers") or []}
        return await self.stream(sid, f"Got it: {json.dumps(answers, sort_keys=True)}")

    async def cursor_plan(self, sid: str) -> bool:
        steps = ["Read the code", "Write the fix", "Run the tests"]
        todos = [{"id": f"step-{i}", "content": step, "status": "pending"} for i, step in enumerate(steps)]
        tool = self.tool_id("plan")
        self.update(sid, {"sessionUpdate": "tool_call", "toolCallId": tool, "title": "Create Plan: Fix the login", "kind": "other", "status": "pending",
                          "rawInput": {"_toolName": "createPlan", "name": "Fix the login"}})
        self.update(sid, {"sessionUpdate": "plan", "entries": [{"content": t["content"], "priority": "medium", "status": "pending"} for t in todos]})
        result = await self.call("cursor/create_plan", {
            "toolCallId": tool,
            "name": "Fix the login",
            "overview": "The login handler fails for a user without a profile.",
            "plan": "## Steps\n\n1. Read the code\n2. Write the fix\n3. Run the tests\n",
            "todos": todos,
        })
        outcome = (result or {}).get("outcome") or {}
        accepted = outcome.get("outcome") == "accepted"
        self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": tool, "status": "completed" if accepted else "failed"})
        if not accepted:
            return await self.stream(sid, "OK, I dropped the plan.")
        if self.sessions[sid]["mode"] == "plan":
            # Like Cursor in Plan mode: it stores the accepted plan and stops.
            self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": tool, "status": "completed",
                              "content": [{"type": "content", "content": {"type": "text", "text": "Plan saved to file:///fake/plans/fix-the-login.plan.md"}}]})
            return True
        return await self.cursor_build(sid)

    async def cursor_build(self, sid: str) -> bool:
        """The work of the accepted plan, with its tasks reported one by one."""
        steps = ["Read the code", "Write the fix", "Run the tests"]
        for done in range(len(steps) + 1):
            if self.stopped(sid):
                return False
            changed = [
                {"id": f"step-{i}", "content": steps[i], "status": "completed" if i < done else "in_progress"}
                for i in (done - 1, done)
                if 0 <= i < len(steps)
            ]
            await self.call("cursor/update_todos", {"toolCallId": self.tool_id("todos"), "todos": changed, "merge": True})
            await asyncio.sleep(0.5)
        return await self.stream(sid, "All three steps are done.")

    async def junie_plan(self, sid: str) -> bool:
        """Like Junie: the plan as a message, then "Implement this plan?";
        on yes the mode goes back to Default and the work runs in this turn."""
        s = self.sessions[sid]
        text = (
            "**Requirements**\n\n- Fix the login null check.\n\n**Delivery Steps**\n\n"
            "**Step 1: Read the code**\n\nFind the handler.\n\n**Step 2: Write the fix**\n\n"
            "Check for a missing user.\n\n"
        )
        if not await self.stream(sid, text, delay=0.01):
            return False
        review = "junie-plan-review:" + str(uuid.uuid4())
        result = await self.call("session/request_permission", {
            "sessionId": sid,
            "toolCall": {"toolCallId": review, "title": "Implement this plan?", "kind": "other", "status": "pending",
                         "rawInput": {"plan": text.strip(), "planFilePath": os.path.join(s["cwd"], ".junie", "plans", "fix-login.md")}},
            "options": [
                {"optionId": "implement", "name": "Confirm and implement", "kind": "allow_once"},
                {"optionId": "spawn-agentic-team", "name": "Spawn agentic team", "kind": "allow_once"},
                {"optionId": "revise", "name": "Not yet — I'll revise it", "kind": "reject_once"},
                {"optionId": "stop", "name": "Save the plan and stop", "kind": "reject_once"},
            ],
        })
        outcome = (result or {}).get("outcome") or {}
        self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": review, "status": "completed"})
        if outcome.get("outcome") != "selected" or outcome.get("optionId") not in ("implement", "spawn-agentic-team"):
            return not self.stopped(sid)
        s["mode"] = "default"
        self.update(sid, {"sessionUpdate": "config_option_update", "configOptions": self.config(sid)})
        steps = ["Read the code", "Write the fix"]
        for done in range(len(steps) + 1):
            if self.stopped(sid):
                return False
            entries = [
                {"content": step, "priority": "low",
                 "status": "completed" if i < done else ("in_progress" if i == done else "pending")}
                for i, step in enumerate(steps)
            ]
            self.update(sid, {"sessionUpdate": "plan", "entries": entries})
            await asyncio.sleep(0.4)
        ok = await self.stream(sid, "The login handler now checks for a missing user.")
        # Like Junie: a last update for a plan review id that no tool call announced.
        self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": "junie-plan-review:" + str(uuid.uuid4()),
                          "kind": "other", "status": "completed", "rawInput": {"planFilePath": ""}})
        return ok

    async def plan(self, sid: str) -> bool:
        steps = ["Read the code", "Write the fix", "Run the tests"]
        for done in range(len(steps) + 1):
            if self.stopped(sid):
                return False
            entries = [
                {"content": step, "priority": "high" if i == 0 else "medium",
                 "status": "completed" if i < done else ("in_progress" if i == done else "pending")}
                for i, step in enumerate(steps)
            ]
            self.update(sid, {"sessionUpdate": "plan", "entries": entries})
            await asyncio.sleep(0.5)
        return await self.stream(sid, "All three steps are done.")


class _RpcError(Exception):
    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


def fake_login(flavor: str, device: bool, host_question: bool = False) -> int:
    """A login command shaped like the real ones: a sign-in page, then a
    pasted code (or, with ``device``, a one-time code to enter there).
    ``host_question`` asks a question before the page, as the real
    ``pi auth login github-copilot`` does."""
    url = f"https://example.com/{flavor}/sign-in?state=fake"
    if host_question:
        sys.stdout.write("GitHub Enterprise URL/domain (blank for github.com) (company.ghe.com): ")
        sys.stdout.flush()
        if sys.stdin.readline() != "\n":
            print("Failed to log in to GitHub Copilot: Invalid GitHub Enterprise URL/domain", flush=True)
            return 1
    if device and flavor == "cursor":
        # The real ``cursor-agent login`` prints these lines and waits.
        print("Starting login process...\nAuthenticating with Cursor...\nWaiting for browser authentication...")
        print(f"Open a browser and navigate to this link: {url}")
        print("Press q to show a QR code to log in from another device.", flush=True)
        time.sleep(3)
    elif device and flavor == "pi":
        # The real ``pi auth login openai-codex --no-browser`` prints this.
        print("Select OpenAI Codex login method: Device code login (headless)", flush=True)
        print(f"Open {url} and enter code: FAKE-12345\nWaiting for authentication...", flush=True)
        time.sleep(3)
    elif device and flavor == "copilot":
        # The real ``copilot login --device-code`` prints one line.
        print(f"To authenticate, visit {url} and enter code FAKE-1234\nWaiting for authorization...", flush=True)
        time.sleep(3)
    elif device:
        print("Follow these steps to sign in:\n")
        print(f"1. Open this link in your browser and sign in\n   {url}\n")
        print("2. Enter this one-time code (expires in 15 minutes)\n   FAKE-12345\n", flush=True)
        time.sleep(3)
    else:
        # The real Claude login prints its address as an OSC 8 hyperlink.
        print(f"If the browser didn't open, visit: \x1b]8;;{url}\x07{url}\x1b]8;;\x07", flush=True)
        while True:
            sys.stdout.write("Paste code here if prompted > ")
            sys.stdout.flush()
            line = sys.stdin.readline()
            if not line:
                return 1
            code = line.strip()
            if code == "bad":
                print("Invalid code. Check the code and try again.", flush=True)
                continue
            if code == "fail":
                print("Login failed: the sign-in server refused the code.", flush=True)
                return 1
            if code:
                break
    marker = os.environ.get(SIGNED_OUT_ENV)
    if marker:
        try:
            os.remove(marker)
        except FileNotFoundError:
            pass
    print("Login successful.", flush=True)
    return 0


def main() -> None:
    flavor = "claude"
    if "--flavor" in sys.argv[1:-1]:
        flavor = sys.argv[sys.argv.index("--flavor") + 1]
    if sys.argv[1:2] == ["login"]:
        sys.exit(fake_login(flavor, "--device" in sys.argv[2:], "--host-question" in sys.argv[2:]))
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    agent = FakeAgent(loop, flavor)
    inbox: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

    def reader() -> None:
        for raw in sys.stdin.buffer:
            line = raw.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            loop.call_soon_threadsafe(inbox.put_nowait, msg)
        loop.call_soon_threadsafe(inbox.put_nowait, None)

    threading.Thread(target=reader, daemon=True).start()

    async def run() -> None:
        tasks: set[asyncio.Task[None]] = set()
        while True:
            msg = await inbox.get()
            if msg is None:
                break
            task = asyncio.ensure_future(agent.handle(msg))
            tasks.add(task)
            task.add_done_callback(tasks.discard)

    loop.run_until_complete(run())


if __name__ == "__main__":
    main()
