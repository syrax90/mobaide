"""Stored chat sessions: the ``ChatCatalog`` lister (against the fake ACP
agent and tiny scripted ones, including an Antigravity-like agent that lists
every folder at once), the shared ``wire`` helpers, and the direct REST
surface in test mode (``GET /api/chat/{kind}/sessions``, chat create and
resume, ``capabilities.chat``)."""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobaide.acp import agents as agents_mod
from mobaide.acp import catalog as catalog_mod
from mobaide.acp.agents import ChatAgentUnavailableError, ChatLaunchPlan, fake_agent_argv
from mobaide.acp.catalog import (
    OPEN_ELSEWHERE_DETAIL,
    OPEN_IN_MOBAIDE_DETAIL,
    ChatCatalog,
    ChatCatalogError,
)
from mobaide.acp.wire import (
    chat_request_error,
    delete_chat_session,
    list_chat_sessions,
    match_chat_session_route,
    match_chat_sessions_route,
)
from mobaide.agent.app import create_app
from mobaide.agent.install_paths import state_prefix
from mobaide.agent.sessions.models import ChatStoredSessionsResponse
from mobaide.core.models import SessionKind
from tests.conftest import TEST_PASSWORD, TEST_USERNAME

pytestmark = pytest.mark.timeout(60)

# Resolved from this file, never the CWD.
_CHAT_FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "tests"
    / "protocol_fixtures"
    / "dto"
    / "agent"
    / "ChatStoredSessionsResponse.json"
)

# Answers ``initialize`` and ``session/list`` only. MINI_AGENT_MODE=nolist
# drops the list capability; =badcursor rejects every list call.
MINI_AGENT = r"""
import json, os, sys
mode = os.environ.get("MINI_AGENT_MODE", "")
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg or "method" not in msg:
        continue
    if msg["method"] == "initialize":
        caps = {"loadSession": True}
        if mode != "nolist":
            caps["sessionCapabilities"] = {"list": {}}
        reply = {"result": {"protocolVersion": 1, "agentCapabilities": caps}}
    elif mode == "badcursor":
        reply = {"error": {"code": -32602, "message": "Invalid cursor"}}
    else:
        first = not msg["params"].get("cursor")
        reply = {"result": {
            "sessions": [
                {"sessionId": "s1", "cwd": "/p", "title": "  Many\n  words ", "updatedAt": "2026-11-07T10:00:00Z"},
                {"sessionId": "", "cwd": "/p"},
                {"sessionId": "s2"},
                "junk",
            ],
            "nextCursor": "page-2" if first else "",
        }}
    reply.update({"jsonrpc": "2.0", "id": msg["id"]})
    sys.stdout.write(json.dumps(reply) + "\n")
    sys.stdout.flush()
"""


class StubSpec:
    kind = "claude"
    display_name = "Stub Agent"

    def __init__(
        self,
        argv: list[str],
        *,
        env: dict[str, str] | None = None,
        unavailable: bool = False,
        supports_resume: bool = True,
    ) -> None:
        self.argv = argv
        self.env = env or {}
        self.unavailable = unavailable
        self.supports_resume = supports_resume
        self.plans = 0

    def available(self) -> bool:
        return not self.unavailable

    async def catalog_plan(self) -> ChatLaunchPlan:
        self.plans += 1
        if self.unavailable:
            raise ChatAgentUnavailableError("claude", "Install Node.js")
        return ChatLaunchPlan(argv=self.argv, env={**os.environ, **self.env}, cwd=os.getcwd())


def _mini(mode: str = "") -> StubSpec:
    return StubSpec([sys.executable, "-c", MINI_AGENT], env={"MINI_AGENT_MODE": mode})


# Like ``cursor-agent acp``: reads its login once, when it starts. Signed out
# (the file named by SIGNED_OUT_FILE exists at that moment), it refuses every
# ``session/list`` with ACP's "authentication required" error.
LOGIN_AT_START_AGENT = r"""
import json, os, sys
signed_out = os.path.exists(os.environ["SIGNED_OUT_FILE"])
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg or "method" not in msg:
        continue
    if msg["method"] == "initialize":
        caps = {"loadSession": True, "sessionCapabilities": {"list": {}}}
        reply = {"result": {"protocolVersion": 1, "agentCapabilities": caps}}
    elif signed_out:
        reply = {"error": {"code": -32000, "message": "Authentication required"}}
    else:
        reply = {"result": {"sessions": [{"sessionId": "s1", "cwd": "/p"}]}}
    reply.update({"jsonrpc": "2.0", "id": msg["id"]})
    sys.stdout.write(json.dumps(reply) + "\n")
    sys.stdout.flush()
"""


# Like ``agy acp``: ``session/list`` answers the rows in AGENT_ROWS (JSON)
# whatever ``cwd`` it is given, in the order given. AGENT_RESULT (JSON), when
# set, is the whole answer instead.
ALL_FOLDERS_AGENT = r"""
import json, os, sys
rows = json.loads(os.environ["AGENT_ROWS"])
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg or "method" not in msg:
        continue
    if msg["method"] == "initialize":
        caps = {"loadSession": True, "sessionCapabilities": {"list": {}}}
        reply = {"result": {"protocolVersion": 1, "agentCapabilities": caps}}
    elif "AGENT_RESULT" in os.environ:
        reply = {"result": json.loads(os.environ["AGENT_RESULT"])}
    else:
        reply = {"result": {"sessions": rows}}
    reply.update({"jsonrpc": "2.0", "id": msg["id"]})
    sys.stdout.write(json.dumps(reply) + "\n")
    sys.stdout.flush()
"""


# A paging agent: ``session/list`` answers AGENT_PAGES[cursor] (JSON, the
# first page under the empty cursor).
PAGED_AGENT = r"""
import json, os, sys
pages = json.loads(os.environ["AGENT_PAGES"])
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg or "method" not in msg:
        continue
    if msg["method"] == "initialize":
        caps = {"loadSession": True, "sessionCapabilities": {"list": {}}}
        reply = {"result": {"protocolVersion": 1, "agentCapabilities": caps}}
    else:
        reply = {"result": pages[(msg.get("params") or {}).get("cursor") or ""]}
    reply.update({"jsonrpc": "2.0", "id": msg["id"]})
    sys.stdout.write(json.dumps(reply) + "\n")
    sys.stdout.flush()
"""


