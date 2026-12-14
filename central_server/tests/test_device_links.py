"""The relay side of device approval (PROTOCOL.md, "Secure channel device
approval"): ``/api/device-links`` carries one sealed value from the approving
device to the new device of the same account, and to no other account."""
from __future__ import annotations

import pytest

from central_server.devices.links import (
    LINK_TTL_SECONDS,
    MAX_LINKS_PER_USER,
    DeviceLinkStore,
)

OTHER_EMAIL = "other-links@test.local"
OTHER_PASSWORD = "OtherLinksPass123!"
SEALED = "Db0ZghyDySj9f0YENBdvwKkCSnEr0YA1Qj2Owu_Ch6in"
LINKS = "/api/device-links"


class _Clock:
    def __init__(self) -> None:
        self.now = 1_700_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(app) -> _Clock:
    clock = _Clock()
    app.state.device_links = DeviceLinkStore(clock=clock)
    return clock


@pytest.fixture
async def other_headers(app) -> dict[str, str]:
    await app.state.auth_service.register_user(OTHER_EMAIL, OTHER_PASSWORD)
    _user_id, _role, token, _scheduled = await app.state.auth_service.login_user(
        OTHER_EMAIL, OTHER_PASSWORD
    )
    return {"Authorization": f"Bearer {token}"}


async def _create(client, headers) -> str:
    resp = await client.post(LINKS, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()["link_id"]


async def _state(client, headers, link_id: str):
    resp = await client.get(f"{LINKS}/{link_id}", headers=headers)
    return resp.status_code, resp.json()


class TestDeviceLinks:
    async def test_the_sealed_value_is_left_once_and_read_back_by_the_same_account(
        self, client, clock, api_auth_headers
    ):
        created = await client.post(LINKS, headers=api_auth_headers)
        link_id = created.json()["link_id"]

        waiting = await _state(client, api_auth_headers, link_id)
        sealed = await client.put(
            f"{LINKS}/{link_id}", json={"sealed": SEALED}, headers=api_auth_headers
        )
        second = await client.put(
            f"{LINKS}/{link_id}", json={"sealed": SEALED + "A"}, headers=api_auth_headers
        )
        ready = await _state(client, api_auth_headers, link_id)
        deleted = await client.delete(f"{LINKS}/{link_id}", headers=api_auth_headers)

        assert created.status_code == 201
        assert created.json()["expires_at"] == int(clock.now) + LINK_TTL_SECONDS
        assert waiting == (200, {"status": "waiting"})
        assert sealed.status_code == 204
        # One value per link: a second one would let the relay or a second
        # approver swap the keys after the first.
        assert (second.status_code, second.json()["detail"]) == (409, "link_used")
        assert ready == (200, {"status": "ready", "sealed": SEALED})
        assert deleted.status_code == 204
        assert (await _state(client, api_auth_headers, link_id))[0] == 404

    async def test_another_account_finds_no_link_and_changes_nothing(
        self, client, clock, api_auth_headers, other_headers
    ):
        link_id = await _create(client, api_auth_headers)

        read = await client.get(f"{LINKS}/{link_id}", headers=other_headers)
        sealed = await client.put(
            f"{LINKS}/{link_id}", json={"sealed": SEALED}, headers=other_headers
        )
        deleted = await client.delete(f"{LINKS}/{link_id}", headers=other_headers)

        assert [read.status_code, sealed.status_code] == [404, 404]
        assert deleted.status_code == 204
        assert await _state(client, api_auth_headers, link_id) == (200, {"status": "waiting"})

    async def test_a_link_ends_at_its_expiry(self, client, clock, api_auth_headers):
        link_id = await _create(client, api_auth_headers)

        clock.now += LINK_TTL_SECONDS - 1
        assert (await _state(client, api_auth_headers, link_id))[0] == 200
        clock.now += 1
        late = await client.put(
            f"{LINKS}/{link_id}", json={"sealed": SEALED}, headers=api_auth_headers
        )

        assert late.status_code == 404
        assert (await _state(client, api_auth_headers, link_id))[0] == 404

    async def test_an_account_has_at_most_five_live_links(
        self, client, clock, api_auth_headers, other_headers
    ):
        links = [await _create(client, api_auth_headers) for _ in range(MAX_LINKS_PER_USER)]

        refused = await client.post(LINKS, headers=api_auth_headers)
        theirs = await client.post(LINKS, headers=other_headers)
        await client.put(f"{LINKS}/{links[0]}", json={"sealed": SEALED}, headers=api_auth_headers)
        after_one_was_sealed = await client.post(LINKS, headers=api_auth_headers)
        clock.now += LINK_TTL_SECONDS
        after_expiry = [
            (await client.post(LINKS, headers=api_auth_headers)).status_code
            for _ in range(MAX_LINKS_PER_USER)
        ]

        assert (refused.status_code, refused.json()["detail"]) == (429, "too_many_links")
        assert theirs.status_code == 201
        assert after_one_was_sealed.status_code == 429
        assert after_expiry == [201] * MAX_LINKS_PER_USER

    async def test_a_sealed_link_counts_toward_the_cap_until_the_new_device_deletes_it(
        self, client, clock, api_auth_headers
    ):
        # One account must not fill the relay's memory by sealing each link
        # that it makes.
        links = [await _create(client, api_auth_headers) for _ in range(MAX_LINKS_PER_USER)]
        for link_id in links:
            sealed = await client.put(
                f"{LINKS}/{link_id}", json={"sealed": SEALED}, headers=api_auth_headers
            )
            assert sealed.status_code == 204

        while_sealed = await client.post(LINKS, headers=api_auth_headers)
        await client.delete(f"{LINKS}/{links[0]}", headers=api_auth_headers)
        after_delete = await client.post(LINKS, headers=api_auth_headers)

        assert (while_sealed.status_code, while_sealed.json()["detail"]) == (429, "too_many_links")
        assert after_delete.status_code == 201

    async def test_a_sealed_value_of_the_largest_size_is_kept_whole(
        self, client, clock, api_auth_headers
    ):
        # The keys and the approval tickets of 64 agents do not fit into the
        # 65,536 characters of the limit from before the tickets.
        link_id = await _create(client, api_auth_headers)
        sealed = "A" * 131_072

        resp = await client.put(
            f"{LINKS}/{link_id}", json={"sealed": sealed}, headers=api_auth_headers
        )

        assert resp.status_code == 204
        assert await _state(client, api_auth_headers, link_id) == (
            200, {"status": "ready", "sealed": sealed},
        )

    @pytest.mark.parametrize(
        "sealed",
        ["", SEALED + "=", SEALED[:10] + "+/" + SEALED[12:], "with space", "A" * 131_073, 5],
        ids=["empty", "padding", "standard base64", "space", "too long", "not text"],
    )
    async def test_a_sealed_value_that_is_not_base64url_is_refused_and_the_link_waits(
        self, client, clock, api_auth_headers, sealed
    ):
        link_id = await _create(client, api_auth_headers)

        resp = await client.put(
            f"{LINKS}/{link_id}", json={"sealed": sealed}, headers=api_auth_headers
        )

        assert resp.status_code == 422
        assert await _state(client, api_auth_headers, link_id) == (200, {"status": "waiting"})
