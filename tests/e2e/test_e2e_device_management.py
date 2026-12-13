"""End-to-end tests of device management (PROTOCOL.md, proto-v8: "Secure
channel device management", "Secure channel device approval", "Secure channel
approval ticket" and "Secure channel order queue").

The real relay and the real agent run as subprocesses; the devices are the
mock client on ``mobaide.secure_channel``.
"""
from __future__ import annotations

import asyncio
import base64
import sys
import time

import pytest

from mobaide.secure_channel.device_link import (
    DeviceLinkError,
    LinkedAgent,
    LinkedAgents,
    b64url_encode,
    encode_approval_code,
    new_link_secret,
    seal_linked_agents,
)
from mobaide.secure_channel.noise import KeyPair
from mock_mobile_client import MockDevice, SecureChannelClosed, SecureOpenRefused

pytestmark = pytest.mark.timeout(180)

AGENT_OFFLINE_FOR_A_MOMENT = 4012
# The relay's server shuts the socket right after its close frame. When the
# device's first message is still unread there, the socket resets, and Windows
# drops the close frame that the device had received: the device sees 1006.
OFFLINE_CLOSE_CODES = (
    {AGENT_OFFLINE_FOR_A_MOMENT, 1006}
    if sys.platform == "win32"
    else {AGENT_OFFLINE_FOR_A_MOMENT}
)
DEVICE_NOT_ENROLLED = 4022
APPROVAL_REFUSED = 4023
OPEN_REFUSED = 4024
DEVICES = "/api/secure/devices"
REMOVE = "/api/secure/devices/remove"
SETTINGS = "/api/secure/settings"


def _listed(client, device, agent_id: str, token: str) -> dict:
    response = asyncio.run(client.secure_request(device, agent_id, token, "GET", DEVICES))
    assert response.status == 200, response
    return {record["device_key"]: record for record in response.body["devices"]}