class FakePresence:
    """The conversations another app on the PC has open."""

    def __init__(self, *open_ids: str) -> None:
        self.open_ids = set(open_ids)

    def open_elsewhere(self, session_id: str) -> bool:
        return session_id in self.open_ids


class AllFoldersSpec(StubSpec):
    kind = "antigravity"
    display_name = "Antigravity"
    lists_all_folders = True

    def __init__(self, rows: list[object], presence: FakePresence | None = None) -> None:
        super().__init__(
            [sys.executable, "-c", ALL_FOLDERS_AGENT], env={"AGENT_ROWS": json.dumps(rows)}
        )
        self.presence = presence


@pytest.fixture
async def make_catalog():
    catalogs: list[ChatCatalog] = []

    def make(spec: StubSpec, kind: str = "claude") -> ChatCatalog:
        catalog = ChatCatalog({kind: spec})
        catalogs.append(catalog)
        return catalog

    yield make
    for catalog in catalogs:
        await catalog.close()


class TestChatCatalog:
    async def test_lists_the_stored_sessions_of_a_folder(self, make_catalog, tmp_path):
        catalog = make_catalog(StubSpec(fake_agent_argv()))

        page = await catalog.list_sessions("claude", cwd=str(tmp_path), cursor=None)

        assert [row["session_id"] for row in page["sessions"]] == ["external-1111", "external-2222"]
        first = page["sessions"][0]
        assert first["cwd"] == str(tmp_path)
        assert first["title"] == "Refactor the login flow"
        assert isinstance(first["updated_at"], str)
        assert first["open_session_id"] is None
        assert page["next_cursor"] is None

    async def test_paging_reuses_one_agent_process(self, make_catalog):
        spec = _mini()
        catalog = make_catalog(spec)

        first = await catalog.list_sessions("claude", cwd=None, cursor=None)
        second = await catalog.list_sessions("claude", cwd=None, cursor=first["next_cursor"])

        assert spec.plans == 1
        assert first["next_cursor"] == "page-2"
        assert second["next_cursor"] is None

    async def test_close_ends_the_agent_and_the_next_call_starts_one(self, make_catalog):
        spec = _mini()
        catalog = make_catalog(spec)
        await catalog.list_sessions("claude", cwd=None, cursor=None)

        await catalog.close()
        await catalog.list_sessions("claude", cwd=None, cursor=None)

        assert spec.plans == 2

    async def test_page_rows_are_normalized(self, make_catalog):
        catalog = make_catalog(_mini())

        page = await catalog.list_sessions("claude", cwd=None, cursor=None)

        assert page["sessions"] == [
            {
                "session_id": "s1",
                "cwd": "/p",
                "title": "Many words",
                "updated_at": "2026-11-07T10:00:00Z",
                "open_session_id": None,
                "open_elsewhere": False,
            }
        ]

    @pytest.mark.parametrize(
        ("spec", "kind", "cwd", "status", "detail"),
        [
            (StubSpec(["unused"]), "codex", None, 404, "Chat sessions are not available for codex"),
            (StubSpec(["unused"], supports_resume=False), "claude", None, 404, "Chat sessions are not available for claude"),
            (StubSpec(["unused"]), "claude", "relative/dir", 400, "cwd must be an absolute path"),
            (StubSpec(["unused"], unavailable=True), "claude", None, 503, "Install Node.js"),
            (_mini("nolist"), "claude", None, 409, "Stub Agent cannot list its sessions"),
            (_mini("badcursor"), "claude", None, 400, "Invalid cursor"),
        ],
        ids=["unknown-kind", "no-resume", "relative-cwd", "unavailable", "cannot-list", "bad-cursor"],
    )
    async def test_errors(self, make_catalog, spec, kind, cwd, status, detail):
        catalog = make_catalog(spec)

        with pytest.raises(ChatCatalogError) as excinfo:
            await catalog.list_sessions(kind, cwd=cwd, cursor=None)

        assert (excinfo.value.status, excinfo.value.detail) == (status, detail)

    async def test_agent_that_cannot_list_is_still_closed_when_idle(self, make_catalog, monkeypatch):
        monkeypatch.setattr(catalog_mod, "IDLE_SECONDS", 0.0)
        spec = _mini("nolist")
        catalog = make_catalog(spec)
        with pytest.raises(ChatCatalogError):
            await catalog.list_sessions("claude", cwd=None, cursor=None)

        # The zero-delay idle timer and the drop it starts run on the next passes.
        for _ in range(5):
            await asyncio.sleep(0)
        with pytest.raises(ChatCatalogError):
            await catalog.list_sessions("claude", cwd=None, cursor=None)

        assert spec.plans == 2

    async def test_a_long_first_use_setup_answers_before_the_relay_gives_up(
        self, make_catalog, monkeypatch
    ):
        monkeypatch.setattr(catalog_mod, "SETUP_WAIT", 0.05)
        installed = asyncio.Event()
        spec = _mini()
        plan = spec.catalog_plan

        async def slow_install() -> ChatLaunchPlan:
            await installed.wait()
            return await plan()

        spec.catalog_plan = slow_install  # type: ignore[method-assign]
        catalog = make_catalog(spec)

        with pytest.raises(ChatCatalogError) as excinfo:
            await catalog.list_sessions("claude", cwd=None, cursor=None)
        assert (excinfo.value.status, excinfo.value.detail) == (
            503,
            "Setting up Stub Agent chat for first use. Try again in a minute.",
        )

        # The setup went on; the retry joins it instead of starting another.
        retry = asyncio.ensure_future(catalog.list_sessions("claude", cwd=None, cursor=None))
        await asyncio.sleep(0)
        installed.set()
        page = await retry

        assert page["next_cursor"] == "page-2"
        assert spec.plans == 1

    async def test_agent_that_cannot_start(self, make_catalog, tmp_path):
        catalog = make_catalog(StubSpec([str(tmp_path / "no-such-agent")]))

        with pytest.raises(ChatCatalogError) as excinfo:
            await catalog.list_sessions("claude", cwd=None, cursor=None)

        assert excinfo.value.status == 502
        assert excinfo.value.detail.startswith("Could not start Stub Agent")

    async def test_a_signed_out_agent_says_how_to_sign_in_and_is_started_again(
        self, make_catalog, tmp_path
    ):
        """Cursor lists its sessions only when it is signed in, and a chat
        session is the place where the user can sign in. The agent reads its
        login when it starts: the request after a sign-in needs a new process."""
        marker = tmp_path / "signed-out"
        marker.write_text("", encoding="utf-8")
        spec = StubSpec(
            [sys.executable, "-c", LOGIN_AT_START_AGENT], env={"SIGNED_OUT_FILE": str(marker)}
        )
        catalog = make_catalog(spec)

        with pytest.raises(ChatCatalogError) as excinfo:
            await catalog.list_sessions("claude", cwd=None, cursor=None)

        assert (excinfo.value.status, excinfo.value.detail) == (
            502,
            "Stub Agent is not signed in on the PC. Start a new chat session to sign in.",
        )

        marker.unlink()
        page = await catalog.list_sessions("claude", cwd=None, cursor=None)

        assert [r["session_id"] for r in page["sessions"]] == ["s1"]
        assert spec.plans == 2


