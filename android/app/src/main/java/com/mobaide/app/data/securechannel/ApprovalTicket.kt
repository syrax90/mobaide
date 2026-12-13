package com.mobaide.app.data.securechannel

import java.security.SecureRandom
import java.util.Locale
import javax.crypto.Cipher
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

/*
 * Approval tickets (PROTOCOL.md, "Secure channel approval ticket"): the new device brings one
 * to the agent in the open request of its requests connection. The key comes from an X25519
 * agreement of the approver and agent long-term keys, and the associated data binds it to one
 * agent ID and the new device key, so only the agent opens one.
 */

private val TICKET_LABEL = "MobaideApprovalTicket".toByteArray(Charsets.US_ASCII)
private const val TICKET_VERSION: Byte = 1
private const val TICKET_NONCE_LEN = 12
private const val TICKET_HASH_LEN = 32
private const val MAX_TICKET_AGENT_ID_BYTES = 255

/** A device deletes a ticket this long after it stored it. */
const val TICKET_MAX_AGE_MS = 30L * 24 * 60 * 60 * 1000

/** The reasons of the open result `approval_refused`. A reason that is not here reads as [TICKET_INVALID]. */
object ApprovalRefusal {
    const val TICKET_INVALID = "ticket_invalid"
    const val APPROVER_NOT_ENROLLED = "approver_not_enrolled"
    const val APPROVER_IS_BROWSER = "approver_is_browser"
    const val ORDER_OUT_OF_DATE = "order_out_of_date"
    const val DEVICE_REMOVED_LATER = "device_removed_later"

    private const val TICKET_INVALID_TEXT = "This computer did not accept the approval."
    private val TEXTS = mapOf(
        APPROVER_NOT_ENROLLED to "The device that approved this one is no longer on this computer's list.",
        APPROVER_IS_BROWSER to "A browser cannot approve a device.",
        ORDER_OUT_OF_DATE to "The approval is too old.",
        DEVICE_REMOVED_LATER to "This device was removed from this computer after the approval.",
    )

    /** Every text that [text] can give. */
    val ALL_TEXTS: Set<String> = TEXTS.values.toSet() + TICKET_INVALID_TEXT

    /** The reason in plain words. */
    fun text(reason: String): String = TEXTS[reason] ?: TICKET_INVALID_TEXT

    /** [reason] when this client knows it, else [TICKET_INVALID]. */
    fun code(reason: String): String = if (reason in TEXTS) reason else TICKET_INVALID
}

/**
 * HKDF-SHA256 of the X25519 secret of [ownKey] and [peerPublicKey], with an
 * empty salt, the label as info, and 32 bytes of output. The approving device
 * calls it with its device key and the agent key. Throws [NoiseException]
 * when the key agreement fails.
 */
internal fun ticketKey(ownKey: X25519KeyPair, peerPublicKey: ByteArray): ByteArray {
    val pseudoRandomKey = hmacSha256(ByteArray(TICKET_HASH_LEN), ownKey.agree(peerPublicKey))
    return hmacSha256(pseudoRandomKey, TICKET_LABEL, byteArrayOf(1))
}

fun ticketAssociatedData(agentId: String, approverKey: ByteArray, deviceKey: ByteArray): ByteArray {
    val agent = agentId.toByteArray(Charsets.UTF_8)
    require(agent.size in 1..MAX_TICKET_AGENT_ID_BYTES && approverKey.size == DH_LEN && deviceKey.size == DH_LEN) {
        "agent_id, approver_key or device_key has a wrong form"
    }
    return TICKET_LABEL + byteArrayOf(TICKET_VERSION, agent.size.toByte()) + agent + approverKey + deviceKey
}

/** The exact plaintext of a ticket. [deviceId] goes in lower case. */
fun ticketPlaintext(platform: String, deviceId: String, orderedAt: Long): ByteArray {
    require(platform in DEVICE_PLATFORMS && isRelayDeviceId(deviceId)) { "platform or device_id has a wrong form" }
    return buildJsonObject {
        put("v", TICKET_VERSION.toInt())
        put("platform", platform)
        put("device_id", deviceId.lowercase(Locale.ROOT))
        put("ordered_at", orderedAt)
    }.toString().toByteArray(Charsets.UTF_8)
}

/**
 * The approving device's side: one ticket for one agent and one new device.
 * [deviceKey] is the public key of the new device, and [orderedAt] the time
 * when the user approved (Unix seconds). [nonce] exists for test vectors
 * only: production code never passes it, so each ticket gets a new random one.
 */
fun makeApprovalTicket(
    approverKey: X25519KeyPair,
    agentPublicKey: ByteArray,
    agentId: String,
    deviceKey: ByteArray,
    platform: String,
    deviceId: String,
    orderedAt: Long,
    nonce: ByteArray? = null,
): String {
    val plaintext = ticketPlaintext(platform, deviceId, orderedAt)
    val associatedData = ticketAssociatedData(agentId, approverKey.publicKey, deviceKey)
    val iv = nonce ?: ByteArray(TICKET_NONCE_LEN).also(SecureRandom()::nextBytes)
    require(iv.size == TICKET_NONCE_LEN) { "the nonce has 12 bytes" }
    val sealed = Cipher.getInstance("AES/GCM/NoPadding").run {
        init(
            Cipher.ENCRYPT_MODE,
            SecretKeySpec(ticketKey(approverKey, agentPublicKey), "AES"),
            GCMParameterSpec(TAG_LEN * 8, iv),
        )
        updateAAD(associatedData)
        doFinal(plaintext)
    }
    return b64urlEncode(byteArrayOf(TICKET_VERSION) + approverKey.publicKey + iv + sealed)
}
