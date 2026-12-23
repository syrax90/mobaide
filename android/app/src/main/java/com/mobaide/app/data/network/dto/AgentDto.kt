package com.mobaide.app.data.network.dto

import kotlinx.serialization.Serializable

/** Represent a listed agent without credentials. Matches server `AgentSummary`. */
@Serializable
data class AgentSummaryResponse(
    val agent_id: String,
    val name: String,
    val online: Boolean,
    val created_at: String,
    val last_seen_at: String? = null,
    /**
     * The build that last connected takes the uninstall order of an enrolled
     * phone on its request channel.
     */
    val supports_uninstall_order: Boolean = false,
    /**
     * The build that last connected takes add and remove orders. False: an
     * approval or an account device removal sends and queues none for it.
     */
    val supports_device_orders: Boolean = false,
    /**
     * The build that last connected reads approval tickets. A hint of the
     * relay: only the agent decides whether a ticket is valid.
     */
    val supports_approval_tickets: Boolean = false,
    /**
     * The wire protocol of the build that last connected, or null when the
     * relay does not know it. A hint only: below 8 it selects the "Update
     * Mobaide on this computer" text.
     */
    val agent_protocol_version: Int? = null,
    /**
     * The build that last connected is in strict mode. A hint of the relay
     * that previews are off: it never selects a route.
     */
    val strict_mode: Boolean = false,
)

/** Body of `PUT /api/agents/order`: every agent of the account, first to last. */
@Serializable
data class AgentOrderRequest(val agent_ids: List<String>)

/** `agent_order.updated`: every agent of the account in the user's new order. */
@Serializable
data class AgentOrderUpdatedPayload(val agent_ids: List<String>)

/** Hold mobile access and refresh tokens for connecting to an agent via relay. */
@Serializable
data class MobileTokenResponse(
    val access_token: String,
    val refresh_token: String,
    val token_type: String = "bearer",
)

/**
 * Body for `POST /api/agents/{agent_id}/token`. Tells the server which
 * per-install device is requesting tokens so the issued JWT's `sub`
 * claim and the refresh-token row are scoped to this device, not the
 * user account.
 */
@Serializable
data class MobileTokenRequest(
    val mobile_device_id: String,
    val mobile_device_name: String? = null,
    val platform: String? = null,
)