def _wait_offline(client, agent_id: str, timeout: float = 45.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not any(a["agent_id"] == agent_id and a.get("online") for a in client.list_agents()):
            return
        time.sleep(0.25)
    raise TimeoutError(f"agent {agent_id} still online after {timeout}s")


def _approve(client, agent_id: str, approver, approver_token: str, device):
    """The whole approval of ``device`` by ``approver``: the add order, the
    sealed keys at the relay, and the new device opening them."""
    code = client.request_approval(device)
    code_text = encode_approval_code(code)
    added = asyncio.run(
        client.secure_request(
            approver, agent_id, approver_token, "POST", DEVICES, client.add_order(code_text)
        )
    )
    sealed = client.seal_for(code_text, approver, {agent_id: "sent"})
    assert client.put_sealed(code.link_id, sealed).status_code == 204
    return added, client.receive_approval(device, code)


def _approve_by_ticket(client, agent_id: str, approver, device):
    """The whole approval of ``device`` with an approval ticket: the approving
    device sends nothing to the agent, and the new device gets the ticket in
    the sealed value."""
    code = client.request_approval(device)
    code_text = encode_approval_code(code)
    sealed = client.seal_for(code_text, approver, {agent_id: "ticket"})
    assert client.put_sealed(code.link_id, sealed).status_code == 204
    return client.receive_approval(device, code)


@pytest.mark.parametrize("platform", ["ios", "web"])
def test_a_device_enrolled_through_an_approval_works_until_a_remove_order(e2e_stack, platform):
    client, agent_id, approver = e2e_stack.client, e2e_stack.agent_id, e2e_stack.device
    approver_token = client.mint_mobile_token(agent_id, device=approver)
    device = MockDevice(name=f"e2e-approved-{platform}", platform=platform)
    device_token = client.mint_mobile_token(agent_id, device=device)

    added, linked = _approve(client, agent_id, approver, approver_token, device)
    record = _listed(client, approver, agent_id, approver_token)[device.key.public_key.hex()]

    async def use_then_remove():
        listed = await client.secure_request(device, agent_id, device_token, "GET", "/api/sessions")
        events = await client.secure_connect(device, agent_id, "events", device_token)
        removed = await client.secure_request(
            approver, agent_id, approver_token, "POST", REMOVE,
            {"device_id": device.device_id, "ordered_at": int(time.time())},
        )
        close_code = await events.wait_closed()
        with pytest.raises(SecureOpenRefused) as refused:
            await client.secure_connect(device, agent_id, "requests", device_token)
        return listed, removed, close_code, refused.value

    listed, removed, close_code, refused = asyncio.run(use_then_remove())

    assert added.status == 201
    assert device.pinned[agent_id] == approver.pinned[agent_id]
    assert (linked.approved_by_name, [a.agent_id for a in linked.agents]) == (
        approver.name, [agent_id],
    )
    assert (record["added_by"], record["approved_by"], record["platform"]) == (
        "approval", approver.key.public_key.hex(), platform,
    )
    assert listed.status == 200
    assert (removed.status, removed.body) == (200, {"removed": 1})
    assert close_code == DEVICE_NOT_ENROLLED
    assert (refused.error, refused.close_code) == ("device_not_enrolled", DEVICE_NOT_ENROLLED)
    assert device.key.public_key.hex() not in _listed(client, approver, agent_id, approver_token)


def test_an_approved_browser_is_closed_and_refused_once_browsers_are_refused(e2e_stack):
    client, agent_id, approver = e2e_stack.client, e2e_stack.agent_id, e2e_stack.device
    approver_token = client.mint_mobile_token(agent_id, device=approver)
    browser = MockDevice(name="e2e-approved-browser-refused", platform="web")
    browser_token = client.mint_mobile_token(agent_id, device=browser)
    _approve(client, agent_id, approver, approver_token, browser)

    async def refuse_browsers_while_open():
        events = await client.secure_connect(browser, agent_id, "events", browser_token)
        setting = await client.secure_request(
            approver, agent_id, approver_token, "PUT", SETTINGS, {"refuse_browsers": True}
        )
        try:
            close_code = await events.wait_closed()
            with pytest.raises(SecureOpenRefused) as refused:
                await client.secure_connect(browser, agent_id, "requests", browser_token)
        finally:
            # The agent serves the other tests of the session.
            await client.secure_request(
                approver, agent_id, approver_token, "PUT", SETTINGS, {"refuse_browsers": False}
            )
        return setting, close_code, refused.value

    setting, close_code, refused = asyncio.run(refuse_browsers_while_open())

    assert (setting.status, setting.body) == (200, {"refuse_browsers": True, "strict_mode": False})
    assert close_code == OPEN_REFUSED
    assert (refused.error, refused.close_code) == ("browsers_refused", OPEN_REFUSED)


@pytest.mark.parametrize("attack", ["supplied", "changed"])
def test_a_sealed_value_that_the_relay_supplied_or_changed_is_refused_and_pins_nothing(
    e2e_stack, attack
):
    client, agent_id, approver = e2e_stack.client, e2e_stack.agent_id, e2e_stack.device
    phone = MockDevice(name=f"e2e-phone-{attack}", platform="android")
    code = client.request_approval(phone)
    code_text = encode_approval_code(code)

    if attack == "supplied":
        # The relay knows the link ID and the device key, never the link
        # secret: it seals a key of its own choice with a secret of its own.
        sealed = seal_linked_agents(
            LinkedAgents(
                approver.name,
                approver.platform,
                (LinkedAgent(agent_id, KeyPair.generate().public_key.hex(), "sent"),),
            ),
            link_secret=new_link_secret(),
            link_id=code.link_id,
            device_key=phone.key.public_key,
        )
    else:
        honest = client.seal_for(code_text, approver, {agent_id: "sent"})
        raw = bytearray(base64.urlsafe_b64decode(honest + "=" * (-len(honest) % 4)))
        raw[-20] ^= 0x01
        sealed = b64url_encode(bytes(raw))
    assert client.put_sealed(code.link_id, sealed).status_code == 204

    with pytest.raises(DeviceLinkError):
        client.receive_approval(phone, code)

    assert phone.pinned == {}


def test_the_relay_cannot_add_a_device_or_change_the_setting(e2e_stack):
    client, agent_id, approver = e2e_stack.client, e2e_stack.agent_id, e2e_stack.device
    approver_token = client.mint_mobile_token(agent_id, device=approver)
    stranger = MockDevice(name="e2e-relay-made-device", platform="web")
    stranger.pinned[agent_id] = approver.pinned[agent_id]
    # The relay can mint a token for any device of the account.
    token = client.mint_mobile_token(agent_id, device=stranger)
    order = {
        "device_key": stranger.key.public_key.hex(),
        "name": stranger.name,
        "platform": stranger.platform,
        "device_id": stranger.device_id,
    }

    add = client.proxy_request(agent_id, token, "POST", DEVICES, order)
    setting = client.proxy_request(agent_id, token, "PUT", SETTINGS, {"refuse_browsers": True})
    listing = client.proxy_request(agent_id, token, "GET", DEVICES)

    assert [add.status_code, setting.status_code, listing.status_code] == [404, 404, 404]
    assert stranger.key.public_key.hex() not in _listed(client, approver, agent_id, approver_token)
    with pytest.raises(SecureOpenRefused) as refused:
        asyncio.run(client.secure_connect(stranger, agent_id, "requests", token))
    assert refused.value.error == "device_not_enrolled"


def test_the_agent_list_says_that_the_agent_takes_device_orders(e2e_stack):
    """Clients send and queue no order to an agent whose list entry lacks
    this flag (PROTOCOL.md, "Secure channel device management", Capability)."""
    listed = {a["agent_id"]: a for a in e2e_stack.client.list_agents()}

    assert listed[e2e_stack.agent_id]["supports_device_orders"] is True


def test_an_add_order_for_an_offline_agent_is_accepted_at_the_next_connection(
    e2e_stack, spawn_agent
):
    client = e2e_stack.client
    approver = MockDevice(name="e2e-offline-approver")
    agent = spawn_agent("e2e-offline-orders", claimed_by=approver)
    approver_token = client.mint_mobile_token(agent.agent_id, device=approver)
    asyncio.run(
        client.enrol(approver, e2e_stack.enrolment_code(agent.prefix), mobile_token=approver_token)
    )
    phone = MockDevice(name="e2e-phone-for-offline", platform="android")
    phone_token = client.mint_mobile_token(agent.agent_id, device=phone)

    agent._stop()
    _wait_offline(client, agent.agent_id)
    code = client.request_approval(phone)
    code_text = encode_approval_code(code)
    order = client.add_order(code_text)
    # The order does not reach the agent: the approving device keeps it with
    # its request ID, and seals the key with the order marked "queued".
    with pytest.raises(SecureChannelClosed) as offline:
        asyncio.run(
            client.secure_request(
                approver, agent.agent_id, approver_token, "POST", DEVICES, order,
                request_id="queued-add-order-1",
            )
        )
    assert client.put_sealed(
        code.link_id, client.seal_for(code_text, approver, {agent.agent_id: "queued"})
    ).status_code == 204
    linked = client.receive_approval(phone, code)

    agent.log_path = agent._boot()
    client.wait_agent_online(agent.agent_id)
    with pytest.raises(SecureOpenRefused) as before_the_order:
        asyncio.run(client.secure_connect(phone, agent.agent_id, "requests", phone_token))
    # The approving device's next connection sends the queue.
    sent = asyncio.run(
        client.secure_request(
            approver, agent.agent_id, approver_token, "POST", DEVICES, order,
            request_id="queued-add-order-1",
        )
    )
    listed = asyncio.run(
        client.secure_request(phone, agent.agent_id, phone_token, "GET", "/api/sessions")
    )

    assert offline.value.code in OFFLINE_CLOSE_CODES
    assert [(a.agent_id, a.order) for a in linked.agents] == [(agent.agent_id, "queued")]
    assert before_the_order.value.error == "device_not_enrolled"
    assert sent.status == 201
    assert listed.status == 200


def test_an_add_order_that_waited_while_the_device_was_removed_is_refused(e2e_stack):
    """The queue race of "Removal records": an add order waits in the queue of
    the approving device (the relay can also hold that device back), and
    meanwhile another device removes the new device from the account. When
    the add order arrives at last, it must not bring the device back."""
    client, agent_id, approver = e2e_stack.client, e2e_stack.agent_id, e2e_stack.device
    approver_token = client.mint_mobile_token(agent_id, device=approver)
    remover = MockDevice(name="e2e-remover", platform="ios")
    remover_token = client.mint_mobile_token(agent_id, device=remover)
    asyncio.run(client.enrol(remover, e2e_stack.enrolment_code(), mobile_token=remover_token))
    phone = MockDevice(name="e2e-phone-removed-meanwhile", platform="android")
    phone_token = client.mint_mobile_token(agent_id, device=phone)

    code = client.request_approval(phone)
    code_text = encode_approval_code(code)
    # The approving device keeps the order with the time the user approved.
    late_add = {**client.add_order(code_text), "ordered_at": int(time.time())}
    assert client.put_sealed(
        code.link_id, client.seal_for(code_text, approver, {agent_id: "queued"})
    ).status_code == 204
    client.receive_approval(phone, code)
    # The account device removal sends a remove order by device ID.
    removed = asyncio.run(
        client.secure_request(
            remover, agent_id, remover_token, "POST", REMOVE,
            {"device_id": phone.device_id, "ordered_at": int(time.time())},
        )
    )
    # The queue of the approving device goes out at its next connection.
    sent = asyncio.run(
        client.secure_request(
            approver, agent_id, approver_token, "POST", DEVICES, late_add,
            request_id="queued-late-add-1",
        )
    )
    with pytest.raises(SecureOpenRefused) as refused:
        asyncio.run(client.secure_connect(phone, agent_id, "requests", phone_token))

    assert (removed.status, removed.body) == (200, {"removed": 0})
    assert (sent.status, sent.body) == (409, {"detail": "device_removed_later"})
    assert refused.value.error == "device_not_enrolled"
    assert phone.key.public_key.hex() not in _listed(client, approver, agent_id, approver_token)


def test_a_ticket_enrols_the_new_device_at_a_computer_that_was_offline_at_the_approval(
    e2e_stack, spawn_agent
):
    """The approving device makes the ticket while the computer is off and
    does nothing more: it opens no connection and keeps no add order. The new
    device enrols by itself when the computer is back."""
    client = e2e_stack.client
    approver = MockDevice(name="e2e-ticket-approver")
    agent = spawn_agent("e2e-offline-ticket", claimed_by=approver)
    approver_token = client.mint_mobile_token(agent.agent_id, device=approver)
    asyncio.run(
        client.enrol(approver, e2e_stack.enrolment_code(agent.prefix), mobile_token=approver_token)
    )
    phone = MockDevice(name="e2e-phone-with-ticket", platform="ios")
    phone_token = client.mint_mobile_token(agent.agent_id, device=phone)
    # A phone makes a ticket only for an agent whose list entry has this flag.
    listed_agent = {a["agent_id"]: a for a in client.list_agents()}[agent.agent_id]

    agent._stop()
    _wait_offline(client, agent.agent_id)
    linked = _approve_by_ticket(client, agent.agent_id, approver, phone)
    held = dict(phone.tickets)
    agent.log_path = agent._boot()
    client.wait_agent_online(agent.agent_id)
    sessions = asyncio.run(
        client.secure_request(phone, agent.agent_id, phone_token, "GET", "/api/sessions")
    )
    record = _listed(client, phone, agent.agent_id, phone_token)[phone.key.public_key.hex()]

    assert listed_agent["supports_approval_tickets"] is True
    assert [(a.agent_id, a.order) for a in linked.agents] == [(agent.agent_id, "ticket")]
    assert held.keys() == {agent.agent_id}
    assert sessions.status == 200
    assert (record["added_by"], record["approved_by"], record["platform"], record["name"]) == (
        "approval", approver.key.public_key.hex(), "ios", phone.name,
    )
    # The first open result ok used the ticket up on the device.
    assert phone.tickets == {}


@pytest.mark.parametrize(
    ("removed", "reason"),
    [("new_device", "device_removed_later"), ("approver", "approver_not_enrolled")],
)
def test_a_ticket_from_before_a_removal_is_refused_with_its_reason(e2e_stack, removed, reason):
    """The user removes the new device from the account, or the device that
    approved it, before the new device reached the computer. Its ticket must
    not enrol it then."""
    client, agent_id, owner = e2e_stack.client, e2e_stack.agent_id, e2e_stack.device
    owner_token = client.mint_mobile_token(agent_id, device=owner)
    approver = MockDevice(name=f"e2e-ticket-approver-{removed}", platform="ios")
    approver_token = client.mint_mobile_token(agent_id, device=approver)
    asyncio.run(client.enrol(approver, e2e_stack.enrolment_code(), mobile_token=approver_token))
    phone = MockDevice(name=f"e2e-ticket-phone-{removed}", platform="android")
    phone_token = client.mint_mobile_token(agent_id, device=phone)

    _approve_by_ticket(client, agent_id, approver, phone)
    target = phone if removed == "new_device" else approver
    removal = asyncio.run(
        client.secure_request(
            owner, agent_id, owner_token, "POST", REMOVE,
            {"device_id": target.device_id, "ordered_at": int(time.time())},
        )
    )
    with pytest.raises(SecureOpenRefused) as refused:
        asyncio.run(client.secure_connect(phone, agent_id, "requests", phone_token))
    # The device deleted the refused ticket and comes without one.
    with pytest.raises(SecureOpenRefused) as without_the_ticket:
        asyncio.run(client.secure_connect(phone, agent_id, "requests", phone_token))

    assert (removal.status, removal.body) == (200, {"removed": int(removed == "approver")})
    assert (refused.value.error, refused.value.reason, refused.value.close_code) == (
        "approval_refused", reason, APPROVAL_REFUSED,
    )
    assert phone.tickets == {}
    assert (without_the_ticket.value.error, without_the_ticket.value.close_code) == (
        "device_not_enrolled", DEVICE_NOT_ENROLLED,
    )
    assert phone.key.public_key.hex() not in _listed(client, owner, agent_id, owner_token)
