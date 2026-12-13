package com.mobaide.app.data.securechannel

import com.mobaide.app.data.auth.DeviceIdentityStore
import kotlinx.coroutines.runBlocking

/**
 * Decides, for one connection to an agent, between the secure channel and the
 * proto-v7 plaintext paths. The pinned key alone decides: nothing that the
 * relay sends is an input here.
 */
class SecureDialer(
    private val manager: SecureChannelManager,
    private val deviceIdentityStore: DeviceIdentityStore,
) {
    @Volatile
    private var deviceId: String? = null

    /**
     * The handshake values of a secure connection, or null when no account on
     * this device has a pinned key for the agent. Throws
     * [SecureChannelBlockedException] in every other case (the keys cannot be
     * read, no valid account, an agent ID that is not valid, a pin of another
     * account): the caller then opens no connection at all. Blocks on disk at
     * the first call.
     */
    fun paramsFor(agentId: String, purpose: Purpose, sessionId: String = ""): SecureConnectionParams? =
        when (val keys = manager.lookup(agentId)) {
            AgentKeyLookup.NotPinned -> null
            is AgentKeyLookup.Blocked -> throw SecureChannelBlockedException(keys.reason)
            // While the account holds an approval ticket for the agent, each requests connection brings it.
            is AgentKeyLookup.Pinned -> build(
                agentId, purpose, sessionId, keys.deviceKey, keys.agentKey, null,
                approvalTicket = keys.approvalTicket.takeIf { purpose == Purpose.REQUESTS },
            )
        }

    /**
     * True while an approval ticket waits for the agent: the `requests`
     * connection completes with the ticket before any other connection to
     * that agent opens.
     */
    fun holdsApprovalTicket(agentId: String): Boolean = manager.holdsApprovalTicket(agentId)

    /**
     * The values of the one connection that enrols this device with the agent
     * key of a pairing code. It reads the device key and never makes one.
     */
    fun enrolmentParams(agentId: String, agentKey: ByteArray, pairingSecret: String): SecureConnectionParams {
        if (!isValidAgentId(agentId)) throw SecureChannelBlockedException(BlockReason.InvalidAgentId)
        return build(agentId, Purpose.REQUESTS, "", manager.deviceKey(), agentKey, pairingSecret)
    }

    private fun build(
        agentId: String,
        purpose: Purpose,
        sessionId: String,
        deviceKey: X25519KeyPair,
        agentKey: ByteArray,
        pairingSecret: String?,
        approvalTicket: String? = null,
    ) = SecureConnectionParams(
        purpose = purpose,
        agentId = agentId,
        sessionId = sessionId,
        deviceKey = deviceKey,
        agentKey = agentKey,
        hello = DeviceHello(cleanDeviceName(deviceIdentityStore.getDeviceName())),
        deviceId = relayDeviceId(),
        pairingSecret = pairingSecret,
        approvalTicket = approvalTicket,
    )

    /** The UUID that the app sends to the relay as `mobile_device_id`. */
    private fun relayDeviceId(): String =
        deviceId ?: runBlocking { deviceIdentityStore.getOrCreateDeviceId() }.also { deviceId = it }
}

/** `{relay}/relay/ws/secure/{agent_id}/{purpose}?token=…[&session_id=…]` for a relay base URL with scheme http(s). */
fun secureRelayUrl(relayUrl: String, agentId: String, purpose: Purpose, token: String, sessionId: String = ""): String {
    require(isValidAgentId(agentId)) { "the agent ID is not valid" }
    require((purpose == Purpose.SESSION_IO) == sessionId.isNotEmpty()) { "only a session connection has a session ID" }
    require(sessionId.isEmpty() || isValidSessionId(sessionId)) { "the session ID is not valid" }
    val wsScheme = if (relayUrl.startsWith("https")) "wss" else "ws"
    val host = relayUrl.removePrefix("https://").removePrefix("http://").trimEnd('/')
    val session = if (sessionId.isEmpty()) "" else "&session_id=" + java.net.URLEncoder.encode(sessionId, "UTF-8")
    return "$wsScheme://$host/relay/ws/secure/$agentId/${purpose.routeName}?token=$token$session"
}
