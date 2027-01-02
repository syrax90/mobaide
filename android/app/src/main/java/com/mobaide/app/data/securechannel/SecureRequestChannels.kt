package com.mobaide.app.data.securechannel

import java.security.SecureRandom
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicBoolean
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.emptyFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.put
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import okio.ByteString.Companion.toByteString

/** One agent API call as the request channel carries it. [path] starts with `/api/`. */
class SecureRequest(
    val method: String,
    val path: String,
    val query: Map<String, String> = emptyMap(),
    val body: JsonElement? = null,
)

/**
 * The answer to a [SecureRequest]: the HTTP status and body that the proxy
 * route gives for the same call. [fromAgent] is true only for an answer that
 * the agent sent inside the secure channel; a close, an open result, a time
 * limit and every other answer that this app makes itself have it false.
 */
class SecureResponse(val status: Int, val body: JsonElement?, val fromAgent: Boolean = false) {
    companion object {
        fun detail(status: Int, detail: String) =
            SecureResponse(status, buildJsonObject { put("detail", detail) })
    }
}

sealed interface EnrolOutcome {
    /** The open result was `ok`: the agent enrolled this device, and the agent key can be pinned. */
    data object Enrolled : EnrolOutcome

    /** The agent refused, inside the channel. [error] is an open result code. */
    data class Refused(val error: String) : EnrolOutcome

    data object HandshakeFailed : EnrolOutcome

    /** No answer in time, or the socket closed. [closeCode] is a hint. */
    data class Unreachable(val closeCode: Int? = null) : EnrolOutcome
}

/**
 * The request channel: one `requests` secure connection for each agent, opened
 * when a call needs it and closed after [idleCloseMs] without a call.
 *
 * Each call gets a new request ID from 128 random bits, so the agent's "one
 * time only" rule never meets a repeated ID from this class. A call that ends
 * with 503 because the connection closed is not sent again here: the caller
 * decides, as on the proxy route.
 */