class TestAllFoldersLister:
    """An agent whose ``session/list`` ignores ``cwd`` (Antigravity): the
    catalog keeps the folder's rows, newest first, and marks the ones another
    app on the PC has open."""

    @pytest.fixture
    def folders(self, tmp_path):
        workspace = tmp_path / "proj"
        workspace.mkdir()
        link = tmp_path / "link"
        if sys.platform != "win32":
            link.symlink_to(workspace, target_is_directory=True)
        rows = [
            {"sessionId": "old", "cwd": str(workspace), "title": "Old", "updatedAt": "2026-11-07T10:00:00Z"},
            {"sessionId": "other", "cwd": "/elsewhere/other-workspace", "updatedAt": "2026-11-09T10:00:00Z"},
            {"sessionId": "undated", "cwd": str(workspace)},
            {"sessionId": "new", "cwd": str(link), "title": "New", "updatedAt": "2026-11-09T08:00:00Z"},
            {"sessionId": "no-folder", "updatedAt": "2026-11-09T11:00:00Z"},
        ]
        return workspace, link, rows

    @pytest.mark.skipif(sys.platform == "win32", reason="symlinks")
    @pytest.mark.parametrize("asked", ["folder", "symlink"])
    async def test_the_rows_of_the_folder_newest_first(self, make_catalog, folders, asked):
        workspace, link, rows = folders
        catalog = make_catalog(AllFoldersSpec(rows, FakePresence("old")), kind="antigravity")

        page = await catalog.list_sessions(
            "antigravity", cwd=str(workspace if asked == "folder" else link), cursor=None
        )

        assert [(r["session_id"], r["open_elsewhere"]) for r in page["sessions"]] == [
            ("new", False),
            ("old", True),
            ("undated", False),
        ]
        assert all(r["open_session_id"] is None for r in page["sessions"])
        assert page["next_cursor"] is None


    @pytest.mark.parametrize("cwd", ["folder", None], ids=["one-folder", "all-folders"])
    async def test_the_agent_s_own_work_folders_are_never_listed(self, tmp_path, cwd):
        # A voice cleanup run leaves a stored session in its work folder.
        work = tmp_path / "voice-cleanup"
        work.mkdir()
        rows = [
            {"sessionId": "cleanup-1", "cwd": str(work), "title": "Voice-cleanup", "updatedAt": "2026-11-12T10:00:00Z"},
            {"sessionId": "mine-1", "cwd": str(tmp_path), "title": "Mine", "updatedAt": "2026-11-12T09:00:00Z"},
        ]
        catalog = ChatCatalog({"antigravity": AllFoldersSpec(rows)}, hidden_folders=[work])
        try:
            page = await catalog.list_sessions(
                "antigravity", cwd=str(work) if cwd else None, cursor=None
            )
        finally:
            await catalog.close()

        assert [r["session_id"] for r in page["sessions"]] == ([] if cwd else ["mine-1"])

    async def test_windows_agy_folders_are_hidden_and_listed_as_windows_paths(self, monkeypatch):
        # agy on Windows reports "/D:/work", which Mobaide cannot open.
        monkeypatch.setattr(catalog_mod, "_WINDOWS", True)
        rows = [
            {"sessionId": "cleanup-1", "cwd": "/D:/state/voice-cleanup", "updatedAt": "2026-11-12T10:00:00Z"},
            {"sessionId": "mine-1", "cwd": "/D:/work/proj", "updatedAt": "2026-11-12T09:00:00Z"},
        ]
        catalog = ChatCatalog(
            {"antigravity": AllFoldersSpec(rows)}, hidden_folders=["D:/state/voice-cleanup"]
        )
        try:
            page = await catalog.list_sessions("antigravity", cwd=None, cursor=None)
        finally:
            await catalog.close()

        assert [(r["session_id"], r["cwd"]) for r in page["sessions"]] == [("mine-1", "D:/work/proj")]

    async def test_hidden_rows_do_not_take_the_places_of_a_cut_page(self, tmp_path):
        work = tmp_path / "voice-cleanup"
        rows = [
            {"sessionId": f"cleanup-{i}", "cwd": str(work), "updatedAt": f"2026-11-12T10:{i // 60:02}:{i % 60:02}Z"}
            for i in range(catalog_mod.PAGE_MAX + 5)
        ] + [{"sessionId": "mine-1", "cwd": str(tmp_path), "updatedAt": "2026-11-01T00:00:00Z"}]
        catalog = ChatCatalog({"antigravity": AllFoldersSpec(rows)}, hidden_folders=[work])
        try:
            page = await catalog.list_sessions("antigravity", cwd=None, cursor=None)
        finally:
            await catalog.close()

        assert [r["session_id"] for r in page["sessions"]] == ["mine-1"]

    async def test_a_page_of_hidden_rows_alone_reads_on_to_the_next_page(self, tmp_path):
        # Clients drop the cursor of an empty page, so the user's sessions
        # behind a page of cleanup runs would be out of reach.
        work = tmp_path / "voice-cleanup"
        pages = {
            "": {"sessions": [{"sessionId": "cleanup-1", "cwd": str(work)}], "nextCursor": "p2"},
            "p2": {"sessions": [{"sessionId": "cleanup-2", "cwd": str(work)}], "nextCursor": "p3"},
            "p3": {"sessions": [{"sessionId": "mine-1", "cwd": str(tmp_path)}], "nextCursor": "p4"},
        }
        spec = StubSpec([sys.executable, "-c", PAGED_AGENT], env={"AGENT_PAGES": json.dumps(pages)})
        catalog = ChatCatalog({"claude": spec}, hidden_folders=[work])
        try:
            page = await catalog.list_sessions("claude", cwd=None, cursor=None)
        finally:
            await catalog.close()

        assert [r["session_id"] for r in page["sessions"]] == ["mine-1"]
        assert page["next_cursor"] == "p4"

    async def test_hidden_rows_do_not_cut_the_page_of_an_agent_that_filters_by_folder(self, tmp_path):
        # Copilot answers the whole list at once, with one stored session
        # per voice cleanup run in front of the user's own.
        work = tmp_path / "voice-cleanup"
        rows = [
            {"sessionId": f"cleanup-{i}", "cwd": str(work)} for i in range(catalog_mod.PAGE_MAX + 5)
        ] + [{"sessionId": "broken", "cwd": ["not", "a", "path"]}, {"sessionId": "mine-1", "cwd": str(tmp_path)}]
        spec = StubSpec(
            [sys.executable, "-c", PAGED_AGENT],
            env={"AGENT_PAGES": json.dumps({"": {"sessions": rows}})},
        )
        catalog = ChatCatalog({"copilot": spec}, hidden_folders=[work])
        try:
            page = await catalog.list_sessions("copilot", cwd=None, cursor=None)
        finally:
            await catalog.close()

        assert [r["session_id"] for r in page["sessions"]] == ["mine-1"]

    async def test_a_page_keeps_the_newest_rows(self, make_catalog, tmp_path):
        rows = [
            {"sessionId": f"s{i:03}", "cwd": str(tmp_path), "updatedAt": f"2026-11-09T00:{i // 60:02}:{i % 60:02}Z"}
            for i in range(catalog_mod.PAGE_MAX + 20)
        ]
        catalog = make_catalog(AllFoldersSpec(rows), kind="antigravity")

        page = await catalog.list_sessions("antigravity", cwd=str(tmp_path), cursor=None)

        ids = [r["session_id"] for r in page["sessions"]]
        assert len(ids) == catalog_mod.PAGE_MAX
        assert ids[0] == f"s{catalog_mod.PAGE_MAX + 19:03}"
        assert ids[-1] == "s020"

    @pytest.mark.parametrize(
        "result",
        [None, [], "junk", {"sessions": "junk"}],
        ids=["null", "list", "string", "sessions-not-a-list"],
    )
    @pytest.mark.parametrize("cwd", ["folder", None], ids=["one-folder", "all-folders"])
    async def test_an_answer_that_is_not_a_page_lists_nothing(
        self, make_catalog, tmp_path, result, cwd
    ):
        spec = AllFoldersSpec([], FakePresence())
        spec.env["AGENT_RESULT"] = json.dumps(result)
        catalog = make_catalog(spec, kind="antigravity")

        page = await catalog.list_sessions(
            "antigravity", cwd=str(tmp_path) if cwd else None, cursor=None
        )

        assert page == {"sessions": [], "next_cursor": None, "can_delete": False}


