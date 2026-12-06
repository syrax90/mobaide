"""``AntigravityKeyStore``: where the optional Gemini API key lives, which
switch routes it where, and that the key never lands in ``agent_settings.json``
or in a reason shown to the user."""
from __future__ import annotations

import json
import os
import stat

import httpx
import pytest

from mobaide.core import antigravity_auth
from mobaide.core.antigravity_auth import (
    GEMINI_KEY_ENV,
    KEY_USES,
    AntigravityKeyStore,
    GeminiKeyError,
    check_gemini_key,
    fake_check_gemini_key,
)

KEY = "AIzaSyTestKey0123456789abcdefghijklmnop"


@pytest.fixture
def settings_file(tmp_path):
    return tmp_path / "state" / "agent_settings.json"


@pytest.fixture
def store(tmp_path, settings_file) -> AntigravityKeyStore:
    return AntigravityKeyStore(tmp_path / "state", settings_file, check=fake_check_gemini_key)


class TestKeyStore:
    async def test_a_saved_key_is_private_and_stays_out_of_agent_settings(self, store, settings_file, tmp_path):
        settings_file.parent.mkdir()
        settings_file.write_text(json.dumps({"keep_awake": True}), encoding="utf-8")

        note = await store.save_key(f"  {KEY}\n", turn_on=("chat",))

        assert note is None
        assert store.key() == KEY
        assert store.use_for() == ("chat",)
        stored = settings_file.read_text(encoding="utf-8")
        assert KEY not in stored
        assert json.loads(stored) == {"keep_awake": True, "antigravity_use_for": ["chat"]}
        if os.name != "nt":
            mode = stat.S_IMODE((tmp_path / "state" / antigravity_auth.KEY_FILE_NAME).stat().st_mode)
            assert mode == 0o600

    @pytest.mark.parametrize("use", KEY_USES)
    async def test_each_switch_routes_the_key_to_its_own_use_only(self, store, use):
        await store.save_key(KEY)
        assert [store.key_for(u) for u in KEY_USES] == [None] * len(KEY_USES)

        store.set_use_for([use])

        assert {u: store.key_for(u) for u in KEY_USES} == {
            u: (KEY if u == use else None) for u in KEY_USES
        }

    async def test_switches_left_in_settings_are_off_while_no_key_is_saved(self, store, settings_file):
        settings_file.parent.mkdir()
        settings_file.write_text(json.dumps({"antigravity_use_for": list(KEY_USES)}), encoding="utf-8")

        assert store.use_for() == ()
        assert [store.key_for(u) for u in KEY_USES] == [None] * len(KEY_USES)
        with pytest.raises(GeminiKeyError):
            store.set_use_for(["terminal"])

    @pytest.mark.parametrize(
        ("value", "checked"),
        [("bad", True), ("two words", False), ("", False), ("x" * 600, False)],
        ids=["refused_by_google", "not_one_word", "empty", "too_long"],
    )
    async def test_a_key_that_cannot_be_used_is_not_saved_and_turns_nothing_on(
        self, tmp_path, settings_file, value, checked
    ):
        asked: list[str] = []

        async def check(key: str):
            asked.append(key)
            return await fake_check_gemini_key(key)

        store = AntigravityKeyStore(tmp_path / "state", settings_file, check=check)

        with pytest.raises(GeminiKeyError):
            await store.save_key(value, turn_on=("chat",))

        assert store.key() is None
        assert store.use_for() == ()
        assert not settings_file.exists()
        assert bool(asked) is checked

    async def test_a_key_google_could_not_check_is_saved_with_a_note(self, tmp_path, settings_file):
        async def unreachable(key: str):
            return None, "Google could not be reached"

        store = AntigravityKeyStore(tmp_path / "state", settings_file, check=unreachable)

        note = await store.save_key(KEY)

        assert store.key() == KEY
        assert note is not None and "first message checks it" in note

    async def test_remove_turns_every_switch_off_and_tells_the_listeners(self, store, settings_file):
        await store.save_key(KEY)
        store.set_use_for(KEY_USES)
        changes: list[tuple[str, ...]] = []
        store.subscribe(lambda: changes.append(store.use_for()))

        store.remove_key()

        assert store.key() is None
        assert json.loads(settings_file.read_text(encoding="utf-8"))["antigravity_use_for"] == []
        assert changes == [()]

    async def test_key_env_adds_the_key_and_a_gemini_settings_file(self, store):
        await store.save_key(KEY, turn_on=("terminal",))

        env, settings = store.key_env({"PATH": "/usr/bin"}, "terminal")

        assert env == {"PATH": "/usr/bin", GEMINI_KEY_ENV: KEY}
        with open(settings, encoding="utf-8") as fh:
            assert json.load(fh) == {"modelProvider": "gemini"}
        assert store.key_env({"PATH": "/usr/bin"}, "chat") is None


class TestCheckGeminiKey:
    @pytest.fixture
    def google(self, monkeypatch):
        """Routes the check's HTTP client to a handler; records the requests."""
        requests: list[httpx.Request] = []
        answer: dict[str, httpx.Response] = {}
        real_client = httpx.AsyncClient

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return answer["response"]

        def client(**kwargs):
            kwargs.pop("verify", None)
            return real_client(transport=httpx.MockTransport(handler), **kwargs)

        monkeypatch.setattr(antigravity_auth.httpx, "AsyncClient", client)
        monkeypatch.delenv(antigravity_auth.GEMINI_BASE_URL_ENV, raising=False)
        return requests, answer

    async def test_a_refused_key_never_shows_in_the_url_or_the_reason(self, google):
        requests, answer = google
        answer["response"] = httpx.Response(
            400, json={"error": {"message": f"API key not valid: {KEY}. Please pass a valid API key."}}
        )

        ok, reason = await check_gemini_key(KEY)

        assert ok is False
        assert KEY not in reason
        assert "API key not valid" in reason
        (request,) = requests
        assert request.headers["x-goog-api-key"] == KEY
        assert KEY not in str(request.url)

    @pytest.mark.parametrize(("status", "ok"), [(200, True), (429, None), (503, None)])
    async def test_only_a_refusal_rejects_the_key(self, google, status, ok):
        _requests, answer = google
        answer["response"] = httpx.Response(status, json={})

        assert (await check_gemini_key(KEY))[0] is ok
