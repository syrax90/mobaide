package com.mobaide.app.data.securechannel

const val SECURE_CHANNEL_MIN_AGENT_PROTOCOL = 8

sealed interface AgentSecurityState {
    data class Encrypted(val fingerprint: String) : AgentSecurityState

    /** The computer runs an agent that is too old for the secure channel: this app cannot use it. */
    data object UpdateComputer : AgentSecurityState

    /** An open result said `device_not_enrolled`. The pin stays. */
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

    /** An open result said `browsers_refused`. The pin stays. */
    data class BrowsersRefused(val fingerprint: String) : AgentSecurityState

    /** The handshake failed three times in a row while the computer was online. The pin stays. */
    data class KeyChanged(val fingerprint: String) : AgentSecurityState

    data object KeysUnreadable : AgentSecurityState

    /**
     * This account has no pinned key for the computer, but another account on
     * this device has one. The user enrols this account at the computer.
     */
    data object OtherAccount : AgentSecurityState

    /**
     * No account on this device has a pinned key for the computer. The user
     * gets the approval of an enrolled phone or enrols this device at the
     * computer.
     */
    data object NotEnrolled : AgentSecurityState

    /** No connection to the computer can work in this state. */
    val isBlocking: Boolean
        get() = this !is Encrypted
}

/**
 * [agentProtocolVersion] and [online] come from the relay's agent list and are
 * hints: they select a text, and never a route. An unknown version is not "too old".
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
        agentProtocolVersion != null && agentProtocolVersion < SECURE_CHANNEL_MIN_AGENT_PROTOCOL ->
            AgentSecurityState.UpdateComputer
        else -> AgentSecurityState.NotEnrolled
    }
}