# Advertises ``session/delete`` and refuses every call to it with the
# JSON-RPC error code in DELETE_ERROR_CODE and the data in DELETE_ERROR_DATA.
FAILING_DELETE_AGENT = r"""
import json, os, sys
code = int(os.environ["DELETE_ERROR_CODE"])
data = json.loads(os.environ["DELETE_ERROR_DATA"])
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg or "method" not in msg:
        continue
    if msg["method"] == "initialize":
        caps = {"loadSession": True, "sessionCapabilities": {"list": {}, "delete": {}}}
        reply = {"result": {"protocolVersion": 1, "agentCapabilities": caps}}
    else:
        reply = {"error": {"code": code, "message": "Delete failed", "data": data}}
    reply.update({"jsonrpc": "2.0", "id": msg["id"]})
    sys.stdout.write(json.dumps(reply) + "\n")
    sys.stdout.flush()
"""


def _failing_delete(code: int, data: dict[str, str] | None = None) -> StubSpec:
    return StubSpec(
        [sys.executable, "-c", FAILING_DELETE_AGENT],
        env={"DELETE_ERROR_CODE": str(code), "DELETE_ERROR_DATA": json.dumps(data)},
    )


def _never_open() -> bool:
    return False


class TestChatCatalogDelete:
    """``ChatCatalog.delete_session`` against the fake ACP agent, whose
    ``session/delete`` hides a stored session from its later lists."""

    async def _ids(self, catalog: ChatCatalog, cwd: str) -> list[str]:
        page = await catalog.list_sessions("claude", cwd=cwd, cursor=None)
        return [row["session_id"] for row in page["sessions"]]

    async def test_a_deleted_session_leaves_the_list_and_a_second_delete_succeeds(
        self, make_catalog, tmp_path
    ):
        spec = StubSpec(fake_agent_argv())
        catalog = make_catalog(spec)
        page = await catalog.list_sessions("claude", cwd=str(tmp_path), cursor=None)
        assert page["can_delete"] is True

        await catalog.delete_session("claude", "external-1111", open_in_mobaide=_never_open)
        # The agent no longer knows the id (-32002): what the user asked for.
        await catalog.delete_session("claude", "external-1111", open_in_mobaide=_never_open)

        assert await self._ids(catalog, str(tmp_path)) == ["external-2222"]
        assert spec.plans == 1

    async def test_a_session_opened_in_mobaide_while_the_agent_starts_is_kept(
        self, make_catalog, tmp_path
    ):
        """The caller checks before the agent process starts; a chat session
        can open the conversation in those seconds."""
        catalog = make_catalog(StubSpec(fake_agent_argv()))
        asked: list[str] = []

        def opened_meanwhile() -> bool:
            asked.append("open?")
            return True

        with pytest.raises(ChatCatalogError) as excinfo:
            await catalog.delete_session("claude", "external-1111", open_in_mobaide=opened_meanwhile)

        assert (excinfo.value.status, excinfo.value.detail) == (409, OPEN_IN_MOBAIDE_DETAIL)
        assert asked == ["open?"]
        assert await self._ids(catalog, str(tmp_path)) == ["external-1111", "external-2222"]

    async def test_a_session_open_in_another_app_is_kept(self, make_catalog, tmp_path):
        spec = StubSpec(fake_agent_argv())
        spec.presence = FakePresence("external-1111")  # type: ignore[attr-defined]
        catalog = make_catalog(spec)

        with pytest.raises(ChatCatalogError) as excinfo:
            await catalog.delete_session("claude", "external-1111", open_in_mobaide=_never_open)

        assert (excinfo.value.status, excinfo.value.detail) == (409, OPEN_ELSEWHERE_DETAIL)
        assert await self._ids(catalog, str(tmp_path)) == ["external-1111", "external-2222"]

    @pytest.mark.parametrize(
        ("spec", "kind", "status", "detail"),
        [
            (StubSpec(["unused"]), "codex", 404, "Chat sessions are not available for codex"),
            (StubSpec(["unused"], supports_resume=False), "claude", 404, "Chat sessions are not available for claude"),
            (_mini(), "claude", 409, "Stub Agent cannot delete its sessions"),
            (_failing_delete(-32602), "claude", 400, "Delete failed"),
            (_failing_delete(-32603), "claude", 502, "Delete failed"),
            (
                _failing_delete(
                    -32600, {"reason": "forked_history_in_use", "details": "A fork still uses this session"}
                ),
                "claude",
                502,
                "A fork still uses this session",
            ),
            (
                _failing_delete(-32000),
                "claude",
                502,
                "Stub Agent is not signed in on the PC. Start a new chat session to sign in.",
            ),
        ],
        ids=[
            "unknown-kind", "no-resume", "not-advertised", "invalid-params", "agent-error",
            "agent-reason", "signed-out",
        ],
    )
    async def test_errors(self, make_catalog, spec, kind, status, detail):
        catalog = make_catalog(spec)

        with pytest.raises(ChatCatalogError) as excinfo:
            await catalog.delete_session(kind, "s1", open_in_mobaide=_never_open)

        assert (excinfo.value.status, excinfo.value.detail) == (status, detail)


