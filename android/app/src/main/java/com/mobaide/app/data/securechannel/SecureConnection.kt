package com.mobaide.app.data.securechannel

import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicLong
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.emptyFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.selects.onTimeout
import kotlinx.coroutines.selects.select
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import okio.ByteString
import okio.ByteString.Companion.toByteString

/** The close codes of the chapter "Secure channel close codes" in PROTOCOL.md. */
object SecureCloseCodes {
    const val AGENT_OFFLINE = 4012
    const val HANDSHAKE_FAILED = 4020
    const val RECORD_INVALID = 4021
    const val DEVICE_NOT_ENROLLED = 4022
    const val PAIRING_REFUSED = 4023
    const val OPEN_REFUSED = 4024
    const val QUEUE_FULL = 4025
    const val REQUIRED = 4026
    const val TIMEOUT = 4027
    const val UNAVAILABLE = 4028
}

object OpenRefusal {
    const val DEVICE_NOT_ENROLLED = "device_not_enrolled"
    const val PAIRING_REFUSED = "pairing_refused"
    const val OPEN_REFUSED = "open_refused"
    const val BROWSERS_REFUSED = "browsers_refused"

    /** The approval ticket of the open request is not valid for this device at this agent. */
    const val APPROVAL_REFUSED = "approval_refused"
}

val Purpose.routeName: String get() = name.lowercase()

/**
 * Flow control ("Secure channel flow control" in PROTOCOL.md). Sizes are whole
 * records as they are on the wire. A side sends no message record while its
 * unconfirmed bytes are the window or more, and it sends a ping at once when
 * the records received since its last ping total the step or more.
 */
const val FLOW_WINDOW_BYTES = 524_288L
const val FLOW_ACK_STEP_BYTES = 131_072L

interface SecureTransport {
    /** Queues one binary message. False when the socket does not take it. */
    fun send(frame: ByteString): Boolean

    fun queueSize(): Long

    fun close(code: Int, reason: String)
}

/**
 * The time limits of a connection. [maxQueuedBytes] paces the writer: the
 * socket closes itself when its send queue passes 16 MiB, so the writer waits
 * while more than this value is queued.
 */
data class SecureTimings(
    val handshakeMs: Long = 10_000,
    val openResultMs: Long = 10_000,
    val pingIntervalMs: Long = 30_000,
    val confirmMs: Long = 90_000,
    val watchMs: Long = 1_000,
    val paceMs: Long = 20,
    val maxQueuedBytes: Long = 1024 * 1024,
    val windowBytes: Long = FLOW_WINDOW_BYTES,
    val ackStepBytes: Long = FLOW_ACK_STEP_BYTES,
)

/** What one connection needs for its handshake and its open request. It never prints a key or a secret. */
class SecureConnectionParams(
    val purpose: Purpose,
    val agentId: String,
    val sessionId: String,
    val deviceKey: X25519KeyPair,
    val agentKey: ByteArray,
    val hello: DeviceHello,
    val deviceId: String,
    val pairingSecret: String? = null,
    /** The approval ticket that this device holds for the agent. Only a `requests` connection brings one. */
    val approvalTicket: String? = null,
) {
    init {
        require(pairingSecret == null || approvalTicket == null) {
            "an open request never has both a pairing secret and an approval ticket"
        }
        require(approvalTicket == null || purpose == Purpose.REQUESTS) {
            "only a requests connection brings an approval ticket"
        }
    }

    override fun toString(): String = "SecureConnectionParams(${purpose.routeName})"
}

/** The open request: the first message of the device inside the channel. */
internal fun openRequestJson(deviceId: String, pairingSecret: String?, approvalTicket: String?): JsonObject =
    buildJsonObject {
        put("device_id", deviceId)
        pairingSecret?.let { put("pairing_secret", it) }
        approvalTicket?.let { put("approval_ticket", it) }
    }

/** Why this side ended a connection. [closeCode] goes to the relay. */
sealed class SecureEnd(val closeCode: Int, val reason: String) {
    data object HandshakeFailed : SecureEnd(SecureCloseCodes.HANDSHAKE_FAILED, "secure_channel_handshake_failed")

