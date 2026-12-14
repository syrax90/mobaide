package com.mobaide.app.data.events

import com.mobaide.app.data.auth.SessionManager
import com.mobaide.app.data.network.ApiException
import com.mobaide.app.data.network.RestApi
import com.mobaide.app.data.network.WebSocketConnection
import com.mobaide.app.data.network.WsEvent
import com.mobaide.app.data.network.dto.ChatRespondRequest
import com.mobaide.app.data.network.dto.SessionResponse
import com.mobaide.app.data.network.dto.WorkspaceInfo
import com.mobaide.app.data.network.dto.WorkspaceOrderRequest
import com.mobaide.app.data.repository.upsert
import com.mobaide.app.data.securechannel.isValidAgentId
import java.util.Base64
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicBoolean
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Job
import kotlinx.coroutines.cancelChildren
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.longOrNull
import okhttp3.Interceptor
import okhttp3.OkHttpClient

/** One other agent's lists, as its own events channel pushes them. */
data class OtherAgentState(
    val connected: Boolean = false,
    /** [sessions] is a snapshot this socket pushed and the socket is still up
     *  (the [com.mobaide.app.data.repository.SessionRepository] rule). */
    val synced: Boolean = false,
    val sessions: List<SessionResponse> = emptyList(),
    val workspaces: List<WorkspaceInfo> = emptyList(),
    /** Counts the workspace snapshots the socket pushed (see [OtherAgentChannels.reorderWorkspaces]). */
    val workspaceSnapshots: Int = 0,
)

/** The events socket of one other agent, as [OtherAgentChannels] drives it. */
interface AgentEventsSocket {
    val events: Flow<WsEvent>
    fun connect()
    fun disconnect()
}

/**
 * Opens the events socket of [agentId] with the token [token] gives for each
 * attempt. The socket calls [onStopped] when it stops for good: `true` when
 * the agent rejected the token, `false` when an attempt opened nothing.
 */
fun interface AgentEventsSocketFactory {
    fun open(agentId: String, token: () -> String?, onStopped: (rejected: Boolean) -> Unit): AgentEventsSocket
}

fun WebSocketConnection.asAgentEventsSocket(): AgentEventsSocket {
    val connection = this
    return object : AgentEventsSocket {
        override val events: Flow<WsEvent> = connection.events
        override fun connect() = connection.connect()
        override fun disconnect() = connection.disconnect()
    }
}

/** A hold on one agent's channel. [release] may be called more than once. */
fun interface AgentChannelHold {
    fun release()
}

/**
 * The events channels of the account's other online agents, for the sessions
 * panel's tree. The app talks to one connected agent: its token, bus and
 * repositories serve that agent only. Each other agent here gets its own
 * minted token, kept in memory only (never in the token store, which would
 * change the connected agent), and its own `ws/events` socket, of which only
 * the session and workspace lists are kept.
 *
 * Holds are counted: a channel opens on its first hold and closes [lingerMs]
 * after its last release, so reopening the panel or moving to another session
 * (a new screen) does not reconnect. Every channel closes when the app leaves
 * FullyConnected, and a sign-out also forgets the tokens.
 */
