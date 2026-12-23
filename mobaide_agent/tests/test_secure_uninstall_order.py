"""The uninstall order of an enrolled phone (PROTOCOL.md "Unlink and
uninstall"): who may send it, and that the answer goes out before the removal
starts. The removal itself is in ``test_self_uninstall.py``."""
from __future__ import annotations

import asyncio
import json

import pytest

from mobaide.relay import client as relay_client_module
from mobaide.relay import secure_handlers
from mobaide.secure_channel import connections
from mobaide.secure_channel.orders import UNINSTALL_PATH, run_order
from mobaide.secure_channel.state import load_secure_channel_state

from tests.test_secure_handlers import (
    DEVICE_ID,
    _Agent,
    _device_that_confirms_nothing,
    _relay_client,
    _Tunnel,
    _until,
)

_WAIT = 5.0
_ORDER = {"request_id": "r1", "method": "POST", "path": UNINSTALL_PATH}


@pytest.fixture
async def agent(
    relay_config, mock_session_manager, mock_event_bus, mock_broadcaster,
    mock_app_state, tmp_path, monkeypatch,
):
    # Only the device's confirmation or the end of its connection starts the
    # removal, unless a test sets a shorter limit.
    monkeypatch.setattr(relay_client_module, "UNINSTALL_ANSWER_WAIT_SECONDS", 3600.0)
    monkeypatch.setattr(connections, "_DELIVERY_POLL_SECONDS", 0.01)
    state = load_secure_channel_state(tmp_path)
    client = _relay_client(
        relay_config, mock_session_manager, mock_event_bus, mock_broadcaster,
        mock_app_state, state,
    )
    tunnel = _Tunnel()
    client._ws = tunnel
    yield _Agent(client, tunnel, state)
    await client.stop()


@pytest.fixture
def removed(agent) -> asyncio.Event:
    """Set when the agent runs its own removal."""
    removed = asyncio.Event()

    async def remove_agent() -> None:
        removed.set()

    agent.client.set_uninstall_callback(remove_agent)
    return removed


async def _close(agent: _Agent, connection_id: str) -> None:
    """The relay reports that the device closed its connection."""
    notice = {"type": "secure_close", "connection_id": connection_id}
    await agent.client._handle_control(json.dumps(notice).encode(), agent.tunnel)


class TestPhone:
    async def test_the_removal_starts_only_after_the_phone_confirmed_the_answer(
        self, agent, removed
    ):
        phone = await agent.enrolled_device("c1")

        answer = await phone.request(**_ORDER)
        await asyncio.sleep(0.05)
        started_before_the_confirmation = removed.is_set()
        await phone.confirm()
        await asyncio.wait_for(removed.wait(), _WAIT)

        assert answer == {"request_id": "r1", "status": 200, "body": {"uninstalling": True}}
        assert not started_before_the_confirmation
        assert agent.client._stopping is True

    async def test_a_phone_that_confirms_nothing_does_not_stop_the_removal(
        self, agent, removed, monkeypatch
    ):
        monkeypatch.setattr(relay_client_module, "UNINSTALL_ANSWER_WAIT_SECONDS", 0.05)
        phone = await agent.enrolled_device("c1")

        answer = await phone.request(**_ORDER)
        await asyncio.wait_for(removed.wait(), _WAIT)

        assert answer["status"] == 200

    async def test_a_phone_that_goes_away_after_the_answer_does_not_stop_the_removal(
        self, agent, removed
    ):
        phone = await agent.enrolled_device("c1")

        answer = await phone.request(**_ORDER)
        await _close(agent, "c1")
        await asyncio.wait_for(removed.wait(), _WAIT)

        assert answer["status"] == 200

    async def test_a_connection_that_closes_before_the_answer_removes_nothing(
        self, agent, removed, monkeypatch
    ):
        phone = await agent.enrolled_device("c1")
        accepted: list[tuple] = []

        def order(*args, **kwargs):
            accepted.append(run_order(*args, **kwargs))
            return accepted[-1]

        monkeypatch.setattr(secure_handlers, "run_order", order)
        with _device_that_confirms_nothing(agent, monkeypatch):
            # The response of another request fills the outbox, so the answer
            # to the order has to wait.
            await phone.send(json.dumps(
                {"request_id": "f1", "method": "GET", "path": "/api/sessions"}
            ).encode())
            await phone.send(json.dumps(_ORDER).encode())
            await _until(lambda: accepted)
            await _close(agent, "c1")
            await _until(lambda: not agent.client._secure_request_tasks)
        assert accepted == [(200, {"uninstalling": True})]

        assert not removed.is_set()
        assert agent.client._leave_task is None
        assert agent.client._stopping is False

        # The phone takes the order for failed and sends it again.
        again = agent.device("c2", key=phone.key)
        assert await again.open() == {"ok": True}
        assert (await again.request(**_ORDER))["status"] == 200
        await again.confirm()
        await asyncio.wait_for(removed.wait(), _WAIT)

    async def test_an_agent_with_no_install_answers_409_and_keeps_running(self, agent):
        phone = await agent.enrolled_device("c1")

        answer = await phone.request(**_ORDER)

        assert (answer["status"], answer["body"]) == (409, {"detail": "not_installed"})
        assert agent.client._leave_task is None


class TestBrowser:
    async def test_a_browser_is_refused_with_its_own_reason_and_removes_nothing(
        self, agent, removed
    ):
        browser = agent.device("c1")
        # The stored record decides: this browser's hello says android.
        agent.state.devices.enrol(
            device_key=browser.key.public_key.hex(), name="Chrome", platform="web",
            device_id=DEVICE_ID,
        )
        assert await browser.open() == {"ok": True}

        answer = await browser.request(**_ORDER)

        assert (answer["status"], answer["body"]) == (
            403, {"detail": "browsers_cannot_uninstall"},
        )
        assert agent.client._leave_task is None
        assert not removed.is_set()


async def test_another_method_on_the_path_removes_nothing(agent, removed):
    phone = await agent.enrolled_device("c1")

    answer = await phone.request(request_id="r1", method="GET", path=UNINSTALL_PATH)

    assert answer["status"] == 405
    assert agent.client._leave_task is None
