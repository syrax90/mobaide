"""Agent management service — user-owned agent lifecycle."""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from ..relay.routing import WS_CLOSE_AGENT_TRANSIENT_OFFLINE, broadcast_user_event

if TYPE_CHECKING:
    from ..db.database import Database
    from ..relay.routing import RoutingTable

logger = logging.getLogger(__name__)

EVENT_ORDER_UPDATED = "agent_order.updated"


class AgentService:
    """Business logic for user-owned agent CRUD operations."""

    def __init__(self, db: Database, routing: RoutingTable) -> None:
        self._db = db
        self._routing = routing

    async def create_agent(self, name: str, owner_user_id: str) -> tuple[str, str]:
        """Create a new agent owned by the given user.

        Returns (agent_id, raw_token). Raises ValueError if the owner is an
        admin — admins never own agents.
        """
        owner = await self._db.get_user_by_id(owner_user_id)
        if owner is not None and owner["role"] == "admin":
            raise ValueError("Admin accounts cannot own agents")
        agent_id, raw_token = await self._db.register_agent(name, owner_user_id)
        logger.info(
            "agent.created agent_id=%s owner=%s name=%s",
            agent_id, owner_user_id, name,
        )
        return agent_id, raw_token

    async def list_user_agents(self, user_id: str) -> list[dict]:
        """List agents owned by a user, enriched with online status."""
        agents = await self._db.list_agents_for_user(user_id)
        for agent in agents:
            agent["online"] = self._routing.is_agent_online(agent["agent_id"])
            # The live tunnel decides the mode of an online agent; the stored
            # value serves an offline one.
            conn = self._routing.get_agent(agent["agent_id"])
            if conn is not None:
                agent["strict_mode"] = conn.strict_mode
        return agents

    async def set_agent_order(self, user_id: str, agent_ids: list[str]) -> list[dict]:
        """Store the user's order of their agents and return the list in it.

        A change is pushed as ``agent_order.updated`` to every device of the
        user, with the whole new order, so the other apps re-sort at once."""
        before = [a["agent_id"] for a in await self._db.list_agents_for_user(user_id)]
        await self._db.set_agent_order(user_id, agent_ids)
        agents = await self.list_user_agents(user_id)
        after = [a["agent_id"] for a in agents]
        if after != before:
            broadcast_user_event(
                self._routing, user_id, EVENT_ORDER_UPDATED, {"agent_ids": after}
            )
            logger.info("agent_order.updated user=%s agents=%d", user_id, len(after))
        return agents

    async def reregister_agent(self, agent_id: str, user_id: str) -> str:
        """Regenerate agent credentials. Only the owner may call this.

        A live tunnel authenticated with the old token is dropped, so the old
        token stops working at once, as the clients promise. 4012, not 4010:
        the agent is expected back with the new token, and the mobile sockets
        closed with it must keep reconnecting.

        Raises ValueError if the user is not the owner.
        """
        if not await self._db.is_agent_owner(agent_id, user_id):
            raise ValueError("Not the owner of this agent")
        raw_token = await self._db.reregister_agent(agent_id)
        closed = await self._routing.disconnect_agent(
            agent_id, WS_CLOSE_AGENT_TRANSIENT_OFFLINE, "credentials_rotated"
        )
        logger.info(
            "agent.reregistered agent_id=%s by_user=%s sockets_closed=%d",
            agent_id, user_id, closed,
        )
        return raw_token

    async def delete_agent(
        self,
        agent_id: str,
        user_id: str,
        *,
        as_admin: bool = False,
        uninstall: bool = False,
    ) -> None:
        """Delete an agent with full cascade and tear down live sockets.

        Owner path (``as_admin=False``) requires ``user_id`` to own the
        agent and raises ``ValueError`` otherwise. Admin path
        (``as_admin=True``) bypasses the ownership check so the dashboard
        can revoke any agent regardless of owner; ``user_id`` is still
        recorded in the audit log as the actor.

        Live sockets are torn down via
        ``RoutingTable.disconnect_agent`` which sends the standard
        ``{"reason": "admin_revoked"}`` text frame before each
        ``close(4010)`` (mirrors ``delete_user``).

        ``uninstall=True`` sends a live agent an ``agent_uninstall`` frame
        before the close. The request is recorded first, so an offline agent
        (or one that loses the frame) gets it at its next connect.
        """
        if not as_admin and not await self._db.is_agent_owner(agent_id, user_id):
            raise ValueError("Not the owner of this agent")

        from ..relay.routing import AGENT_UNINSTALL_TYPE, WS_CLOSE_ADMIN_REVOKED

        if uninstall:
            await self._db.record_uninstall_request(agent_id)
            await self._routing.disconnect_agent(
                agent_id,
                WS_CLOSE_ADMIN_REVOKED,
                "admin_revoked",
                agent_control={"type": AGENT_UNINSTALL_TYPE},
                agent_reason_code="agent_uninstalled",
            )
        else:
            await self._routing.disconnect_agent(
                agent_id, WS_CLOSE_ADMIN_REVOKED, "admin_revoked"
            )
        await self._db.delete_agent(agent_id)
        logger.info(
            "agent.deleted agent_id=%s by_user=%s as_admin=%s uninstall=%s",
            agent_id, user_id, as_admin, uninstall,
        )