# Like ``junie --acp=true``: ``session/list`` answers the sessions of exactly
# the folder string it is given. AGENT_FOLDER is the real path of the one
# folder that has a stored session.
EXACT_FOLDER_AGENT = r"""
import json, os, sys
folder = os.environ["AGENT_FOLDER"]
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg or "method" not in msg:
        continue
    if msg["method"] == "initialize":
        caps = {"loadSession": True, "sessionCapabilities": {"list": {}}}
        reply = {"result": {"protocolVersion": 1, "agentCapabilities": caps}}
    else:
        asked = (msg.get("params") or {}).get("cwd")
        rows = [{"sessionId": "s1", "cwd": folder}] if asked == folder else []
        reply = {"result": {"sessions": rows}}
    reply.update({"jsonrpc": "2.0", "id": msg["id"]})
    sys.stdout.write(json.dumps(reply) + "\n")
    sys.stdout.flush()
"""


class RealFolderSpec(StubSpec):
    kind = "junie"
    display_name = "Junie"
    lists_real_folder = True


class TestRealFolderLister:
    """An agent whose ``session/list`` matches ``cwd`` to the exact real path
    (Junie): the catalog asks with the real path of the folder."""

    @pytest.mark.skipif(sys.platform == "win32", reason="symlinks")
    async def test_a_symlinked_folder_lists_the_sessions_of_its_real_path(
        self, make_catalog, tmp_path
    ):
        workspace = tmp_path / "proj"
        workspace.mkdir()
        link = tmp_path / "link"
        link.symlink_to(workspace, target_is_directory=True)
        env = {"AGENT_FOLDER": os.path.realpath(workspace)}
        argv = [sys.executable, "-c", EXACT_FOLDER_AGENT]
        real = make_catalog(RealFolderSpec(argv, env=env), kind="junie")
        plain = make_catalog(StubSpec(argv, env=env))

        listed = await real.list_sessions("junie", cwd=str(link), cursor=None)
        unresolved = await plain.list_sessions("claude", cwd=str(link), cursor=None)

        # The rows come back with the folder as the client sent it.
        assert [(r["session_id"], r["cwd"]) for r in listed["sessions"]] == [("s1", str(link))]
        # The same agent asked with the link spelling finds nothing.
        assert unresolved["sessions"] == []

    async def test_a_cwd_with_a_nul_byte_is_refused_before_an_agent_starts(
        self, make_catalog, tmp_path
    ):
        spec = RealFolderSpec(["unused"])
        catalog = make_catalog(spec, kind="junie")

        with pytest.raises(ChatCatalogError) as excinfo:
            await catalog.list_sessions("junie", cwd=f"{tmp_path}\x00/etc", cursor=None)

        assert (excinfo.value.status, excinfo.value.detail) == (
            400,
            "cwd must be an absolute path",
        )
        assert spec.plans == 0


class FakeManager:
    def __init__(self, chat_kinds=(), open_sessions=None) -> None:
        self.chat_agents = {kind: object() for kind in chat_kinds}
        self._open = open_sessions or {}

    def find_chat_session(self, kind, chat_resume_id):
        return self._open.get((kind, chat_resume_id))


class FakeCatalog:
    def __init__(self, page=None, error=None) -> None:
        self.page = page
        self.error = error
        self.calls: list[tuple[str, str | None, str | None]] = []

    async def list_sessions(self, kind, *, cwd, cursor):
        self.calls.append((kind, cwd, cursor))
        if self.error is not None:
            raise self.error
        return {
            "sessions": [dict(row) for row in self.page["sessions"]],
            "next_cursor": self.page["next_cursor"],
        }

    async def delete_session(self, kind, session_id, *, open_in_mobaide):
        self.calls.append((kind, session_id, None))
        self.open_in_mobaide = open_in_mobaide
        if self.error is not None:
            raise self.error