    data object RecordInvalid : SecureEnd(SecureCloseCodes.RECORD_INVALID, "secure_channel_record_invalid")

    data object Timeout : SecureEnd(SecureCloseCodes.TIMEOUT, "secure_channel_timeout")

    /**
     * The agent refused the open request. The answer came inside the channel,
     * so it is a fact. [approvalReason] is the `reason` of the error
     * `approval_refused`.
     */
    data class Refused(val error: String, val approvalReason: String? = null) :
        SecureEnd(1000, "secure_channel_refused")

    data object SendFailed : SecureEnd(1001, "secure_channel_send_failed")
}

/** Calls come from the socket's reader thread and from the timers. [onEnd] comes one time at most. */
interface SecureConnectionEvents {
    /** Message 2 was valid: the agent holds the pinned key. */
    fun onHandshake() {}

    /** The open result was `ok`. Messages can go both ways now. */
    fun onOpen()

    fun onMessage(message: ByteArray)

    fun onEnd(end: SecureEnd)
}

/**
 * The device side of one secure connection over one socket: handshake, open
 * request, open result, then messages in records. It adds what the crypto core
 * leaves out: the time limits, the pings, and the one writer.
 *
 * The owner calls [start] when the socket is open, [onFrame] for each binary
 * message, and [transportGone] when the socket closed by itself. A failed
 * check ends the connection; the owner connects again with a new handshake.
 * Nothing here falls back to plaintext.
 */
