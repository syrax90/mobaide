package com.mobaide.app.data.repository

import com.mobaide.app.data.auth.DeviceIdentityStore
import com.mobaide.app.data.auth.UserIdentityStore
import com.mobaide.app.data.auth.requireAccessToken
import com.mobaide.app.data.network.CentralApi
import com.mobaide.app.data.network.dto.AgentSummaryResponse
import com.mobaide.app.data.network.dto.CreateAgentResponse
import com.mobaide.app.data.network.dto.DeviceCodeConfirmRequest
import com.mobaide.app.data.network.dto.DeviceCodeMintResponse
import com.mobaide.app.data.network.dto.DeviceCodeStatusResponse
import com.mobaide.app.data.network.dto.MobileTokenRequest
import com.mobaide.app.data.network.dto.MobileTokenResponse
import com.mobaide.app.data.network.dto.PairingClaimRequest
import com.mobaide.app.data.network.dto.PairingClaimResponse
import com.mobaide.app.data.network.dto.ReRegisterAgentResponse
import com.mobaide.app.data.network.dto.TrustPinResponse
import com.mobaide.app.data.securechannel.isValidAgentId
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.channels.BufferOverflow
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update

/**
 * Repository for user-owned agent management via the central server.
 * Caches the agent list in-memory and exposes it as a [StateFlow].
 */
class AgentRepository(
    private val centralApi: CentralApi,
    private val userIdentityStore: UserIdentityStore,
) {
    private val _agents = MutableStateFlow<List<AgentSummaryResponse>>(emptyList())

    private val _listReads = MutableSharedFlow<String>(replay = 1, onBufferOverflow = BufferOverflow.DROP_OLDEST)

    fun observeAgents(): StateFlow<List<AgentSummaryResponse>> = _agents.asStateFlow()

    /**
     * The user ID of each finished read of the agent list, also of a failed
     * one, after [observeAgents] has its result. It tells a list that was read
     * and is empty from a list that was never read.
     */
    fun observeListReads(): SharedFlow<String> = _listReads.asSharedFlow()

    suspend fun refreshAgents() {
        val token = userIdentityStore.requireAccessToken()
        val userId = userIdentityStore.getUserId()
        try {
            // An agent whose ID is not valid is refused here, where it enters:
            // no row, no pin, no connection, no call.
            _agents.value = centralApi.listAgents(token).filter { isValidAgentId(it.agent_id) }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            userId?.let(_listReads::tryEmit)
            throw e
        }
        userId?.let(_listReads::tryEmit)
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

    suspend fun createAgent(name: String): CreateAgentResponse {
        val token = userIdentityStore.requireAccessToken()
        val result = centralApi.createAgent(token, name)
        refreshAgents()
        return result
    }

    suspend fun reregisterAgent(agentId: String): ReRegisterAgentResponse {
        val token = userIdentityStore.requireAccessToken()
        return centralApi.reregisterAgent(token, agentId)
    }

    /**
     * Remove [agentId] from the account. With [uninstall] the agent also
     * deletes itself from its host — at once when online, otherwise on its
     * next connect within 30 days.
     */
    suspend fun deleteAgent(agentId: String, uninstall: Boolean = false) {
        val token = userIdentityStore.requireAccessToken()
        centralApi.deleteAgent(token, agentId, uninstall)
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
     * The refresh is best-effort, matching iOS and [confirmDeviceCode]: the
     * claim has already landed server-side, so a transient list fetch
     * failure must not report a pairing that succeeded as failed.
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

    /**
     * Mint a short pairing code to retype on the machine being paired.
     *
     * The reverse of [claimAgentByPairing]: nothing has to be copied *off* the
     * agent host, which is what makes it work where a camera cannot reach.
     */
    suspend fun mintDeviceCode(): DeviceCodeMintResponse =
        centralApi.mintDeviceCode(userIdentityStore.requireAccessToken())

    suspend fun getDeviceCodeStatus(requestId: String): DeviceCodeStatusResponse =
        centralApi.getDeviceCodeStatus(
            userIdentityStore.requireAccessToken(),
            requestId,
        )

    /**
     * Approve a redeemed code; refreshes the agent list like a QR claim does.
     *
     * The refresh is best-effort, matching iOS: the confirm has already landed
     * server-side, so letting a transient list fetch throw would report a
     * failure for a pairing that succeeded — and the retry would 410, because
     * the request is no longer open.
     */
    suspend fun confirmDeviceCode(
        requestId: String,
        mobileDeviceId: String,
        mobileDeviceName: String?,
        friendlyName: String?,
    ): PairingClaimResponse {
        val token = userIdentityStore.requireAccessToken()
        val response = centralApi.confirmDeviceCode(
            token,
            requestId,
            DeviceCodeConfirmRequest(
                mobile_device_id = mobileDeviceId,
                mobile_device_name = mobileDeviceName,
                platform = DeviceIdentityStore.DEVICE_PLATFORM,
                friendly_name = friendlyName,
            ),
        )
        requireAgentId(response.agent_id)
        runCatching { refreshAgents() }
        return response
    }

    suspend fun cancelDeviceCode(requestId: String) {
        centralApi.cancelDeviceCode(
            userIdentityStore.requireAccessToken(),
            requestId,
        )
    }

    private fun requireAgentId(agentId: String) {
        if (!isValidAgentId(agentId)) throw IllegalStateException("The server sent a computer ID that is not valid.")
    }

    suspend fun getTrustPin(): TrustPinResponse =
        centralApi.getTrustPin(userIdentityStore.requireAccessToken())
}
