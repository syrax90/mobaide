package com.mobaide.app.data.securechannel

import java.nio.ByteBuffer
import java.util.concurrent.atomic.AtomicLong
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

/*
 * The Mobaide layer over the Noise handshake: prologue, device hello, records.
 * A failed check on wire data throws NoiseException: close the connection. A
 * caller value that cannot be used throws IllegalArgumentException; nothing
 * went on the wire.
 */

const val CHANNEL_LABEL = "MobaideSecureChannel"
const val CHANNEL_VERSION = 1

const val MAX_RECORD_LEN = MAX_NOISE_MESSAGE_LEN
const val MAX_FRAGMENT_BODY_LEN = MAX_RECORD_LEN - TAG_LEN - 1
const val MAX_MESSAGE_LEN = 16 * 1024 * 1024

private const val MAX_DEVICE_HELLO_LEN = 1024
private const val MAX_DEVICE_NAME_CODE_POINTS = 100
private const val MAX_ID_LEN = 255
private const val FALLBACK_DEVICE_NAME = "Unknown device"
private const val KIND_FINAL: Byte = 0x00
private const val KIND_MORE: Byte = 0x01
private const val KIND_PING: Byte = 0x02
private const val PING_BODY_LEN = 8
private val NO_ASSOCIATED_DATA = ByteArray(0)

/** What one connection carries. The first four values match the tunnel channels. */
enum class Purpose(val value: Int) {
    SESSION_IO(0x01),
    SESSIONS_LIST(0x02),
    EVENTS(0x03),
    AUTOSCAN(0x04),
    REQUESTS(0x05),
}

/** The handshake prologue. Both sides build it from what they know themselves. */
fun buildPrologue(purpose: Purpose, agentId: String, sessionId: String = ""): ByteArray {
    val agent = agentId.toByteArray(Charsets.UTF_8)
    val session = sessionId.toByteArray(Charsets.UTF_8)
    require(agent.size in 1..MAX_ID_LEN) { "agentId must have 1 to 255 bytes" }
    require(session.size <= MAX_ID_LEN) { "sessionId must have at most 255 bytes" }
    require((purpose == Purpose.SESSION_IO) == session.isNotEmpty()) {
        "only a session connection has a sessionId"
    }
    return CHANNEL_LABEL.toByteArray(Charsets.US_ASCII) +
        byteArrayOf(CHANNEL_VERSION.toByte(), purpose.value.toByte(), agent.size.toByte()) +
        agent +
        byteArrayOf(session.size.toByte()) +
        session
}

private fun isForbiddenInAName(codePoint: Int): Boolean =
    when (Character.getType(codePoint).toByte()) {
        Character.CONTROL,
        Character.FORMAT,
        Character.SURROGATE,
        Character.LINE_SEPARATOR,
        Character.PARAGRAPH_SEPARATOR,
        -> true
        else -> false
    }

/**
 * Make a device name that the agent accepts from any text. The agent shows the
 * name in a terminal and in prompts, so it must hold no control or format
 * character.
 */
fun cleanDeviceName(raw: String): String {
    val kept = StringBuilder()
    raw.codePoints().filter { !isForbiddenInAName(it) }.forEach { kept.appendCodePoint(it) }
    val trimmed = kept.trim(' ').toString()
    val codePoints = minOf(MAX_DEVICE_NAME_CODE_POINTS, trimmed.codePointCount(0, trimmed.length))
    return trimmed.substring(0, trimmed.offsetByCodePoints(0, codePoints))
        .trimEnd(' ')
        .ifEmpty { FALLBACK_DEVICE_NAME }
}

/** The platforms that a device hello and a device list record can name. */
val DEVICE_PLATFORMS: Set<String> = setOf(DeviceHello.PLATFORM_ANDROID, "ios", DeviceHello.PLATFORM_WEB)

/** The name rule of the device hello: 1 to 100 code points, none of the forbidden categories. */
fun isValidDeviceName(name: String): Boolean =
    name.codePointCount(0, name.length) in 1..MAX_DEVICE_NAME_CODE_POINTS &&
        name.codePoints().noneMatch(::isForbiddenInAName)

