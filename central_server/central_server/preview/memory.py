"""What previews hold in the memory of the relay, for each account and in all.

The relay is one process for every terminal and chat session, and both ends of
a preview can be slow, by accident or on purpose. So each byte of a preview that
waits here for one of them counts in the account of the agent's owner and in
the total:

* At its own mark an account waits: its browser sockets are not read, and its
  streams get no new credit. When bytes on their way to an agent are part of the
  reason, the streams get some (``_return_credit``). Nothing is reset.
* When the total stays above the mark of the relay, the account that holds the
  most loses its streams, then the next one, until the total is below the mark.

What uvicorn holds before the relay code sees it (one message of each browser
socket) cannot count here; the number of WebSockets of an account bounds it.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Iterator
from typing import TYPE_CHECKING

from .streams import FAIL_RELAY_FULL

if TYPE_CHECKING:
    from ..ws_protocol import Connection
    from .streams import RelayStream

logger = logging.getLogger(__name__)

# How long the total stays above the mark of the relay before an account loses
# its streams, and the time those get to end before the next account is chosen.
RELAY_FULL_SECONDS = 10.0
RELAY_FULL_STEP_SECONDS = 1.0
# At its mark an account still takes browser messages up to this size, as far
# over the mark as one large message can take it anyway. uvicorn sees no pong
# behind a message that waits, so an HMR socket would close after 40 s because
# of another tab.
SMALL_MESSAGE = 4096
SPARE_FOR_SMALL = 16 * 1024 * 1024


class Hold:
    """The bytes of one holder, such as one message."""

    __slots__ = ("_account", "_for_agent", "size")

    def __init__(self, account: Account, *, for_agent: bool) -> None:
        self._account = account
        self._for_agent = for_agent
        self.size = 0

    def add(self, size: int) -> None:
        self.size += size
        self._account.count(size, for_agent=self._for_agent)

    def remove(self, size: int) -> None:
        self.add(-size)

    def clear(self) -> None:
        self.remove(self.size)

    def take(self, other: Hold) -> None:
        """Take over the bytes of another holder. The count of the account does
        not move: a dip would give out the credit that waits."""
        self.size += other.size
        other.size = 0


class Account:
    """The previews of one user, over all agents."""

    def __init__(self, memory: PreviewMemory, user_id: str) -> None:
        self._memory = memory
        self.user_id = user_id
        self.held = 0
        # The part of it on its way to an agent.
        self._for_agents = 0
        self.requests = 0
        # Header bytes of the requests that have no stream yet.
        self.waiting = 0
        self.upgraded = 0
        self._upgrades = asyncio.Semaphore(memory.upgrades_per_account)
        self._room = asyncio.Event()
        # Streams whose credit stays here while the account is at its mark.
        self._withheld: dict[RelayStream, None] = {}
        self._finishing: RelayStream | None = None
        self.streams: set[RelayStream] = set()
        self.connections: set[Connection] = set()

    @property
    def full(self) -> bool:
        return self.held >= self._memory.account_mark

    def takes(self, size: int) -> bool:
        """Whether there is room for a browser message of this size."""
        spare = SPARE_FOR_SMALL if size <= SMALL_MESSAGE else 0
        return self.held < self._memory.account_mark + spare

    async def room(self) -> None:
        while self.full:
            self._room.clear()
            await self._room.wait()

    def hold(self, *, for_agent: bool = False) -> Hold:
        return Hold(self, for_agent=for_agent)

    def count(self, size: int, *, for_agent: bool) -> None:
        was_full = self.full
        self.held += size
        if for_agent:
            self._for_agents += size
        if self.full and not was_full:
            self._memory.account_waits += 1
        elif was_full and not self.full:
            self._room.set()
        self._return_credit()
        self._memory.count(self, size)

    def withhold(self, stream: RelayStream) -> None:
        self._withheld[stream] = None
        self._return_credit()

    def forget(self, stream: RelayStream) -> None:
        self._withheld.pop(stream, None)
        if self._finishing is stream:
            self._finishing = None
            self._return_credit()

    def _return_credit(self) -> None:
        """A dev server can wait until its answer is out before it reads more. So
        credit that waits must not be what keeps the bytes for the agents here:
        while the account would have room without them, one unfinished message at a
        time gets credit, and what a browser took gives its credit back."""
        if not self._withheld or self.held - self._for_agents >= self._memory.account_mark:
            return
        for stream in list(self._withheld):
            if self.full and stream.in_message:
                if self._finishing is not None:
                    continue
                self._finishing = stream
            del self._withheld[stream]
            stream.give_credit()

    async def take_upgrade(self) -> None:
        """A place for one WebSocket; the caller gives it back."""
        if self._upgrades.locked():
            self._memory.upgrade_waits += 1
        await self._upgrades.acquire()
        self.upgraded += 1

    def give_upgrade(self) -> None:
        self.upgraded -= 1
        self._upgrades.release()

    def drop(self) -> None:
        """End every stream and free what it holds."""
        for stream in list(self.streams):
            stream.drop(FAIL_RELAY_FULL)
        for connection in list(self.connections):
            # The others get a close code.
            if connection.unsent:
                connection.abort()


class PreviewMemory:
    def __init__(self, *, account_mark: int, total_mark: int, upgrades_per_account: int) -> None:
        self.account_mark = account_mark
        self.total_mark = total_mark
        self.upgrades_per_account = upgrades_per_account
        self.held = 0
        self.held_peak = 0
        self.account_peak = 0
        self.account_waits = 0
        self.upgrade_waits = 0
        self.relay_full_resets = 0
        self._accounts: dict[str, Account] = {}
        self._full_timer: asyncio.TimerHandle | None = None

    @property
    def upgraded(self) -> int:
        return sum(account.upgraded for account in self._accounts.values())

    @contextlib.contextmanager
    def account(self, user_id: str) -> Iterator[Account]:
        """The account, for the time of one request."""
        account = self._accounts.get(user_id)
        if account is None:
            account = self._accounts[user_id] = Account(self, user_id)
        account.requests += 1
        try:
            yield account
        finally:
            account.requests -= 1
            self._forget_idle(account)

    def _forget_idle(self, account: Account) -> None:
        # A frame on its way to the agent can outlive its request, and then the
        # entry can already be a new one.
        if (
            not account.requests
            and not account.held
            and self._accounts.get(account.user_id) is account
        ):
            del self._accounts[account.user_id]

    def count(self, account: Account, size: int) -> None:
        self.held += size
        self.held_peak = max(self.held_peak, self.held)
        self.account_peak = max(self.account_peak, account.held)
        self._forget_idle(account)
        if self.held > self.total_mark:
            if self._full_timer is None:
                self._watch_total(RELAY_FULL_SECONDS)
        elif self._full_timer is not None:
            self.close()

    def _watch_total(self, delay: float) -> None:
        self._full_timer = asyncio.get_running_loop().call_later(delay, self._drop_largest)

    def _drop_largest(self) -> None:
        account = max(self._accounts.values(), key=lambda one: one.held)
        logger.warning(
            "preview.relay_full held_bytes=%d account_bytes=%d streams=%d",
            self.held,
            account.held,
            len(account.streams),
        )
        self.relay_full_resets += len(account.streams)
        # Before the drop: the first bytes that it frees may already end the watch.
        self._watch_total(RELAY_FULL_STEP_SECONDS)
        account.drop()

    def close(self) -> None:
        if self._full_timer is not None:
            self._full_timer.cancel()
            self._full_timer = None
