package com.mobaide.app.data.repository

import com.mobaide.app.data.auth.DeviceIdentityStore
import com.mobaide.app.data.auth.UserIdentityStore
import com.mobaide.app.data.auth.requireAccessToken
import com.mobaide.app.data.network.CentralApi
import com.mobaide.app.data.network.dto.AgentSummaryResponse
import com.mobaide.app.data.network.dto.MobileTokenRequest
import com.mobaide.app.data.network.dto.MobileTokenResponse
import com.mobaide.app.data.network.dto.PairingClaimRequest
import com.mobaide.app.data.network.dto.PairingClaimResponse
import com.mobaide.app.data.network.dto.TrustPinResponse
import com.mobaide.app.data.securechannel.isValidAgentId
import java.util.concurrent.atomic.AtomicInteger
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

/**
 * Repository for user-owned agent management via the central server.
 * Caches the agent list in-memory and exposes it as a [StateFlow].
 */
class AgentRepository(
    private val centralApi: CentralApi,
    private val userIdentityStore: UserIdentityStore,
) {
    private val _agents = MutableStateFlow<List<AgentSummaryResponse>>(emptyList())

    // One order save at a time; a save that a later drop replaced is skipped.
    private val orderSaves = Mutex()
    private val orderGeneration = AtomicInteger()

    // Order saves started and not yet settled (see [applyRemoteAgentOrder]).
    private val orderSavesInFlight = AtomicInteger()

    // The order the server last confirmed, which a failed save falls back to
    // when it cannot reload the list (offline).
    @Volatile private var savedOrder: List<String> = emptyList()

    fun observeAgents(): StateFlow<List<AgentSummaryResponse>> = _agents.asStateFlow()

    /**
     * Reads the account's agent list. An answer that lands after a sign-out or
     * an account switch is dropped: it must not put the previous account's
     * computers back into a cache that [clear] emptied.
     */
    suspend fun refreshAgents() {
        val userId = userIdentityStore.getUserId()
        val token = userIdentityStore.requireAccessToken()
        // An agent whose ID is not valid is refused here, where it enters:
        // no row, no pin, no connection, no call.
        val agents = centralApi.listAgents(token).filter { isValidAgentId(it.agent_id) }
        if (userIdentityStore.getUserId() != userId) return
        _agents.value = agents
        savedOrder = agents.map { it.agent_id }
    }

    /**
     * Drops the cached list at the account boundary (sign-out, account switch).
     * A queued order save of the old account is skipped too.
     */
    fun clear() {
        orderGeneration.incrementAndGet()
        _agents.value = emptyList()
        savedOrder = emptyList()
    }

    /**
     * Patch the online flag on a single agent in the cached list, and its
     * protocol version and strict mode when the event carries them: a
     * computer that was just paired or updated is listed with no version or
     * an old one, and the relay sends the event again after a mode change.
     * Idempotent; a no-op if the agent isn't in the cache (e.g. it was
     * just created on another device and we haven't refreshed yet — the
     * next `refreshAgents` call will pick it up).
     */
    fun updateAgentOnline(
        agentId: String,
        online: Boolean,
        protocolVersion: Int? = null,
        strictMode: Boolean? = null,
    ) {
        _agents.update { current ->
            var changed = false
            val next = current.map { a ->
                val version = protocolVersion ?: a.agent_protocol_version
                val strict = strictMode ?: a.strict_mode
                if (a.agent_id == agentId &&
                    (a.online != online || a.agent_protocol_version != version || a.strict_mode != strict)
                ) {
                    changed = true
                    a.copy(online = online, agent_protocol_version = version, strict_mode = strict)
                } else a
            }
            if (changed) next else current
        }
    }

    /**
     * Saves the account's order of its agents, first to last. The cached list
     * takes the new order at once, and the server's answer when it comes.
     * A failed save reloads the list and throws, unless a later drop replaced it.
     */
    suspend fun reorderAgents(agentIds: List<String>) {
        val generation = orderGeneration.incrementAndGet()
        val userId = userIdentityStore.getUserId()
        applyAgentOrder(agentIds)
        orderSavesInFlight.incrementAndGet()
        try {
            orderSaves.withLock {
                fun current() = generation == orderGeneration.get() && userId == userIdentityStore.getUserId()
                // Replaced by a later drop, or queued under an account that has since signed out.
                if (!current()) return
                try {
                    val saved = centralApi.putAgentOrder(userIdentityStore.requireAccessToken(), agentIds)
                        .filter { isValidAgentId(it.agent_id) }
                    if (current()) {
                        _agents.value = saved
                        savedOrder = saved.map { it.agent_id }
                    }
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    if (!current()) return
                    if (runCatching { refreshAgents() }.isFailure) applyAgentOrder(savedOrder)
                    throw e
                }
            }
        } finally {
            orderSavesInFlight.decrementAndGet()
        }
    }

    /**
     * `agent_order.updated` from the server. Skipped while this device saves an
     * order: the echo of an earlier drop would undo a later one for a round
     * trip, and the save in flight writes last on the server anyway.
     */
    fun applyRemoteAgentOrder(agentIds: List<String>) {
        if (orderSavesInFlight.get() > 0) return
        savedOrder = agentIds
        applyAgentOrder(agentIds)
    }

    /**
     * Puts the cached list in the order of [agentIds]. An agent the order does
     * not name goes last; the sort is stable.
     */
    fun applyAgentOrder(agentIds: List<String>) {
        val rank = agentIds.withIndex().associate { (index, id) -> id to index }
        _agents.update { current -> current.sortedBy { rank[it.agent_id] ?: Int.MAX_VALUE } }
    }

    /** Removes [agentId] and its data from the account. Mobaide stays installed on the computer. */
    suspend fun deleteAgent(agentId: String) {
        centralApi.deleteAgent(userIdentityStore.requireAccessToken(), agentId)
        refreshAgents()
    }

    suspend fun getMobileTokensForAgent(
        agentId: String,
        mobileDeviceId: String,
        mobileDeviceName: String?,
    ): MobileTokenResponse {
        requireAgentId(agentId)
        val token = userIdentityStore.requireAccessToken()
        return centralApi.getMobileTokens(
            token,
            agentId,
            MobileTokenRequest(
                mobile_device_id = mobileDeviceId,
                mobile_device_name = mobileDeviceName,
                platform = DeviceIdentityStore.DEVICE_PLATFORM,
            ),
        )
    }

    /**
     * Claim a scanned QR pairing payload. The server creates or
     * transfers the agent row and pushes the credentials directly to the
     * agent over its pairing WebSocket. Refreshes the agent list on
     * success; the new agent appears within one round-trip.
     *
     * The refresh is best-effort, matching iOS: the claim has already landed
     * server-side, so a transient list fetch failure must not report a pairing
     * that succeeded as failed.
     */
    suspend fun claimAgentByPairing(
        nonce: String,
        trustKeyFp: String,
        mobileDeviceId: String,
        mobileDeviceName: String?,
        hostnameHint: String?,
        friendlyName: String?,
    ): PairingClaimResponse {
        val token = userIdentityStore.requireAccessToken()
        val response = centralApi.claimAgentByPairing(
            token,
            PairingClaimRequest(
                nonce = nonce,
                trust_key_fp = trustKeyFp,
                mobile_device_id = mobileDeviceId,
                mobile_device_name = mobileDeviceName,
                platform = DeviceIdentityStore.DEVICE_PLATFORM,
                hostname_hint = hostnameHint,
                friendly_name = friendlyName,
            ),
        )
        requireAgentId(response.agent_id)
        runCatching { refreshAgents() }
        return response
    }

    private fun requireAgentId(agentId: String) {
        if (!isValidAgentId(agentId)) throw IllegalStateException("The server sent a computer ID that is not valid.")
    }

    suspend fun getTrustPin(): TrustPinResponse =
        centralApi.getTrustPin(userIdentityStore.requireAccessToken())
}