class SecureRequestChannels(
    private val sockets: WebSocket.Factory,
    private val monitor: SecureChannelMonitor,
    private val scope: CoroutineScope,
    private val randomBytes: (Int) -> ByteArray = { ByteArray(it).also(SecureRandom()::nextBytes) },
    private val nowMs: () -> Long = ::sleepCountingClockMs,
    private val timings: SecureTimings = SecureTimings(),
    private val requestTimeoutMs: Long = 30_000,
    private val idleCloseMs: Long = 60_000,
    private val reopenDelayMs: Long = 1_000,
    /** The longest time a failed open holds new connections back. */
    private val refusalHoldMs: Long = 30_000,
    private val wake: Flow<Unit> = emptyFlow(),
    /**
     * True when the rule "three failed handshakes in a row while the agent is
     * online" is met for the agent. One failed handshake is not "key changed":
     * until then a call gets the same answer as for an agent that is offline.
     */
    private val keyChanged: (agentId: String) -> Boolean = { false },
    /** The answer text after `device_not_enrolled`: an approval on the way and a ticket that waits have their own. */
    private val removedDetail: (agentId: String) -> String = { DEVICE_REMOVED_DETAIL },
) {
    private val openListeners = java.util.concurrent.CopyOnWriteArrayList<(String) -> Unit>()

    /**
     * Called with the agent ID each time a request channel opens (open result
     * `ok`): the order queue sends what waits for that agent.
     */
    fun addOpenListener(listener: (agentId: String) -> Unit) {
        openListeners += listener
    }

    private sealed interface Opening {
        data object Open : Opening
        class Failed(val response: SecureResponse, val outcome: EnrolOutcome) : Opening
    }

    private inner class Link(
        val agentId: String,
        val url: String,
        private val report: Boolean,
        params: SecureConnectionParams,
    ) : WebSocketListener(), SecureTransport, SecureConnectionEvents {

        val opening = CompletableDeferred<Opening>()
        val pending = ConcurrentHashMap<String, CompletableDeferred<SecureResponse>>()

        // The first end event counts: the socket's close, a local failure, or shutDown().
        private val done = AtomicBoolean()

        @Volatile
        var gone = false

        // Closed by this device (close(), a pin change), not by the network:
        // the next call opens a new connection at once.
        @Volatile
        var closedLocally = false

        @Volatile
        private var raw: WebSocket? = null

        @Volatile
        private var idle: Job? = null

        @Volatile
        private var sentMessage1 = false

        private val approvalTicket = params.approvalTicket
        // Built with the link, so a close() from another thread finds it as soon
        // as the link is in [links].
        val connection = SecureConnection(params, this, this, scope, nowMs, timings, wake)

        fun connect() {
            if (done.get()) return
            val socket = sockets.newWebSocket(Request.Builder().url(url).build(), this)
            if (raw == null) raw = socket
            // A shutDown() during the open saw no socket to close.
            if (done.get()) socket.cancel()
        }

        override fun send(frame: ByteString): Boolean = raw?.send(frame) ?: false

        override fun queueSize(): Long = raw?.queueSize() ?: 0L

        override fun close(code: Int, reason: String) {
            raw?.close(code, reason)
        }

        override fun onOpen(webSocket: WebSocket, response: Response) {
            raw = webSocket
            sentMessage1 = true
            connection.start()
        }

        override fun onMessage(webSocket: WebSocket, bytes: ByteString) = connection.onFrame(bytes)

        override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
            webSocket.close(code, reason)
        }

        override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
            if (!done.compareAndSet(false, true)) return
            if (sentMessage1 && !connection.handshakeDone && code == SecureCloseCodes.HANDSHAKE_FAILED) {
                if (report) {
                    handshakeFailures.merge(agentId, 1, Int::plus)
                    monitor.handshakeFailed(agentId)
                }
                finish(handshakeFailureAnswer(), EnrolOutcome.HandshakeFailed)
            } else {
                finish(responseForClose(code), EnrolOutcome.Unreachable(code))
            }
        }

        override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
            if (!done.compareAndSet(false, true)) return
            // The relay refuses a bad token before it accepts the WebSocket: the
            // upgrade fails with HTTP 401 or 403. That is "unauthorized", so the
            // caller refreshes the token one time and calls again.
            val refused = !sentMessage1 && (response?.code == 401 || response?.code == 403)
            val answer = if (refused) unauthorized() else unavailable(OFFLINE_DETAIL)
            finish(answer, EnrolOutcome.Unreachable())
        }

        override fun onHandshake() {
            if (report) monitor.handshakeSucceeded(agentId)
        }

        override fun onOpen() {
            if (report) {
                handshakeFailures.remove(agentId)
                monitor.opened(agentId)
                approvalTicket?.let { monitor.ticketAccepted(agentId, it) }
            }
            opening.complete(Opening.Open)
            restartIdleTimer()
            if (report) openListeners.forEach { it(agentId) }
        }

        override fun onMessage(message: ByteArray) {
            val response = try {
                Json.parseToJsonElement(message.decodeToString(throwOnInvalidSequence = true)) as? JsonObject
            } catch (e: Exception) {
                null
            }
            val requestId = (response?.get("request_id") as? JsonPrimitive)?.takeIf { it.isString }?.content
            val status = (response?.get("status") as? JsonPrimitive)?.takeIf { !it.isString }?.intOrNull
            if (requestId == null || status == null) {
                connection.rejectMessage()
                return
            }
            pending.remove(requestId)?.complete(SecureResponse(status, response["body"], fromAgent = true))
        }

        override fun onEnd(end: SecureEnd) {
            if (!done.compareAndSet(false, true)) return
            when (end) {
                SecureEnd.HandshakeFailed -> {
                    if (report) {
                        handshakeFailures.merge(agentId, 1, Int::plus)
                        monitor.handshakeFailed(agentId)
                    }
                    finish(handshakeFailureAnswer(), EnrolOutcome.HandshakeFailed)
                }
                is SecureEnd.Refused -> {
                    val refusedTicket = approvalTicket?.takeIf { end.error == OpenRefusal.APPROVAL_REFUSED }
                    // A reason that is missing reads as one that this app does not know.
                    val reason = end.approvalReason ?: ApprovalRefusal.TICKET_INVALID
                    if (report) {
                        monitor.refused(agentId, end.error)
                        refusedTicket?.let { monitor.ticketRefused(agentId, it, reason) }
                    }
                    // An unknown error is a refusal too: no plaintext, the generic text.
                    val detail = when {
                        end.error == OpenRefusal.DEVICE_NOT_ENROLLED -> removedDetail(agentId)
                        end.error == OpenRefusal.BROWSERS_REFUSED -> BROWSERS_REFUSED_DETAIL
                        refusedTicket != null -> ApprovalRefusal.text(reason)
                        else -> OFFLINE_DETAIL
                    }
                    finish(unavailable(detail), EnrolOutcome.Refused(end.error))
                }
                else -> finish(unavailable(OFFLINE_DETAIL), EnrolOutcome.Unreachable())
            }
        }

        private fun handshakeFailureAnswer(): SecureResponse =
            unavailable(if (report && keyChanged(agentId)) KEY_CHANGED_DETAIL else OFFLINE_DETAIL)

        /** The connection is gone: each open request gets 503. */
        private fun finish(answer: SecureResponse, outcome: EnrolOutcome) {
            gone = true
            idle?.cancel()
            connection.transportGone()
            links.remove(agentId, this)
            opening.complete(Opening.Failed(answer, outcome))
            for (requestId in pending.keys.toList()) {
                pending.remove(requestId)?.complete(unavailable(OFFLINE_DETAIL))
            }
        }

        fun shutDown() {
            if (!done.compareAndSet(false, true)) return
            closedLocally = true
            connection.close()
            finish(unavailable(OFFLINE_DETAIL), EnrolOutcome.Unreachable())
        }

        fun restartIdleTimer() {
            idle?.cancel()
            if (gone) return
            idle = scope.launch {
                delay(idleCloseMs)
                if (pending.isEmpty()) shutDown() else restartIdleTimer()
            }
        }
    }

    private val links = ConcurrentHashMap<String, Link>()

    private class Failure(val atMs: Long, val response: SecureResponse, val holdMs: Long)

    // A connection that did not open is not tried again for a while: a burst of
    // calls, or a screen that polls a computer it cannot reach, then costs one
    // socket, not one for each call. See [holdAfter].
    private val recentFailures = ConcurrentHashMap<String, Failure>()

    // Failed handshakes in a row, for each agent, until a connection opens.
    private val handshakeFailures = ConcurrentHashMap<String, Int>()

    /**
     * Runs one agent API call on the request channel of [agentId]. [url] and
     * [params] are used only when a new connection must open. The answer is
     * always a response: 504 after the 30-second limit, 503 when the
     * connection closed or cannot open, 401 when the relay refused the token.
     * [requestId] is for a queued order that goes out again: every other call
     * gets a new one.
     */
    suspend fun execute(
        agentId: String,
        url: String,
        params: SecureConnectionParams,
        request: SecureRequest,
        requestId: String? = null,
    ): SecureResponse {
        heldAnswer(agentId)?.let { return it }
        val answer = withTimeoutOrNull(requestTimeoutMs) {
            val link = linkFor(agentId, url, params)
            awaitOpen(link)?.let { return@withTimeoutOrNull it }
            val id = requestId ?: randomBytes(REQUEST_ID_BYTES).toByteString().hex()
            val reply = CompletableDeferred<SecureResponse>()
            link.pending[id] = reply
            try {
                if (link.gone || !link.connection.send(encode(id, request))) {
                    return@withTimeoutOrNull unavailable(OFFLINE_DETAIL)
                }
                reply.await()
            } finally {
                link.pending.remove(id)
                link.restartIdleTimer()
            }
        }
        return answer ?: SecureResponse.detail(504, TIMEOUT_DETAIL)
    }

    /**
     * Opens the request channel of [agentId] when it is not open, and sends
     * no call: the open request alone brings the approval ticket of [params]
     * to the agent. Null when the channel is open, else the answer that a
     * call would get.
     */
    suspend fun open(agentId: String, url: String, params: SecureConnectionParams): SecureResponse? {
        heldAnswer(agentId)?.let { return it }
        var opened = false
        val failure = withTimeoutOrNull(requestTimeoutMs) {
            awaitOpen(linkFor(agentId, url, params)).also { opened = it == null }
        }
        return if (opened) null else failure ?: SecureResponse.detail(504, TIMEOUT_DETAIL)
    }

    private fun heldAnswer(agentId: String): SecureResponse? {
        val failure = recentFailures[agentId] ?: return null
        if (nowMs() - failure.atMs < failure.holdMs) return failure.response
        recentFailures.remove(agentId, failure)
        return null
    }

    /** Waits for the open result of [link]. Null when it is open, else the answer for its calls. */
    private suspend fun awaitOpen(link: Link): SecureResponse? =
        when (val opening = link.opening.await()) {
            is Opening.Failed -> {
                // Not a 401: the caller refreshes the token and calls again at once.
                if (opening.response.status == 503 && !link.closedLocally) {
                    recentFailures[link.agentId] =
                        Failure(nowMs(), opening.response, holdAfter(link.agentId, opening.outcome))
                }
                opening.response
            }
            Opening.Open -> null
        }

    /**
     * Opens one `requests` connection whose open request holds a pairing
     * secret, waits for the open result, and closes the connection. It is not
     * the request channel of the agent: the next call opens that one with the
     * pinned key.
     */
    suspend fun enrol(url: String, params: SecureConnectionParams): EnrolOutcome {
        require(params.pairingSecret != null) { "an enrolment needs a pairing secret" }
        val link = Link(params.agentId, url, report = false, params)
        val opening = try {
            link.connect()
            withTimeoutOrNull(requestTimeoutMs) { link.opening.await() }
        } finally {
            link.shutDown()
        }
        return when (opening) {
            null -> EnrolOutcome.Unreachable()
            Opening.Open -> EnrolOutcome.Enrolled
            is Opening.Failed -> opening.outcome
        }
    }

    /** Closes the request channel of one agent, or of every agent. The next call opens a new one. */
    fun close(agentId: String? = null) {
        if (agentId == null) {
            recentFailures.clear()
            handshakeFailures.clear()
        } else {
            recentFailures.remove(agentId)
            handshakeFailures.remove(agentId)
        }
        val closing = if (agentId == null) links.values.toList() else listOfNotNull(links[agentId])
        closing.forEach { it.shutDown() }
    }

    /**
     * How long a failed open holds new connections back. "Removed" lasts
     * until the user acts: [refusalHoldMs]. Failed handshakes in a row mean
     * that the key of the computer changed: [reopenDelayMs], doubled after
     * each one, up to [refusalHoldMs]. Anything else: [reopenDelayMs].
     */
    private fun holdAfter(agentId: String, outcome: EnrolOutcome): Long = when {
        outcome is EnrolOutcome.Refused &&
            (outcome.error == OpenRefusal.DEVICE_NOT_ENROLLED || outcome.error == OpenRefusal.BROWSERS_REFUSED) ->
            refusalHoldMs
        outcome is EnrolOutcome.HandshakeFailed -> {
            val doublings = ((handshakeFailures[agentId] ?: 1) - 1).coerceIn(0, MAX_HOLD_DOUBLINGS)
            minOf(refusalHoldMs, reopenDelayMs shl doublings)
        }
        else -> reopenDelayMs
    }

    private fun linkFor(agentId: String, url: String, params: SecureConnectionParams): Link {
        while (true) {
            links[agentId]?.takeIf { !it.gone }?.let { return it }
            val fresh = Link(agentId, url, report = true, params)
            val raced = links.putIfAbsent(agentId, fresh)
            if (raced == null) {
                fresh.connect()
                return fresh
            }
            // Never published: stop its connection, or its job stays in the scope.
            fresh.connection.transportGone()
            if (raced.gone) links.remove(agentId, raced)
        }
    }

    private fun encode(requestId: String, request: SecureRequest): ByteArray = buildJsonObject {
        put("request_id", requestId)
        put("method", request.method)
        put("path", request.path)
        if (request.query.isNotEmpty()) {
            put("query", JsonObject(request.query.mapValues { JsonPrimitive(it.value) }))
        }
        request.body?.let { put("body", it) }
    }.toString().toByteArray(Charsets.UTF_8)

    private fun responseForClose(code: Int): SecureResponse = when (code) {
        AUTH_FAILED_CLOSE_CODE, ACCOUNT_REMOVED_CLOSE_CODE -> unauthorized()
        FORBIDDEN_CLOSE_CODE -> SecureResponse.detail(403, "Token not valid for this agent")
        else -> unavailable(OFFLINE_DETAIL)
    }

    private fun unavailable(detail: String) = SecureResponse.detail(503, detail)

    private fun unauthorized() = SecureResponse.detail(401, "Session expired")

    companion object {
        const val DEVICE_REMOVED_DETAIL = "This device was removed from this computer."
        const val KEY_CHANGED_DETAIL = "This computer's key changed."
        const val BROWSERS_REFUSED_DETAIL = "This computer does not accept browsers."
        const val APPROVAL_PENDING_DETAIL = "Waiting for the approval to reach this computer."

        // The relay's proxy route answers with the same two texts.
        private const val OFFLINE_DETAIL = "Agent is offline"
        private const val TIMEOUT_DETAIL = "Agent did not respond in time"

        private const val REQUEST_ID_BYTES = 16
        private const val MAX_HOLD_DOUBLINGS = 16
        private const val AUTH_FAILED_CLOSE_CODE = 4001
        private const val FORBIDDEN_CLOSE_CODE = 4003
        private const val ACCOUNT_REMOVED_CLOSE_CODE = 4010
    }
}