class OtherAgentChannels(
    authState: StateFlow<SessionManager.AuthState>,
    private val connectedAgentId: () -> String?,
    private val sockets: AgentEventsSocketFactory,
    private val mintToken: suspend (agentId: String) -> String,
    private val http: OkHttpClient,
    private val relayUrl: () -> String?,
    private val scope: CoroutineScope,
    private val nowMs: () -> Long = System::currentTimeMillis,
    private val lingerMs: Long = LINGER_MS,
) {
    private class CachedToken(val token: String, val expiresAtMs: Long?)

    private class Channel(val agentId: String) {
        var holds = 0
        var loop: Job? = null
        var linger: Job? = null

        // Bumped on every open and close: a loop that was closed cannot publish.
        var run = 0
    }

    private val lock = Any()
    private val channels = HashMap<String, Channel>()
    private var active = false

    private val tokens = ConcurrentHashMap<String, CachedToken>()
    private val mintLocks = ConcurrentHashMap<String, Mutex>()

    // Bumped when the tokens are forgotten, so a mint in flight across a
    // sign-out cannot bring its token back.
    @Volatile
    private var tokenEpoch = 0

    private val _states = MutableStateFlow<Map<String, OtherAgentState>>(emptyMap())

    /** The state of each open channel by agent ID; an agent with no entry is not synced. */
    val states: StateFlow<Map<String, OtherAgentState>> = _states.asStateFlow()

    init {
        scope.launch {
            authState.collect { state ->
                if (state == SessionManager.AuthState.Unauthenticated) {
                    tokenEpoch++
                    tokens.clear()
                }
                synchronized(lock) {
                    active = state == SessionManager.AuthState.FullyConnected
                    for (channel in channels.values.toList()) {
                        if (active) {
                            if (channel.holds > 0 && channel.loop == null) open(channel)
                        } else {
                            close(channel, forget = channel.holds == 0)
                        }
                    }
                }
            }
        }
    }

    /** Opens the channel of [agentId] unless it is open; the hold keeps it open. */
    fun acquire(agentId: String): AgentChannelHold {
        if (!isValidAgentId(agentId)) return AgentChannelHold {}
        synchronized(lock) {
            val channel = channels.getOrPut(agentId) { Channel(agentId) }
            channel.holds++
            channel.linger?.cancel()
            channel.linger = null
            if (active && channel.loop == null) open(channel)
        }
        val released = AtomicBoolean(false)
        return AgentChannelHold { if (released.compareAndSet(false, true)) release(agentId) }
    }

    private fun release(agentId: String) {
        synchronized(lock) {
            val channel = channels[agentId] ?: return
            channel.holds--
            if (channel.holds > 0) return
            channel.linger = scope.launch {
                delay(lingerMs)
                synchronized(lock) {
                    if (channel.holds == 0 && channels[agentId] === channel) close(channel, forget = true)
                }
            }
        }
    }

    // Both run under [lock].
    private fun open(channel: Channel) {
        // The connected agent's lists come from its own bus and repositories.
        if (channel.agentId == connectedAgentId()) return
        val run = ++channel.run
        channel.loop = scope.launch {
            runChannel(channel.agentId) { change -> publish(channel, run, change) }
        }
    }

    private fun close(channel: Channel, forget: Boolean) {
        channel.run++
        channel.loop?.cancel()
        channel.loop = null
        channel.linger?.cancel()
        channel.linger = null
        if (forget) channels.remove(channel.agentId)
        _states.update { it - channel.agentId }
    }

    private fun publish(channel: Channel, run: Int, change: (OtherAgentState) -> OtherAgentState) {
        synchronized(lock) {
            if (channels[channel.agentId] !== channel || channel.run != run) return
            _states.update { states ->
                states + (channel.agentId to change(states[channel.agentId] ?: OtherAgentState()))
            }
        }
    }

    /**
     * One channel for as long as it is held: a token, a socket until it stops
     * for good, then again after a delay that grows while nothing connects.
     */
    private suspend fun runChannel(agentId: String, publish: ((OtherAgentState) -> OtherAgentState) -> Unit) {
        var retryMs = INITIAL_RETRY_MS
        while (true) {
            val token = try {
                tokenFor(agentId)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                null
            }
            if (token != null) {
                val rejected = runSocket(agentId, publish) { retryMs = INITIAL_RETRY_MS }
                // The agent refused this token: the next attempt mints a new one.
                if (rejected) tokens.remove(agentId)
            }
            delay(retryMs)
            retryMs = (retryMs * 2).coerceAtMost(MAX_RETRY_MS)
        }
    }

    /** Runs one socket until it stops for good; true when it stopped on a rejected token. */
    private suspend fun runSocket(
        agentId: String,
        publish: ((OtherAgentState) -> OtherAgentState) -> Unit,
        onConnected: () -> Unit,
    ): Boolean {
        val stopped = CompletableDeferred<Boolean>()
        // An expired token stops the socket at its next attempt: the loop mints again.
        val socket = sockets.open(agentId, token = { validToken(agentId) }, onStopped = { stopped.complete(it) })
        try {
            return coroutineScope {
                // Subscribed before connect(), as AgentEventBus does, so the
                // first snapshot cannot pass before the collector attaches.
                launch(start = CoroutineStart.UNDISPATCHED) {
                    socket.events.collect { event ->
                        if (event == WsEvent.Connected) onConnected()
                        handle(event, publish)
                    }
                }
                socket.connect()
                stopped.await().also { coroutineContext.cancelChildren() }
            }
        } finally {
            socket.disconnect()
            publish { it.copy(connected = false, synced = false) }
        }
    }

    private fun handle(event: WsEvent, publish: ((OtherAgentState) -> OtherAgentState) -> Unit) {
        when (event) {
            WsEvent.Connected -> publish { it.copy(connected = true) }
            WsEvent.Disconnected, is WsEvent.Error -> publish { it.copy(connected = false, synced = false) }
            is WsEvent.Message -> when (val typed = AgentEnvelopes.parse(event.text)) {
                is AgentEvent.SessionsChanged -> publish { it.copy(sessions = typed.sessions, synced = true) }
                is AgentEvent.SessionUpdated -> publish { it.copy(sessions = it.sessions.upsert(typed.session)) }
                is AgentEvent.WorkspacesChanged -> publish {
                    it.copy(workspaces = typed.workspaces, workspaceSnapshots = it.workspaceSnapshots + 1)
                }
                else -> Unit
            }
            is WsEvent.Binary -> Unit
        }
    }

    /** The cached token of [agentId] while it is good for more than a minute, else null. */
    private fun validToken(agentId: String): String? {
        val cached = tokens[agentId] ?: return null
        val expiresAt = cached.expiresAtMs ?: return cached.token
        return cached.token.takeIf { expiresAt - nowMs() > TOKEN_MARGIN_MS }
    }

    private suspend fun tokenFor(agentId: String): String =
        mintLocks.getOrPut(agentId) { Mutex() }.withLock {
            validToken(agentId) ?: run {
                val epoch = tokenEpoch
                val minted = mintToken(agentId)
                if (epoch == tokenEpoch) tokens[agentId] = CachedToken(minted, jwtExpiryMs(minted))
                minted
            }
        }

    /**
     * Stops [sessionId] on [agentId] with that agent's own token, through the
     * connected agent's [RestApi] call at that agent's relay address. The
     * client routes the call as the secure channel decides for that agent. A
     * 401 mints a new token and tries once more; a 404 means the session is
     * already gone, so the stop counts as done. Any other refusal throws
     * [ApiException].
     */
    suspend fun stopSession(agentId: String, sessionId: String, force: Boolean, removeWorktree: Boolean) {
        try {
            withAgentApi(agentId) { it.deleteSession(sessionId, force, removeWorktree) }
        } catch (e: ApiException) {
            if (e.code != 404) throw e
        }
    }

    /**
     * Saves the whole workspace order of [agentId] (`PATCH /api/projects/order`)
     * the way [stopSession] reaches that agent. The answer, the agent's
     * re-sorted list, goes into its open channel's state at once rather than
     * waiting for the `projects.changed` echo, unless a snapshot landed
     * meanwhile: it may be newer, and the save's own echo follows.
     */
    suspend fun reorderWorkspaces(agentId: String, names: List<String>): List<WorkspaceInfo> {
        val before = _states.value[agentId]?.workspaceSnapshots
        val saved = withAgentApi(agentId) { it.reorderWorkspaces(WorkspaceOrderRequest(names)) }
        synchronized(lock) {
            _states.update { states ->
                val state = states[agentId] ?: return@update states
                if (state.workspaceSnapshots != before) return@update states
                states + (agentId to state.copy(workspaces = saved))
            }
        }
        return saved
    }

    /**
     * Answers the chat request [body] names in [sessionId] on [agentId], the
     * way [stopSession] reaches that agent. Any refusal throws [ApiException].
     */
    suspend fun respondToChatRequest(agentId: String, sessionId: String, body: ChatRespondRequest) {
        withAgentApi(agentId) { it.respondToChatRequest(sessionId, body) }
    }

    /**
     * Runs [call] on the [RestApi] of [agentId]: that agent's own token, at its
     * relay address. A 401 mints a new token and tries once more; any other
     * refusal throws [ApiException].
     */
    private suspend fun <T> withAgentApi(agentId: String, call: suspend (RestApi) -> T): T {
        // The ID goes into the base URL, which RestApi does not check.
        if (!isValidAgentId(agentId)) throw ApiException(400, """{"detail":"Invalid agent ID"}""")
        val relay = relayUrl()?.trimEnd('/') ?: throw IllegalStateException("No relay server URL")
        suspend fun attempt(token: String) = call(RestApi(http.withBearer(token)) { "$relay/proxy/$agentId" })
        return try {
            attempt(tokenFor(agentId))
        } catch (e: ApiException) {
            if (e.code != 401) throw e
            tokens.remove(agentId)
            attempt(tokenFor(agentId))
        }
    }

    companion object {
        /** Long enough to cover a panel reopened, or a screen rebuilt by a switch to another session. */
        const val LINGER_MS = 30_000L
        private const val TOKEN_MARGIN_MS = 60_000L
        private const val INITIAL_RETRY_MS = 1_000L
        /** The cap of every other reconnect ladder (`WebSocketConnection`, iOS, web). */
        private const val MAX_RETRY_MS = 30_000L
    }
}

/**
 * [this] client with the `Authorization` header set before any of its own
 * interceptors run: the secure route reads it.
 */
private fun OkHttpClient.withBearer(token: String): OkHttpClient = newBuilder().apply {
    interceptors().add(0, Interceptor { chain ->
        chain.proceed(chain.request().newBuilder().header("Authorization", "Bearer $token").build())
    })
}.build()

/** The `exp` claim of a JWT in milliseconds, or null when it has none or cannot be read. */
internal fun jwtExpiryMs(token: String): Long? = try {
    val payload = String(Base64.getUrlDecoder().decode(token.split(".")[1]))
    Json.parseToJsonElement(payload).jsonObject["exp"]?.jsonPrimitive?.longOrNull?.let { it * 1000 }
} catch (_: Exception) {
    null
}
