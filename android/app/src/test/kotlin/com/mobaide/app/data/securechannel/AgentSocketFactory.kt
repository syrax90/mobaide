package com.mobaide.app.data.securechannel

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import okio.ByteString.Companion.toByteString

/**
 * The relay and the agent behind the route of [purpose], for tests only: each
 * socket answers the handshake with [agent], reads the open request, and
 * answers each request with [respond]. Its answers come later on [scope], as
 * the answers of a real socket come on another thread.
 */
internal class AgentSocketFactory(
    private val scope: CoroutineScope,
    private val agentId: String,
    val agent: TestAgent = TestAgent(),
    private val purpose: Purpose = Purpose.REQUESTS,
) : WebSocket.Factory {

    val sockets = ArrayList<Socket>()

    /** The open result that the agent sends. */
    var openResult = """{"ok":true}"""

    /** The close code that the relay answers the connection with, in place of an open socket. */
    var refuseWith: Int? = null

    /** The HTTP status with which the relay refuses the upgrade, before any WebSocket exists. */
    var failUpgradeWith: Int? = null

    /** Runs when the client asks for a socket, before the socket exists. */
    var onNewSocket: (() -> Unit)? = null

    /** The agent's answer to one request, or null for no answer. */
    var respond: (JsonObject) -> String? = { """{"request_id":${it["request_id"]},"status":200,"body":[]}""" }

    inner class Socket(private val request: Request, private val listener: WebSocketListener) : WebSocket {
        val closes = ArrayList<Int>()
        var cancelled = false

        /** The open request and then each request, as the agent read them. */
        val received = ArrayList<JsonObject>()
        private var frames = 0

        override fun request(): Request = request

        override fun queueSize(): Long = 0

        override fun send(text: String): Boolean = false

        override fun send(bytes: ByteString): Boolean {
            val index = frames++
            scope.launch { answer(index, bytes.toByteArray()) }
            return true
        }

        override fun close(code: Int, reason: String?): Boolean {
            closes += code
            return true
        }

        override fun cancel() {
            cancelled = true
        }

        fun closeFromRelay(code: Int) = listener.onClosed(this, code, "")

        fun fromAgent(message: String) = fromAgent(message.toByteArray(Charsets.UTF_8))

        fun fromAgent(message: ByteArray) {
            agent.channel.seal(message).forEach { listener.onMessage(this, it.toByteString()) }
        }

        private fun answer(index: Int, frame: ByteArray) {
            if (closes.isNotEmpty()) return
            if (index == 0) {
                val message2 = try {
                    agent.answer(frame, buildPrologue(purpose, agentId))
                } catch (e: NoiseException) {
                    closeFromRelay(SecureCloseCodes.HANDSHAKE_FAILED)
                    return
                }
                listener.onMessage(this, message2.toByteString())
                return
            }
            val message = agent.open(frame) ?: return
            val parsed = Json.parseToJsonElement(message).jsonObject
            received += parsed
            if (index == 1) fromAgent(openResult) else respond(parsed)?.let(::fromAgent)
        }
    }

    override fun newWebSocket(request: Request, listener: WebSocketListener): WebSocket {
        onNewSocket?.invoke()
        val socket = Socket(request, listener)
        sockets += socket
        scope.launch {
            val refusal = refuseWith
            val status = failUpgradeWith
            if (status != null) {
                listener.onFailure(
                    socket,
                    java.net.ProtocolException("Expected HTTP 101 response but was '$status'"),
                    Response.Builder().request(request).protocol(Protocol.HTTP_1_1).code(status).message("").build(),
                )
            } else if (refusal != null) {
                socket.closeFromRelay(refusal)
            } else {
                listener.onOpen(
                    socket,
                    Response.Builder().request(request).protocol(Protocol.HTTP_1_1).code(101).message("").build(),
                )
            }
        }
        return socket
    }
}