/** The payload of the first handshake message. Make [name] with [cleanDeviceName]. */
data class DeviceHello(val name: String, val platform: String = PLATFORM_ANDROID) {

    fun encode(): ByteArray {
        require(name.codePointCount(0, name.length) in 1..MAX_DEVICE_NAME_CODE_POINTS) {
            "device name must have 1 to 100 characters"
        }
        require(name.codePoints().noneMatch(::isForbiddenInAName)) {
            "device name holds a character that is not allowed"
        }
        require(platform in DEVICE_PLATFORMS) { "unknown device platform" }
        val payload = buildJsonObject {
            put("name", name)
            put("platform", platform)
        }.toString().toByteArray(Charsets.UTF_8)
        require(payload.size <= MAX_DEVICE_HELLO_LEN) { "device hello is too long" }
        return payload
    }

    companion object {
        const val PLATFORM_ANDROID = "android"
        const val PLATFORM_WEB = "web"
    }
}

/** Split one message into record plaintexts, each with its kind byte. */
fun fragmentMessage(message: ByteArray): List<ByteArray> {
    require(message.size <= MAX_MESSAGE_LEN) { "message is too long" }
    val fragments = mutableListOf<ByteArray>()
    var offset = 0
    while (message.size - offset > MAX_FRAGMENT_BODY_LEN) {
        fragments += byteArrayOf(KIND_MORE) + message.copyOfRange(offset, offset + MAX_FRAGMENT_BODY_LEN)
        offset += MAX_FRAGMENT_BODY_LEN
    }
    fragments += byteArrayOf(KIND_FINAL) + message.copyOfRange(offset, message.size)
    return fragments
}

/** Joins record plaintexts back into messages. Not thread-safe. */
class Reassembler(private val maxMessageLen: Int = MAX_MESSAGE_LEN) {
    private val moreRecords = ArrayList<ByteArray>()
    private var size = 0

    /** The message when [plaintext] completes one, else null. */
    fun feed(plaintext: ByteArray): ByteArray? {
        if (plaintext.isEmpty()) throw NoiseException("record has no kind byte")
        val kind = plaintext[0]
        val bodyLen = plaintext.size - 1
        when (kind) {
            KIND_MORE -> if (bodyLen != MAX_FRAGMENT_BODY_LEN) throw NoiseException("fragment is not full")
            KIND_FINAL -> if (moreRecords.isNotEmpty() && bodyLen == 0) throw NoiseException("last fragment is empty")
            else -> throw NoiseException("unknown record kind")
        }
        if (size + bodyLen > maxMessageLen) throw NoiseException("message is too long")
        if (kind == KIND_MORE) {
            moreRecords += plaintext
            size += bodyLen
            return null
        }
        if (moreRecords.isEmpty()) return plaintext.copyOfRange(1, plaintext.size)
        val message = ByteArray(size + bodyLen)
        var offset = 0
        for (record in moreRecords + plaintext) {
            System.arraycopy(record, 1, message, offset, record.size - 1)
            offset += record.size - 1
        }
        moreRecords.clear()
        size = 0
        return message
    }
}

/**
 * The two record ciphers of one connection. Each direction has its own lock; a
 * failed record poisons the channel, and every later call throws. Send the
 * records of one [seal] call together and in order, a ping included, through
 * one writer. The channel has no timer: the caller pings and checks [recordsAcked].
 */
