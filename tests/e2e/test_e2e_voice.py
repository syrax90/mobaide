"""End-to-end voice input over the real relay: enable → ready → dictate →
finish → remove, from the headless mobile client through the central server
to the agent subprocess.

The harness agent runs with ``MOBAIDE_VOICE_FAKE=1``: the
real install state machine, lock and helper worker process run against a
tiny generated model and the deterministic fake engine, so nothing is
downloaded.
"""
from __future__ import annotations

import base64
import time

import pytest

from mobaide.voice.models import VOICE_CAPABILITIES

pytestmark = pytest.mark.timeout(180)

# One second of a constant, clearly voiced 16 kHz PCM16 level.
ONE_SECOND_B64 = base64.b64encode(b"\x10\x27" * 16000).decode()


def _poll(fetch, done, *, timeout: float = 60.0, interval: float = 0.2) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        last = fetch()
        if done(last):
            return last
        if time.monotonic() > deadline:
            raise TimeoutError(f"gave up waiting; last answer: {last!r}")
        time.sleep(interval)


def test_voice_enable_dictate_remove_over_the_relay(e2e_stack):
    app = e2e_stack.app

    def call(method: str, path: str, body: dict | None = None):
        return app.call(method, f"/api/voice/{path}", body)

    version = app.call("GET", "/api/version")
    assert version.status == 200
    assert version.body["capabilities"]["voice"] == VOICE_CAPABILITIES

    status = call("GET", "status")
    assert status.status == 200
    assert status.body["state"] == "not_installed"
    assert status.body["model"]["id"] == "fake-stt"

    refused = call("POST", "dictations", {})
    assert refused.status == 409
    assert refused.body["detail"]["code"] == "voice_not_ready"

    started = call("POST", "install")
    assert started.status == 200
    assert started.body["enabled"] is True

    ready = _poll(
        lambda: call("GET", "status").body,
        lambda s: s["state"] in ("ready", "failed"),
    )
    assert ready["state"] == "ready", ready
    assert ready["speed_factor"] is not None

    created = call("POST", "dictations", {})
    assert created.status == 200
    dictation = created.body["dictation_id"]

    chunk = {"seq": 0, "pcm16_b64": ONE_SECOND_B64}
    first = call("POST", f"dictations/{dictation}/audio", chunk)
    retried = call("POST", f"dictations/{dictation}/audio", chunk)
    assert first.status == retried.status == 200
    assert first.body == retried.body == {"seq": 0, "duration_ms": 1000}

    gap = call("POST", f"dictations/{dictation}/audio", {"seq": 5, "pcm16_b64": ONE_SECOND_B64})
    assert gap.status == 409
    assert gap.body["detail"] == {
        "code": "seq_gap",
        "message": "An earlier audio chunk is missing.",
        "expected_seq": 1,
    }

    result = _poll(
        lambda: call("POST", f"dictations/{dictation}/finish", {"last_seq": 0}).body,
        lambda r: r.get("state") != "transcribing",
    )
    assert result == {
        "dictation_id": dictation,
        "state": "done",
        "text": "fake transcript 1000 ms",
        "duration_ms": 1000,
    }

    deleted = call("DELETE", f"dictations/{dictation}")
    assert deleted.status == 204
    assert deleted.body is None
    gone = call("POST", f"dictations/{dictation}/finish", {"last_seq": 0})
    assert gone.status == 404
    assert gone.body["detail"]["code"] == "dictation_not_found"

    removed = call("DELETE", "model")
    assert removed.status == 200
    assert removed.body["state"] == "not_installed"
    assert call("GET", "status").body["enabled"] is False
