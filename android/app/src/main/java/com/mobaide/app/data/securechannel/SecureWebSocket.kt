package com.mobaide.app.data.securechannel

import java.util.concurrent.atomic.AtomicBoolean
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.emptyFlow
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonPrimitive
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import okio.ByteString.Companion.toByteString

/**
 * Opens the realtime connections of a pinned agent. The listener sees the same
 * events as on a plaintext route: `onOpen` after the open result `ok`, then
 * each decrypted message as text or as bytes, then one `onClosed` or
 * `onFailure`. So the reconnect logic above stays as it is, and each new
 * attempt runs a new handshake.
 */
class SecureSocketOpener(
    private val monitor: SecureChannelMonitor,
    private val scope: CoroutineScope,
    private val nowMs: () -> Long = ::sleepCountingClockMs,
    private val timings: SecureTimings = SecureTimings(),
    private val wake: Flow<Unit> = emptyFlow(),
) {
    fun open(
        sockets: WebSocket.Factory,
        request: Request,
        params: SecureConnectionParams,
        listener: WebSocketListener,
    ): WebSocket = SecureWebSocket(request, params, listener, monitor, scope, nowMs, timings, wake).also { it.connect(sockets) }
}

private class SecureWebSocket(
    private val request: Request,
    private val params: SecureConnectionParams,
    private val listener: WebSocketListener,
    private val monitor: SecureChannelMonitor,
    scope: CoroutineScope,
    nowMs: () -> Long,
    timings: SecureTimings,
    wake: Flow<Unit>,
) : WebSocket, SecureConnectionEvents {

    // One end event for the listener: a local failure, the socket's own close, or none after close().
    private val finished = AtomicBoolean()

    @Volatile
    private var raw: WebSocket? = null

    @Volatile
    private var upgrade: Response? = null

    @Volatile
    private var sentMessage1 = false

    private val transport = object : SecureTransport {
        override fun send(frame: ByteString): Boolean = raw?.send(frame) ?: false

        override fun queueSize(): Long = raw?.queueSize() ?: 0L

        override fun close(code: Int, reason: String) {
            raw?.close(code, reason)
        }
    }

    private val connection = SecureConnection(params, transport, this, scope, nowMs, timings, wake)

    fun connect(sockets: WebSocket.Factory) {
        val socket = sockets.newWebSocket(request, RawListener())
        if (raw == null) raw = socket
    }

    private inner class RawListener : WebSocketListener() {
        override fun onOpen(webSocket: WebSocket, response: Response) {
            raw = webSocket
            upgrade = response
            sentMessage1 = true
            connection.start()
        }

        override fun onMessage(webSocket: WebSocket, bytes: ByteString) = connection.onFrame(bytes)

        // A text message is never agent data: only the relay can send one. It has no effect.
        override fun onMessage(webSocket: WebSocket, text: String) = Unit

        override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
            webSocket.close(code, reason)
        }

        override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
            if (!finished.compareAndSet(false, true)) return
            noteClose(code)
            connection.transportGone()
            listener.onClosed(this@SecureWebSocket, code, reason)
        }

        override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
            if (!finished.compareAndSet(false, true)) return
            connection.transportGone()
            listener.onFailure(this@SecureWebSocket, t, response)
        }
    }

    /**
     * The agent could not read message 1 and asked the relay to close with
     * 4020. The code is a hint: it only counts toward the "key changed" notice.
     */
    private fun noteClose(code: Int) {
        if (sentMessage1 && !connection.handshakeDone && code == SecureCloseCodes.HANDSHAKE_FAILED) {
            monitor.handshakeFailed(params.agentId)
        }
    }

    override fun onHandshake() = monitor.handshakeSucceeded(params.agentId)

    override fun onOpen() {
        monitor.opened(params.agentId)
        if (!finished.get()) listener.onOpen(this, checkNotNull(upgrade))
    }

    override fun onMessage(message: ByteArray) {
        if (finished.get()) return
        if (params.purpose == Purpose.SESSION_IO) {
            listener.onMessage(this, message.toByteString())
            return
        }
        val text = try {
            message.decodeToString(throwOnInvalidSequence = true).also {
                // The parser takes a bare word as a value; no stream sends one.
                require(Json.parseToJsonElement(it) !is JsonPrimitive)
            }
        } catch (e: Exception) {
            connection.rejectMessage()
            return
        }
        listener.onMessage(this, text)
    }

    override fun onEnd(end: SecureEnd) {
        when (end) {
            SecureEnd.HandshakeFailed -> monitor.handshakeFailed(params.agentId)
            is SecureEnd.Refused -> monitor.refused(params.agentId, end.error)
            else -> Unit
        }
        if (finished.compareAndSet(false, true)) listener.onClosed(this, end.closeCode, end.reason)
    }

    override fun request(): Request = request

    override fun queueSize(): Long = raw?.queueSize() ?: 0L

    override fun send(text: String): Boolean = connection.send(text.toByteArray(Charsets.UTF_8))

    override fun send(bytes: ByteString): Boolean = connection.send(bytes.toByteArray())

    override fun close(code: Int, reason: String?): Boolean {
        finished.set(true)
        connection.transportGone()
        return raw?.close(code, reason) ?: false
    }

    override fun cancel() {
        finished.set(true)
        connection.transportGone()
        raw?.cancel()
    }
}
