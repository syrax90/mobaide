package com.mobaide.app.data.securechannel

const val SECURE_CHANNEL_MIN_AGENT_PROTOCOL = 8

sealed interface AgentSecurityState {
    data class Encrypted(val fingerprint: String) : AgentSecurityState

    data object NotEncrypted : AgentSecurityState

    data object UpdateComputer : AgentSecurityState

    /** An open result said `device_not_enrolled`. The pin stays, and nothing goes in plaintext. */
    data class DeviceRemoved(val fingerprint: String) : AgentSecurityState

    /**
     * Like [DeviceRemoved], but another device ([approverName]) approved this
     * device and its order has not reached the computer yet.
     */
    data class ApprovalPending(val fingerprint: String, val approverName: String) : AgentSecurityState

    /**
     * This device holds an approval ticket of [approverName] for the computer,
     * and the computer has not taken it yet. [online] is the hint of the agent
     * list. No connection but the one that brings the ticket opens.
     */
    data class ApprovalCarried(val fingerprint: String, val approverName: String, val online: Boolean) :
        AgentSecurityState

    /**
     * An open result said `device_not_enrolled` while this device holds an
     * approval ticket of [approverName]: the computer is too old to read
     * tickets. The ticket stays.
     */
    data class ApprovalNeedsUpdate(val fingerprint: String, val approverName: String) : AgentSecurityState

    /** An open result said `approval_refused` with [reason]. The ticket is gone, and the pin stays. */
    data class ApprovalRefused(val fingerprint: String, val reason: String) : AgentSecurityState

    /** An open result said `browsers_refused`. The pin stays, and nothing goes in plaintext. */
    data class BrowsersRefused(val fingerprint: String) : AgentSecurityState

    /** The handshake failed three times in a row while the computer was online. The pin stays. */
    data class KeyChanged(val fingerprint: String) : AgentSecurityState

    data object KeysUnreadable : AgentSecurityState

    /**
     * This account has no pinned key for the computer, but another account on
     * this device has one. Nothing goes in plaintext: the user enrols this
     * account at the computer.
     */
    data object OtherAccount : AgentSecurityState

    /**
     * No account on this device has a pinned key for the computer, and it
     * refused a plaintext connection: it is in strict mode. The user enrols
     * this device at the computer or gets the approval of an enrolled phone.
     */
    data object StrictMode : AgentSecurityState

    val isBlocking: Boolean
        get() = this is DeviceRemoved || this is ApprovalPending || this is BrowsersRefused ||
            this is ApprovalCarried || this is ApprovalNeedsUpdate || this is ApprovalRefused ||
            this is KeyChanged || this is KeysUnreadable || this is OtherAccount || this is StrictMode
}

/**
 * [agentProtocolVersion] and [online] come from the relay's agent list and are
 * hints: they select a text, and never a route.
 */
fun SecureChannelSnapshot.stateOf(
    agentId: String,
    agentProtocolVersion: Int?,
    online: Boolean = true,
): AgentSecurityState {
    val fingerprint = pins[agentId]
    val ticketOf = approvalTickets[agentId]
    val refusedFor = approvalRefused[agentId]
    return when {
        keysUnreadable -> AgentSecurityState.KeysUnreadable
        // The reason stays until a new approval, a pairing, or an open result ok.
        fingerprint != null && refusedFor != null -> AgentSecurityState.ApprovalRefused(fingerprint, refusedFor)
        // Only the connection with the ticket opens while a ticket waits, so this answer is to the ticket.
        fingerprint != null && agentId in removed && ticketOf != null ->
            AgentSecurityState.ApprovalNeedsUpdate(fingerprint, ticketOf)
        fingerprint != null && agentId in removed -> approvalPending[agentId]
            ?.let { AgentSecurityState.ApprovalPending(fingerprint, it) }
            ?: AgentSecurityState.DeviceRemoved(fingerprint)
        fingerprint != null && agentId in browsersRefused -> AgentSecurityState.BrowsersRefused(fingerprint)
        // A computer that is offline proves nothing about its key.
        fingerprint != null && agentId in keyChanged && online -> AgentSecurityState.KeyChanged(fingerprint)
        fingerprint != null && ticketOf != null -> AgentSecurityState.ApprovalCarried(fingerprint, ticketOf, online)
        fingerprint != null -> AgentSecurityState.Encrypted(fingerprint)
        agentId in otherAccount -> AgentSecurityState.OtherAccount
        agentId in strictMode -> AgentSecurityState.StrictMode
        (agentProtocolVersion ?: 0) >= SECURE_CHANNEL_MIN_AGENT_PROTOCOL -> AgentSecurityState.NotEncrypted
        else -> AgentSecurityState.UpdateComputer
    }
}
