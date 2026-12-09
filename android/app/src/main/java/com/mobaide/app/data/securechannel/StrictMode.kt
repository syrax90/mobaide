package com.mobaide.app.data.securechannel

/**
 * What the plaintext paths of a device report about an agent in strict mode
 * ("Secure channel strict mode" in PROTOCOL.md), and when they may try that
 * agent again. A refusal is not an auth failure: it never signs out and never
 * changes a key.
 */
interface StrictModeGate {
    /** A plaintext connection got `4026`, or the proxy route answered `403` `secure_channel_required`. */
    fun secureChannelRequired(agentId: String)

    /** A plaintext connection to the agent was served: it is not in strict mode now. */
    fun plaintextServed(agentId: String)

    /**
     * 0 when a plaintext connection to [agentId] may go now, else the time to
     * wait. After a refusal one try goes in each [STRICT_RETRY_MS]: the caller
     * that gets 0 makes it, and the others wait for the next window.
     */
    fun claimPlaintextTry(agentId: String): Long

    companion object {
        const val SECURE_CHANNEL_REQUIRED = "secure_channel_required"
        const val STRICT_RETRY_MS = 30_000L
    }
}
