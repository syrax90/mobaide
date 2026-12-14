package com.mobaide.app.data.securechannel

import java.nio.ByteBuffer
import java.nio.charset.CharacterCodingException
import java.security.GeneralSecurityException
import java.security.SecureRandom
import java.util.Base64
import java.util.Locale
import javax.crypto.Cipher
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.addJsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import kotlinx.serialization.json.putJsonArray
import kotlinx.serialization.json.putJsonObject

/*
 * Device approval (PROTOCOL.md, "Secure channel device approval"): the
 * approval code that a new device shows, and the agent keys and approval
 * tickets that an enrolled device seals for it with the link secret of the
 * code. The relay carries the sealed value, but without the link secret it can
 * neither read it nor make one that opens.
 * tests/protocol_fixtures/secure_channel/device_link.json pins every rule here.
 */

/** The code of a client from before approval tickets: eight fields and no caps. A phone still reads it. */
const val APPROVAL_CODE_TAG = "MOBAD"

/** The code with a ninth field: what the new device can read. */
const val APPROVAL_CODE_TAG_CAPS = "MOBAE"

/** The cap of a new device that reads approval tickets. */
const val APPROVAL_CAP_TICKET = "ticket"
const val LINK_SECRET_LEN = 32
const val LINK_ORDER_SENT = "sent"
const val LINK_ORDER_QUEUED = "queued"
const val LINK_ORDER_TICKET = "ticket"
const val MAX_TICKET_CHARS = 1024

private val LINK_LABEL = "MobaideDeviceLink".toByteArray(Charsets.US_ASCII)
private const val LINK_VERSION: Byte = 1
private const val LINK_NONCE_LEN = 12
private const val LINK_TAG_LEN = 16
private const val MAX_SEALED_CHARS = 131_072
private const val MAX_LINKED_PLAINTEXT_LEN = 65_536
private const val MAX_LINKED_AGENTS = 64
private const val MAX_APPROVAL_CAPS = 8
private val LINK_ORDERS = setOf(LINK_ORDER_SENT, LINK_ORDER_QUEUED, LINK_ORDER_TICKET)