class SecureChannel internal constructor(
    private val send: CipherState,
    private val receive: CipherState,
    val handshakeHash: ByteArray,
    maxMessageLen: Int = MAX_MESSAGE_LEN,
) {
    private val sendLock = Any()
    private val receiveLock = Any()
    private val reassembler = Reassembler(maxMessageLen)
    private var sentFirst = false
    private var receivedFirst = false
    private val sent = AtomicLong()
    private val received = AtomicLong()
    private val acked = AtomicLong()

    @Volatile
    private var failed = false

    /** How many records this side made. Record i is the i-th, from 0. */
    val recordsSent: Long get() = sent.get()

    /** The other side confirmed every record with a number below this value. */
    val recordsAcked: Long get() = acked.get()

    /** Encrypt one message into records. The first message of a connection must fit in one record. */
    fun seal(message: ByteArray): List<ByteArray> {
        val fragments = fragmentMessage(message)
        return synchronized(sendLock) {
            require(sentFirst || fragments.size == 1) { "the first message must fit in one record" }
            encrypt(fragments).also { sentFirst = true }
        }
    }

    /**
     * [seal], one record for each call of next(). A ping can then go between
     * the fragments of a long message. Put the records on the wire in the
     * order of the calls, through the one writer.
     */
    fun sealEach(message: ByteArray): Iterator<ByteArray> {
        val fragments = fragmentMessage(message)
        synchronized(sendLock) {
            require(sentFirst || fragments.size == 1) { "the first message must fit in one record" }
        }
        val pending = fragments.iterator()
        return object : Iterator<ByteArray> {
            override fun hasNext(): Boolean = pending.hasNext()

            override fun next(): ByteArray {
                val fragment = pending.next()
                return synchronized(sendLock) {
                    encrypt(listOf(fragment)).single().also { sentFirst = true }
                }
            }
        }
    }

    /** A record with no message. It confirms the records received so far. */
    fun ping(): ByteArray = synchronized(sendLock) {
        require(sentFirst) { "a ping cannot be the first record" }
        val count = ByteBuffer.allocate(PING_BODY_LEN).putLong(received.get()).array()
        encrypt(listOf(byteArrayOf(KIND_PING) + count)).single()
    }

    /** Decrypt the next record. The message it completes, else null. */
    fun open(record: ByteArray): ByteArray? = synchronized(receiveLock) {
        guarded {
            if (record.size <= TAG_LEN || record.size > MAX_RECORD_LEN) {
                throw NoiseException("record has a wrong length")
            }
            val plaintext = receive.decrypt(NO_ASSOCIATED_DATA, record)
            received.incrementAndGet()
            val kind = plaintext[0]
            if (!receivedFirst) {
                if (kind != KIND_FINAL) throw NoiseException("the first record must hold a complete message")
                receivedFirst = true
            }
            if (kind != KIND_PING) return@guarded reassembler.feed(plaintext)
            if (plaintext.size != 1 + PING_BODY_LEN) throw NoiseException("a ping has a wrong length")
            val count = ByteBuffer.wrap(plaintext, 1, PING_BODY_LEN).long
            if (count < acked.get() || count > sent.get()) throw NoiseException("a ping has a wrong count")
            acked.set(count)
            null
        }
    }

    private fun encrypt(plaintexts: List<ByteArray>): List<ByteArray> =
        guarded { plaintexts.map { send.encrypt(NO_ASSOCIATED_DATA, it) } }
            .also { sent.addAndGet(it.size.toLong()) }

    private inline fun <T> guarded(work: () -> T): T {
        if (failed) throw NoiseException("the channel failed earlier")
        try {
            return work()
        } catch (e: Throwable) {
            failed = true
            throw e
        }
    }
}

/**
 * The device side of one connection. [ephemeral] exists for test vectors only:
 * production code never passes it. Not thread-safe.
 */
class DeviceHandshake(
    deviceKey: X25519KeyPair,
    agentPublicKey: ByteArray,
    prologue: ByteArray,
    ephemeral: X25519KeyPair? = null,
) {
    private val noise = InitiatorHandshake(deviceKey, agentPublicKey, prologue, ephemeral)

    /** The first handshake message. */
    fun start(hello: DeviceHello): ByteArray = noise.writeMessage1(hello.encode())

    fun finish(message2: ByteArray): SecureChannel {
        if (noise.readMessage2(message2).isNotEmpty()) {
            throw NoiseException("the second handshake message must carry no payload")
        }
        val ciphers = noise.transportCiphers()
        return SecureChannel(ciphers.send, ciphers.receive, ciphers.handshakeHash)
    }
}