class TestWire:
    @pytest.mark.parametrize(
        ("path", "kind"),
        [
            ("/api/chat/claude/sessions", "claude"),
            ("/api/chat/custom_ab12/sessions", "custom_ab12"),
            ("/api/chat/Claude/sessions", None),
            ("/api/chat//sessions", None),
            ("/api/chat/claude/sessions/x", None),
            ("/api/chat/../sessions", None),
        ],
    )
    def test_chat_sessions_route(self, path, kind):
        assert match_chat_sessions_route(path) == kind

    @pytest.mark.parametrize(
        ("ui", "kind", "resume", "error"),
        [
            (None, "claude", None, None),
            ("terminal", "claude", "abc", "chat_resume_id needs ui=chat"),
            ("chat", "codex", None, "The chat view is not available for codex sessions"),
            ("chat", SessionKind.CLAUDE, "abc", None),
        ],
        ids=["terminal", "resume-needs-chat", "no-chat-agent", "chat-ok"],
    )
    def test_chat_request_error(self, ui, kind, resume, error):
        assert chat_request_error(ui, kind, resume, FakeManager(["claude"])) == error

    async def test_rows_name_the_open_session(self):
        catalog = FakeCatalog(
            page={
                "sessions": [
                    {"session_id": "a", "cwd": "/p", "open_session_id": None},
                    {"session_id": "b", "cwd": "/p", "open_session_id": None},
                ],
                "next_cursor": "n",
            }
        )
        manager = FakeManager(open_sessions={("claude", "b"): SimpleNamespace(session_id="mob-7")})

        status, body = await list_chat_sessions(catalog, manager, "claude", cwd="", cursor="c1")

        assert status == 200
        assert [row["open_session_id"] for row in body["sessions"]] == [None, "mob-7"]
        assert body["next_cursor"] == "n"
        assert catalog.calls == [("claude", None, "c1")]

    async def test_a_row_open_in_mobaide_is_not_open_in_another_app(self):
        """The presence lock another app sees is Mobaide's own session."""
        catalog = FakeCatalog(
            page={
                "sessions": [
                    {"session_id": "a", "cwd": "/p", "open_session_id": None, "open_elsewhere": True},
                    {"session_id": "b", "cwd": "/p", "open_session_id": None, "open_elsewhere": True},
                ],
                "next_cursor": None,
            }
        )
        manager = FakeManager(
            open_sessions={("antigravity", "b"): SimpleNamespace(session_id="mob-7")}
        )

        status, body = await list_chat_sessions(catalog, manager, "antigravity", cwd="/p", cursor=None)

        assert status == 200
        assert [(r["open_session_id"], r["open_elsewhere"]) for r in body["sessions"]] == [
            (None, True),
            ("mob-7", False),
        ]

    @pytest.mark.parametrize("case", ["row_open_in_another_app", "page_that_allows_delete"])
    def test_the_agent_model_sends_the_golden_wire(self, case):
        """The Python arm of the fixture the three clients decode: a page as
        the agent sends it now, every key present."""
        cases = json.loads(_CHAT_FIXTURE.read_text(encoding="utf-8"))["cases"]
        wire = next(c["wire"] for c in cases if c["name"] == case)

        assert ChatStoredSessionsResponse.model_validate(wire).model_dump(mode="json") == wire

    async def test_catalog_errors_become_status_and_detail(self):
        catalog = FakeCatalog(error=ChatCatalogError(409, "cannot list"))

        assert await list_chat_sessions(catalog, FakeManager(), "claude", cwd=None, cursor=None) == (
            409,
            {"detail": "cannot list"},
        )

    @pytest.mark.parametrize(
        ("path", "match"),
        [
            ("/api/chat/claude/sessions/0b4e7c2a-11f0", ("claude", "0b4e7c2a-11f0")),
            ("/api/chat/custom_ab12/sessions/s1", ("custom_ab12", "s1")),
            # Captured whole: the id validation answers 400, not a 405.
            ("/api/chat/claude/sessions/../../etc", ("claude", "../../etc")),
            ("/api/chat/claude/sessions", None),
            ("/api/chat/claude/sessions/", None),
            ("/api/chat/Claude/sessions/s1", None),
        ],
    )
    def test_chat_session_route(self, path, match):
        assert match_chat_session_route(path) == match

    async def test_delete_without_a_catalog_is_not_found(self):
        status, _ = await delete_chat_session(None, FakeManager(), "claude", "s1")

        assert status == 404

    @pytest.mark.parametrize("session_id", ["", "../../etc/passwd", "a b", "a" * 201])
    async def test_delete_refuses_an_invalid_id_before_the_agent(self, session_id):
        catalog = FakeCatalog()

        result = await delete_chat_session(catalog, FakeManager(), "claude", session_id)

        assert result == (400, {"detail": "Invalid session id"})
        assert catalog.calls == []

    async def test_delete_refuses_a_session_open_in_mobaide_before_the_agent(self):
        catalog = FakeCatalog()
        manager = FakeManager(open_sessions={("claude", "s1"): SimpleNamespace(session_id="mob-7")})

        result = await delete_chat_session(catalog, manager, "claude", "s1")

        assert result == (409, {"detail": OPEN_IN_MOBAIDE_DETAIL})
        assert catalog.calls == []

    async def test_delete_hands_the_catalog_a_live_open_check(self):
        catalog = FakeCatalog()
        manager = FakeManager()

        result = await delete_chat_session(catalog, manager, "claude", "s1")

        assert result == (204, None)
        assert catalog.calls == [("claude", "s1", None)]
        assert catalog.open_in_mobaide() is False
        manager._open[("claude", "s1")] = SimpleNamespace(session_id="mob-7")
        assert catalog.open_in_mobaide() is True

    async def test_delete_catalog_errors_become_status_and_detail(self):
        catalog = FakeCatalog(error=ChatCatalogError(409, "Stub Agent cannot delete its sessions"))

        assert await delete_chat_session(catalog, FakeManager(), "claude", "s1") == (
            409,
            {"detail": "Stub Agent cannot delete its sessions"},
        )