private val LINK_ID_PATTERN = Regex("[0-9a-f]{32}")
private val HEX_KEY_PATTERN = Regex("[0-9a-f]{64}")
private val RELAY_DEVICE_ID_PATTERN =
    Regex("[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
// Canonical decimal: no "+", no leading zero, no "-0". toLongOrNull alone takes "+5" and "007".
private val EXP_UNIX_PATTERN = Regex("0|-?[1-9][0-9]*")
private val BASE64URL_PATTERN = Regex("[A-Za-z0-9_-]+")
private val APPROVAL_CAP_PATTERN = Regex("[a-z0-9_]{1,16}")

/** A value that the new device must refuse as a whole. It then pins nothing. */
class DeviceLinkException(message: String) : Exception(message)

/** The fields of an approval code. It holds the link secret: it never prints. */
class ApprovalCode(
    val linkId: String,
    val expUnix: Long,
    /** The public key of the new device, 64 lowercase hex characters. */
    val deviceKey: String,
    val linkSecret: String,
    /** The relay device ID of the new device. */
    val deviceId: String,
    val platform: String,
    val name: String,
    /** What the new device can read. Empty for a `MOBAD` code. */
    val caps: List<String> = emptyList(),
) {
    val readsTickets: Boolean get() = APPROVAL_CAP_TICKET in caps

    override fun toString(): String = "ApprovalCode"
}

/** [ticket] is the approval ticket for the agent, with the order `ticket` only. It never prints. */
class LinkedAgent(val agentId: String, val agentKey: String, val order: String, val ticket: String? = null)

class LinkedAgents(
    val approvedByName: String,
    val approvedByPlatform: String,
    val agents: List<LinkedAgent>,
)

/** A 64-character lowercase hex key, the form of every key in an approval. */
fun isHexKey(value: String): Boolean = HEX_KEY_PATTERN.matches(value)

/** The relay device ID form of the open request. */
fun isRelayDeviceId(value: String): Boolean = RELAY_DEVICE_ID_PATTERN.matches(value)

fun b64urlEncode(data: ByteArray): String = Base64.getUrlEncoder().withoutPadding().encodeToString(data)

/**
 * Strict base64url with no padding: a text whose encoding is not the only one
 * for its bytes is refused, so every implementation agrees.
 */
fun b64urlDecode(text: String): ByteArray? {
    if (!BASE64URL_PATTERN.matches(text) || text.length % 4 == 1) return null
    val data = try {
        Base64.getUrlDecoder().decode(text)
    } catch (e: IllegalArgumentException) {
        return null
    }
    return data.takeIf { b64urlEncode(it) == text }
}

/** The form of an approval ticket. Only the agent can tell whether it opens. */
fun isTicketText(value: String): Boolean = value.length in 1..MAX_TICKET_CHARS && b64urlDecode(value) != null

private fun areValidCaps(caps: List<String>): Boolean =
    caps.size in 1..MAX_APPROVAL_CAPS && caps.toSet().size == caps.size && caps.all(APPROVAL_CAP_PATTERN::matches)

private fun strictUtf8(bytes: ByteArray): String? = try {
    Charsets.UTF_8.newDecoder().decode(ByteBuffer.wrap(bytes)).toString()
} catch (e: CharacterCodingException) {
    null
}

/** `MOBAE|…` for a code with caps, else the `MOBAD|…` of older clients. */
fun encodeApprovalCode(code: ApprovalCode): String {
    require(isValidDeviceName(code.name)) { "the device name breaks the name rule" }
    require(code.caps.isEmpty() || areValidCaps(code.caps)) { "the caps break the caps rule" }
    val name = b64urlEncode(code.name.toByteArray(Charsets.UTF_8))
    val fields = listOf(
        if (code.caps.isEmpty()) APPROVAL_CODE_TAG else APPROVAL_CODE_TAG_CAPS,
        code.linkId,
        code.expUnix.toString(),
        code.deviceKey,
        code.linkSecret,
        code.deviceId,
        code.platform,
        name,
    )
    return (if (code.caps.isEmpty()) fields else fields + code.caps.joinToString(",")).joinToString("|")
}

/** Parse a `MOBAE|…` or a `MOBAD|…` text. Null for any text that breaks a rule. */
fun parseApprovalCode(text: String): ApprovalCode? {
    val parts = text.split("|")
    val caps = when {
        parts[0] == APPROVAL_CODE_TAG_CAPS && parts.size == 9 -> parts[8].split(",").takeIf(::areValidCaps) ?: return null
        parts[0] == APPROVAL_CODE_TAG && parts.size == 8 -> emptyList()
        else -> return null
    }
    val linkId = parts[1]
    val deviceKey = parts[3]
    val secret = parts[4]
    val deviceId = parts[5]
    val platform = parts[6]
    if (!LINK_ID_PATTERN.matches(linkId)) return null
    if (!EXP_UNIX_PATTERN.matches(parts[2])) return null
    val expUnix = parts[2].toLongOrNull() ?: return null
    if (!isHexKey(deviceKey) || !isHexKey(secret)) return null
    if (!isRelayDeviceId(deviceId) || platform !in DEVICE_PLATFORMS) return null
    val name = b64urlDecode(parts[7])?.let(::strictUtf8) ?: return null
    if (!isValidDeviceName(name)) return null
    return ApprovalCode(linkId, expUnix, deviceKey, secret, deviceId.lowercase(Locale.ROOT), platform, name, caps)
}

fun newLinkSecret(): ByteArray = ByteArray(LINK_SECRET_LEN).also(SecureRandom()::nextBytes)

fun linkAssociatedData(linkId: String, deviceKey: ByteArray): ByteArray {
    require(LINK_ID_PATTERN.matches(linkId) && deviceKey.size == DH_LEN) { "link_id or device_key has a wrong form" }
    return LINK_LABEL + byteArrayOf(LINK_VERSION) + linkId.toByteArray(Charsets.US_ASCII) + deviceKey
}

private fun linkCipher(mode: Int, linkSecret: ByteArray, nonce: ByteArray, linkId: String, deviceKey: ByteArray): Cipher {
    require(linkSecret.size == LINK_SECRET_LEN) { "the link secret has 32 bytes" }
    require(nonce.size == LINK_NONCE_LEN) { "the nonce has 12 bytes" }
    return Cipher.getInstance("AES/GCM/NoPadding").apply {
        init(mode, SecretKeySpec(linkSecret, "AES"), GCMParameterSpec(LINK_TAG_LEN * 8, nonce))
        updateAAD(linkAssociatedData(linkId, deviceKey))
    }
}

/** Seals any bytes. [nonce] exists for test vectors only: production code never passes it. */
fun sealLinkPlaintext(
    plaintext: ByteArray,
    linkSecret: ByteArray,
    linkId: String,
    deviceKey: ByteArray,
    nonce: ByteArray? = null,
): String {
    val iv = nonce ?: ByteArray(LINK_NONCE_LEN).also(SecureRandom()::nextBytes)
    val sealed = linkCipher(Cipher.ENCRYPT_MODE, linkSecret, iv, linkId, deviceKey).doFinal(plaintext)
    return b64urlEncode(iv + sealed)
}

fun linkedAgentsJson(linked: LinkedAgents): ByteArray = buildJsonObject {
    putJsonObject("approved_by") {
        put("name", linked.approvedByName)
        put("platform", linked.approvedByPlatform)
    }
    putJsonArray("agents") {
        for (agent in linked.agents) {
            addJsonObject {
                put("agent_id", agent.agentId)
                put("agent_key", agent.agentKey)
                put("order", agent.order)
                agent.ticket?.let { put("ticket", it) }
            }
        }
    }
}.toString().toByteArray(Charsets.UTF_8)

/** The approving device's side: seal the agent keys and the tickets for the new device. */
fun sealLinkedAgents(
    linked: LinkedAgents,
    linkSecret: ByteArray,
    linkId: String,
    deviceKey: ByteArray,
    nonce: ByteArray? = null,
): String {
    checkLinkedAgents(linked)
    return sealLinkPlaintext(linkedAgentsJson(linked), linkSecret, linkId, deviceKey, nonce)
}

/** The new device's side. Throws [DeviceLinkException] for any fault. */
fun openLinkedAgents(sealed: String, linkSecret: ByteArray, linkId: String, deviceKey: ByteArray): LinkedAgents {
    if (sealed.length !in 1..MAX_SEALED_CHARS) throw DeviceLinkException("the sealed value has a wrong length")
    val raw = b64urlDecode(sealed)
    if (raw == null || raw.size < LINK_NONCE_LEN + LINK_TAG_LEN) {
        throw DeviceLinkException("the sealed value is not base64url")
    }
    val plaintext = try {
        linkCipher(Cipher.DECRYPT_MODE, linkSecret, raw.copyOfRange(0, LINK_NONCE_LEN), linkId, deviceKey)
            .doFinal(raw, LINK_NONCE_LEN, raw.size - LINK_NONCE_LEN)
    } catch (e: GeneralSecurityException) {
        throw DeviceLinkException("the sealed value does not open")
    } catch (e: IllegalArgumentException) {
        throw DeviceLinkException("the sealed value does not open")
    }
    if (plaintext.size > MAX_LINKED_PLAINTEXT_LEN) throw DeviceLinkException("the plaintext is too long")
    val text = strictUtf8(plaintext) ?: throw DeviceLinkException("the plaintext is not UTF-8")
    val value = try {
        Json.parseToJsonElement(text)
    } catch (e: Exception) {
        throw DeviceLinkException("the plaintext is not JSON")
    }
    return linkedAgentsFrom(value).also(::checkLinkedAgents)
}

private fun JsonElement?.stringOrNull(): String? = (this as? JsonPrimitive)?.takeIf { it.isString }?.content

private fun linkedAgentsFrom(value: JsonElement): LinkedAgents {
    val root = value as? JsonObject ?: throw DeviceLinkException("the plaintext is not an object")
    val approvedBy = root["approved_by"] as? JsonObject
    val agents = root["agents"] as? JsonArray
    if (approvedBy == null || agents == null) throw DeviceLinkException("the plaintext has a wrong shape")
    val name = approvedBy["name"].stringOrNull()
    val platform = approvedBy["platform"].stringOrNull()
    if (name == null || platform == null) throw DeviceLinkException("approved_by has a wrong shape")
    val items = agents.map { item ->
        val entry = item as? JsonObject ?: throw DeviceLinkException("an agent entry is not an object")
        val agentId = entry["agent_id"].stringOrNull()
        val agentKey = entry["agent_key"].stringOrNull()
        val order = entry["order"].stringOrNull()
        if (agentId == null || agentKey == null || order == null) {
            throw DeviceLinkException("an agent entry has a wrong shape")
        }
        // Another order has no ticket: a key that it does not know is ignored.
        val ticket = if (order == LINK_ORDER_TICKET) {
            entry["ticket"].stringOrNull() ?: throw DeviceLinkException("an agent entry has no ticket")
        } else {
            null
        }
        LinkedAgent(agentId, agentKey, order, ticket)
    }
    return LinkedAgents(name, platform, items)
}

private fun checkLinkedAgents(linked: LinkedAgents) {
    if (!isValidDeviceName(linked.approvedByName)) throw DeviceLinkException("the approved_by name breaks the name rule")
    if (linked.approvedByPlatform !in DEVICE_PLATFORMS) throw DeviceLinkException("the approved_by platform is unknown")
    if (linked.agents.size > MAX_LINKED_AGENTS) throw DeviceLinkException("too many agents")
    val seen = HashSet<String>()
    for (agent in linked.agents) {
        if (!isValidAgentId(agent.agentId) || !seen.add(agent.agentId)) {
            throw DeviceLinkException("an agent ID is not valid or occurs twice")
        }
        if (!isHexKey(agent.agentKey) || agent.order !in LINK_ORDERS) {
            throw DeviceLinkException("an agent entry breaks a rule")
        }
        if (agent.order == LINK_ORDER_TICKET) {
            if (agent.ticket?.let(::isTicketText) != true) throw DeviceLinkException("a ticket has a wrong form")
        } else if (agent.ticket != null) {
            throw DeviceLinkException("only the order ticket has a ticket")
        }
    }
}