class SecureConnection(
    private val params: SecureConnectionParams,
    private val transport: SecureTransport,
    private val events: SecureConnectionEvents,
    parentScope: CoroutineScope,
    /** A clock that counts the time of a device sleep too: the 90-second rule depends on it. */
    private val nowMs: () -> Long = ::sleepCountingClockMs,
    private val timings: SecureTimings = SecureTimings(),
    /** Emits when the app wakes: the confirmation limit is then checked at once, not at the next tick. */
    private val wake: Flow<Unit> = emptyFlow(),
) {
    private enum class Phase { NEW, AWAIT_MESSAGE_2, AWAIT_OPEN_RESULT, OPEN, ENDED }

    private class SentRecord(val size: Int, val sentAt: Long)

    private val scope = CoroutineScope(
        parentScope.coroutineContext + SupervisorJob(parentScope.coroutineContext[Job]),
    )
    private val ended = AtomicBoolean()
    private val outbox = Channel<ByteArray>(Channel.UNLIMITED)
    private val pingDue = Channel<Unit>(Channel.CONFLATED)

    // Signals the writer that a ping of the peer confirmed more records.
    private val confirmed = Channel<Unit>(Channel.CONFLATED)

    // Guarded by itself, with the two values after it.
    private val unconfirmed = ArrayDeque<SentRecord>()
    private var unconfirmedBytes = 0L
    private var firstUnconfirmed = 0L

    private val receivedSincePing = AtomicLong()

    /** When the last ping went out (before the first one: when the channel was made), on [nowMs]. */
    @Volatile
    private var lastPingAt = 0L

    @Volatile
    private var phase = Phase.NEW
    private var handshake: DeviceHandshake? = null

    @Volatile
    private var channel: SecureChannel? = null

    @Volatile
    private var stepTimer: Job? = null

    val handshakeDone: Boolean get() = channel != null

    fun start() {
        if (phase != Phase.NEW || ended.get()) return
        val message1 = try {
            val prologue = buildPrologue(params.purpose, params.agentId, params.sessionId)
            DeviceHandshake(params.deviceKey, params.agentKey, prologue)
                .also { handshake = it }
                .start(params.hello)
        } catch (e: IllegalArgumentException) {
            end(SecureEnd.HandshakeFailed)
            return
        } catch (e: NoiseException) {
            end(SecureEnd.HandshakeFailed)
            return
        }
        phase = Phase.AWAIT_MESSAGE_2
        stepTimer = scope.launch {
            delay(timings.handshakeMs)
            end(SecureEnd.HandshakeFailed)
        }
        if (!transport.send(message1.toByteString())) end(SecureEnd.SendFailed)
    }

    fun onFrame(frame: ByteString) {
        when (phase) {
            Phase.AWAIT_MESSAGE_2 -> readMessage2(frame.toByteArray())
            Phase.AWAIT_OPEN_RESULT, Phase.OPEN -> readRecord(frame.toByteArray())
            Phase.NEW, Phase.ENDED -> Unit
        }
    }

    /** Queues one message for the writer. False when the connection is not open or the message is too long. */
    fun send(message: ByteArray): Boolean {
        if (phase != Phase.OPEN || message.size > MAX_MESSAGE_LEN) return false
        return outbox.trySend(message).isSuccess
    }

    /** The owner found a message that it cannot read: close with 4021. */
    fun rejectMessage() = end(SecureEnd.RecordInvalid)

    /** A normal close by the owner. Reports nothing. */
    fun close() {
        if (!stop()) return
        runCatching { transport.close(1000, "secure_channel_done") }
    }

    /** The socket closed or failed by itself: stop the timers and the writer. Reports nothing. */
    fun transportGone() {
        stop()
    }

    private fun stop(): Boolean {
        if (!ended.compareAndSet(false, true)) return false
        phase = Phase.ENDED
        scope.cancel()
        return true
    }

    private fun end(end: SecureEnd) {
        if (!stop()) return
        runCatching { transport.close(end.closeCode, end.reason) }
        events.onEnd(end)
    }

    private fun readMessage2(message: ByteArray) {
        val secure = try {
            checkNotNull(handshake).finish(message)
        } catch (e: NoiseException) {
            end(SecureEnd.HandshakeFailed)
            return
        }
        stepTimer?.cancel()
        if (ended.get()) return
        channel = secure
        lastPingAt = nowMs()
        phase = Phase.AWAIT_OPEN_RESULT
        events.onHandshake()
        stepTimer = scope.launch {
            delay(timings.openResultMs)
            end(SecureEnd.Timeout)
        }
        scope.launch { write(secure) }
        scope.launch { watchLiveness(secure) }
        scope.launch { wake.collect { closeWhenUnconfirmed(secure) } }
    }

    private fun readRecord(record: ByteArray) {
        val secure = channel ?: return
        // Checked before the record: after a wake, a record that the relay held
        // over the sleep can come before the wake check, and a late ping must not
        // confirm what was already too old.
        if (closeWhenUnconfirmed(secure)) return
        val confirmedBefore = secure.recordsAcked
        val message = try {
            secure.open(record)
        } catch (e: NoiseException) {
            end(SecureEnd.RecordInvalid)
            return
        }
        if (secure.recordsAcked != confirmedBefore) confirmed.trySend(Unit)
        // Flow control, receiver rule: the sender of a long message waits for
        // confirmations, so they must not wait for the 30-second ping.
        if (receivedSincePing.addAndGet(record.size.toLong()) >= timings.ackStepBytes) pingDue.trySend(Unit)
        pingWhenDue()
        if (message == null) return
        if (phase == Phase.OPEN) {
            events.onMessage(message)
        } else {
            readOpenResult(message)
        }
    }

    private fun readOpenResult(message: ByteArray) {
        val result = try {
            Json.parseToJsonElement(message.decodeToString(throwOnInvalidSequence = true)) as? JsonObject
        } catch (e: Exception) {
            null
        }
        val ok = (result?.get("ok") as? JsonPrimitive)?.takeIf { !it.isString }?.booleanOrNull
        if (ok == null) {
            end(SecureEnd.RecordInvalid)
            return
        }
        stepTimer?.cancel()
        if (!ok) {
            val error = (result["error"] as? JsonPrimitive)?.takeIf { it.isString }?.content.orEmpty()
            val reason = (result["reason"] as? JsonPrimitive)?.takeIf { it.isString }?.content
            end(SecureEnd.Refused(error, reason.takeIf { error == OpenRefusal.APPROVAL_REFUSED }))
            return
        }
        if (ended.get()) return
        phase = Phase.OPEN
        events.onOpen()
    }

    /**
     * The one writer of the connection. Record counters grow in the order of
     * the encryption, so only this coroutine encrypts, and it encrypts each
     * fragment just before it goes out: a record that is sealed is on the wire
     * before the next seal. So a ping can take the next counter between two
     * fragments of a long message, and the records of one message stay in order.
     */
    private suspend fun write(secure: SecureChannel) {
        try {
            put(secure, secure.seal(openRequest()).single())
            while (true) {
                select<Unit> {
                    pingDue.onReceive { putPing(secure) }
                    outbox.onReceive { message ->
                        val records = secure.sealEach(message)
                        while (records.hasNext()) {
                            awaitRoom(secure)
                            put(secure, records.next())
                            if (pingDue.tryReceive().isSuccess) putPing(secure)
                        }
                    }
                }
            }
        } catch (e: NoiseException) {
            end(SecureEnd.RecordInvalid)
        }
    }

    /**
     * Flow control, sender rule: no record that carries a message goes out
     * while the unconfirmed bytes are the window or more. The writer waits for
     * a confirmation here. A ping is never held back: a due ping goes out
     * while the writer waits, so the peer's own records stay confirmed.
     */
    private suspend fun awaitRoom(secure: SecureChannel) {
        while (true) {
            val windowFull = unconfirmedBytes(secure) >= timings.windowBytes
            val queueFull = transport.queueSize() > timings.maxQueuedBytes
            if (!windowFull && !queueFull) return
            select<Unit> {
                pingDue.onReceive { putPing(secure) }
                confirmed.onReceive { }
                if (queueFull) onTimeout(timings.paceMs) { }
            }
        }
    }

    // Flow control, receiver rule: sending any ping resets the count of the
    // bytes received since the last one. The reset comes first, so a record
    // that arrives during the seal counts toward the next ping.
    private fun putPing(secure: SecureChannel) {
        receivedSincePing.set(0)
        lastPingAt = nowMs()
        put(secure, secure.ping())
    }

    // The 90-second clock of a record starts here, when the socket takes it,
    // not when its message was queued.
    private fun put(secure: SecureChannel, record: ByteArray) {
        if (!transport.send(record.toByteString())) {
            end(SecureEnd.SendFailed)
            return
        }
        synchronized(unconfirmed) {
            unconfirmed.addLast(SentRecord(record.size, nowMs()))
            unconfirmedBytes += record.size
        }
    }

    /** The sizes of the records on the wire that the peer's last ping count does not cover. */
    private fun unconfirmedBytes(secure: SecureChannel): Long = synchronized(unconfirmed) {
        dropConfirmed(secure)
        unconfirmedBytes
    }

    // One entry for each record, in the order of the counters: entry i is record firstUnconfirmed + i.
    private fun dropConfirmed(secure: SecureChannel) {
        val confirmedRecords = secure.recordsAcked
        while (firstUnconfirmed < confirmedRecords && unconfirmed.isNotEmpty()) {
            unconfirmedBytes -= unconfirmed.removeFirst().size
            firstUnconfirmed++
        }
    }

    // The tick itself can stop while the device sleeps. The check uses the
    // sleep-counting clock, so the first tick after a wake closes a
    // connection whose record waited too long, and [wake] makes that immediate.
    private suspend fun watchLiveness(secure: SecureChannel) {
        while (true) {
            delay(timings.watchMs)
            closeWhenUnconfirmed(secure)
            pingWhenDue()
        }
    }

    // A record can wake the sleeping device for less than one tick, again and
    // again, so a received record asks too. Without that no ping goes out for
    // minutes, and the agent closes with 4027.
    private fun pingWhenDue() {
        if (nowMs() - lastPingAt >= timings.pingIntervalMs) pingDue.trySend(Unit)
    }

    /** Ends the connection with 4027 when a record waited too long for its confirmation. True when it ended. */
    private fun closeWhenUnconfirmed(secure: SecureChannel): Boolean {
        val overdue = synchronized(unconfirmed) {
            dropConfirmed(secure)
            val oldest = unconfirmed.firstOrNull()
            oldest != null && nowMs() - oldest.sentAt >= timings.confirmMs
        }
        if (overdue) end(SecureEnd.Timeout)
        return overdue
    }

    private fun openRequest(): ByteArray =
        openRequestJson(params.deviceId, params.pairingSecret, params.approvalTicket)
            .toString().toByteArray(Charsets.UTF_8)
}