@pytest.fixture(autouse=True)
def _antigravity_data_in_tmp(tmp_path, monkeypatch):
    """The app's Antigravity spec probes presence markers under a temp
    folder, never the host's ``~/.gemini``."""
    monkeypatch.setattr(agents_mod, "default_app_data_dir", lambda: tmp_path / "agy-data")


@pytest.fixture
async def app(test_mode_agent_config):
    """Overrides the conftest ``app``: test mode, so chat sessions run the
    fake ACP agent."""
    application = create_app(config=test_mode_agent_config)
    application.state.user_store.add_user(TEST_USERNAME, TEST_PASSWORD)
    yield application
    for fanout in list(application.state.fanouts.values()):
        fanout.stop()
    await asyncio.wait_for(application.state.session_manager.shutdown(), timeout=15.0)
    await application.state.chat_catalog.close()


def _chat_body(cwd, **extra):
    return {
        "cli": "claude",
        "ui": "chat",
        "cwd": str(cwd),
        "claude_options": {"skip_permissions": False},
        **extra,
    }


class TestChatRest:
    async def test_version_lists_the_chat_capability(self, client, auth_headers):
        resp = await client.get("/api/version", headers=auth_headers)

        assert resp.status_code == 200
        # The fake agent never joins a shared Codex app-server: not live.
        # Code Mode only where the chat honours the option.
        assert resp.json()["capabilities"]["chat"] == {
            "claude": {"resume": True, "live": False, "code_mode": True, "rich_answers": True},
            "codex": {"resume": True, "live": False, "code_mode": False, "rich_answers": True},
            "antigravity": {"resume": True, "live": False, "code_mode": False, "rich_answers": False},
            "opencode": {"resume": True, "live": False, "code_mode": True, "rich_answers": False},
            "copilot": {"resume": True, "live": False, "code_mode": False, "rich_answers": False},
            "cursor": {"resume": True, "live": False, "code_mode": False, "rich_answers": False},
            "junie": {"resume": True, "live": False, "code_mode": False, "rich_answers": False},
            "pi": {"resume": True, "live": False, "code_mode": True, "rich_answers": False},
        }

    async def test_create_chat_session(self, client, auth_headers, tmp_path):
        resp = await client.post("/api/sessions", headers=auth_headers, json=_chat_body(tmp_path))

        assert resp.status_code == 201
        body = resp.json()
        assert body["ui"] == "chat"
        assert body["state"] == "running"
        listed = await client.get("/api/sessions", headers=auth_headers)
        assert {s["session_id"]: s["ui"] for s in listed.json()}[body["session_id"]] == "chat"

    async def test_resume_marks_the_row_and_reuses_the_open_session(
        self, client, auth_headers, tmp_path
    ):
        url = f"/api/chat/claude/sessions?cwd={tmp_path}"
        before = await client.get(url, headers=auth_headers)
        assert before.status_code == 200
        assert [r["open_session_id"] for r in before.json()["sessions"]] == [None, None]

        body = _chat_body(tmp_path, chat_resume_id="external-1111")
        opened = await client.post("/api/sessions", headers=auth_headers, json=body)
        again = await client.post("/api/sessions", headers=auth_headers, json=body)
        after = await client.get(url, headers=auth_headers)

        session_id = opened.json()["session_id"]
        assert again.json()["session_id"] == session_id
        rows = {r["session_id"]: r["open_session_id"] for r in after.json()["sessions"]}
        assert rows == {"external-1111": session_id, "external-2222": None}

    @pytest.mark.parametrize(
        ("body", "detail"),
        [
            ({"ui": "chat"}, "The chat view is not available for shell sessions"),
            ({"cli": "claude", "chat_resume_id": "abc"}, "chat_resume_id needs ui=chat"),
        ],
        ids=["no-chat-agent", "resume-needs-chat"],
    )
    async def test_create_refusals(self, client, auth_headers, tmp_path, body, detail):
        resp = await client.post(
            "/api/sessions", headers=auth_headers, json={"cwd": str(tmp_path), **body}
        )

        assert resp.status_code == 400
        assert resp.json()["detail"] == detail

    @pytest.mark.parametrize(
        ("url", "status"),
        [
            ("/api/chat/shell/sessions", 404),
            ("/api/chat/claude/sessions?cwd=relative", 400),
        ],
    )
    async def test_list_refusals(self, client, auth_headers, url, status):
        resp = await client.get(url, headers=auth_headers)
        assert resp.status_code == status

    async def test_codex_chat_session_and_its_stored_sessions(
        self, client, auth_headers, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")  # passes the Codex auth guard on a clean host
        body = {
            "cli": "codex",
            "ui": "chat",
            "cwd": str(tmp_path),
            "codex_options": {"sandbox": "workspace-write", "approval": "on-request"},
        }

        created = await client.post("/api/sessions", headers=auth_headers, json=body)
        listed = await client.get(f"/api/chat/codex/sessions?cwd={tmp_path}", headers=auth_headers)

        assert created.status_code == 201
        assert created.json()["ui"] == "chat"
        assert listed.status_code == 200
        assert [r["title"] for r in listed.json()["sessions"]] == [
            "Add retries to the sync job",
            "Explain the cache layer",
        ]


    async def test_antigravity_chat_session_and_its_stored_sessions(
        self, client, auth_headers, tmp_path
    ):
        body = {
            "cli": "antigravity",
            "ui": "chat",
            "cwd": str(tmp_path),
            "antigravity_options": {"model": "Gemini 3.8 Flash (Low)", "sandbox": True},
        }

        created = await client.post("/api/sessions", headers=auth_headers, json=body)
        listed = await client.get(
            f"/api/chat/antigravity/sessions?cwd={tmp_path}", headers=auth_headers
        )

        assert created.status_code == 201, created.text
        assert created.json()["ui"] == "chat"
        assert listed.status_code == 200
        # The agent lists every folder; only this one's rows, newest first.
        assert [(r["title"], r["open_elsewhere"]) for r in listed.json()["sessions"]] == [
            ("Refactor the login flow", False),
            ("Fix flaky upload test", False),
        ]

    async def test_opencode_chat_session_and_its_stored_sessions(
        self, client, auth_headers, tmp_path
    ):
        body = {
            "cli": "opencode",
            "ui": "chat",
            "cwd": str(tmp_path),
            "opencode_options": {"auto_approve": True},
        }

        created = await client.post("/api/sessions", headers=auth_headers, json=body)
        listed = await client.get(
            f"/api/chat/opencode/sessions?cwd={tmp_path}", headers=auth_headers
        )

        assert created.status_code == 201, created.text
        assert (created.json()["kind"], created.json()["ui"]) == ("opencode", "chat")
        assert listed.status_code == 200
        assert [r["title"] for r in listed.json()["sessions"]] == [
            "Refactor the login flow",
            "Fix flaky upload test",
        ]

    async def test_copilot_chat_session_and_its_stored_sessions(
        self, client, auth_headers, tmp_path
    ):
        body = {
            "cli": "copilot",
            "ui": "chat",
            "cwd": str(tmp_path),
            "copilot_options": {"allow_all": True},
        }

        created = await client.post("/api/sessions", headers=auth_headers, json=body)
        listed = await client.get(
            f"/api/chat/copilot/sessions?cwd={tmp_path}", headers=auth_headers
        )
        version = await client.get("/api/version", headers=auth_headers)

        assert created.status_code == 201, created.text
        assert created.json()["ui"] == "chat"
        assert created.json()["kind"] == "copilot"
        assert listed.status_code == 200
        assert [(r["session_id"], r["cwd"]) for r in listed.json()["sessions"]] == [
            ("external-1111", str(tmp_path)),
            ("external-2222", str(tmp_path)),
        ]
        assert version.json()["capabilities"]["chat"]["copilot"] == {
            "resume": True, "live": False, "code_mode": False, "rich_answers": False,
        }


    async def test_cursor_chat_session_and_its_stored_sessions(
        self, client, auth_headers, tmp_path
    ):
        body = {
            "cli": "cursor",
            "ui": "chat",
            "cwd": str(tmp_path),
            "cursor_options": {"force": True},
        }

        created = await client.post("/api/sessions", headers=auth_headers, json=body)
        listed = await client.get(
            f"/api/chat/cursor/sessions?cwd={tmp_path}", headers=auth_headers
        )
        version = await client.get("/api/version", headers=auth_headers)

        assert created.status_code == 201, created.text
        assert created.json()["ui"] == "chat"
        assert created.json()["kind"] == "cursor"
        assert listed.status_code == 200
        assert [(r["session_id"], r["cwd"]) for r in listed.json()["sessions"]] == [
            ("external-1111", str(tmp_path)),
            ("external-2222", str(tmp_path)),
        ]
        assert version.json()["capabilities"]["chat"]["cursor"] == {
            "resume": True, "live": False, "code_mode": False, "rich_answers": False,
        }

    async def test_junie_chat_session_and_its_stored_sessions(
        self, client, auth_headers, tmp_path
    ):
        body = {
            "cli": "junie",
            "ui": "chat",
            "cwd": str(tmp_path),
            "junie_options": {"plan_mode": True, "brave": True},
        }

        created = await client.post("/api/sessions", headers=auth_headers, json=body)
        listed = await client.get(
            f"/api/chat/junie/sessions?cwd={tmp_path}", headers=auth_headers
        )

        assert created.status_code == 201, created.text
        assert (created.json()["kind"], created.json()["ui"]) == ("junie", "chat")
        assert listed.status_code == 200
        assert [(r["session_id"], r["cwd"]) for r in listed.json()["sessions"]] == [
            ("external-1111", str(tmp_path)),
            ("external-2222", str(tmp_path)),
        ]

    async def test_list_needs_auth(self, client):
        resp = await client.get("/api/chat/claude/sessions")
        assert resp.status_code == 401

    async def test_delete_a_stored_session(self, client, auth_headers, tmp_path):
        url = f"/api/chat/claude/sessions?cwd={tmp_path}"
        before = await client.get(url, headers=auth_headers)
        assert before.json()["can_delete"] is True

        resp = await client.delete("/api/chat/claude/sessions/external-1111", headers=auth_headers)
        after = await client.get(url, headers=auth_headers)

        assert resp.status_code == 204
        assert resp.content == b""
        assert [r["session_id"] for r in after.json()["sessions"]] == ["external-2222"]

    async def test_delete_keeps_a_session_open_in_a_mobaide_chat(
        self, client, auth_headers, tmp_path
    ):
        body = _chat_body(tmp_path, chat_resume_id="external-1111")
        opened = await client.post("/api/sessions", headers=auth_headers, json=body)
        assert opened.status_code == 201, opened.text

        resp = await client.delete("/api/chat/claude/sessions/external-1111", headers=auth_headers)
        after = await client.get(f"/api/chat/claude/sessions?cwd={tmp_path}", headers=auth_headers)

        assert resp.status_code == 409
        assert resp.json()["detail"] == OPEN_IN_MOBAIDE_DETAIL
        assert [r["session_id"] for r in after.json()["sessions"]] == ["external-1111", "external-2222"]

    @pytest.mark.parametrize(
        ("url", "status"),
        [
            ("/api/chat/shell/sessions/external-1111", 404),
            ("/api/chat/claude/sessions/bad%20id", 400),
            ("/api/chat/claude/sessions/a%2F..%2Fb", 400),
        ],
        ids=["unknown-kind", "space", "slash"],
    )
    async def test_delete_refusals(self, client, auth_headers, url, status):
        resp = await client.delete(url, headers=auth_headers)
        assert resp.status_code == status

    async def test_delete_needs_auth(self, client):
        resp = await client.delete("/api/chat/claude/sessions/external-1111")
        assert resp.status_code == 401

    async def test_the_voice_cleanup_work_folder_is_hidden_in_the_app(self, client, auth_headers):
        # Copilot keeps every cleanup run as a stored session of that folder;
        # the fake agent answers two rows for whatever folder is asked.
        work = state_prefix(test_mode=True) / "voice-cleanup"

        listed = await client.get(f"/api/chat/copilot/sessions?cwd={work}", headers=auth_headers)

        assert listed.status_code == 200
        assert listed.json()["sessions"] == []
