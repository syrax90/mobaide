package com.mobaide.app.data.network

import com.mobaide.app.BuildConfig
import com.mobaide.app.data.auth.SessionManager
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.auth.UserIdentityStore
import com.mobaide.app.data.repository.VersionGateRepository
import com.mobaide.app.data.securechannel.Purpose
import com.mobaide.app.data.securechannel.SecureConnectionParams
import com.mobaide.app.data.securechannel.SecureDialer
import com.mobaide.app.data.securechannel.SecureChannelBlockedException
import com.mobaide.app.data.securechannel.SecureCloseCodes
import com.mobaide.app.data.securechannel.SecureSocketOpener
import com.mobaide.app.data.securechannel.StrictModeGate
import com.mobaide.app.data.securechannel.isValidAgentId
import com.mobaide.app.data.securechannel.isValidSessionId
import com.mobaide.app.data.securechannel.secureRelayUrl
import java.util.Collections
import java.util.WeakHashMap
import java.util.concurrent.atomic.AtomicReference
import kotlinx.coroutines.CoroutineExceptionHandler
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import okhttp3.HttpUrl
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString

sealed class WsEvent {
    data object Connected : WsEvent()
    data object Disconnected : WsEvent()
    data class Message(val text: String) : WsEvent()
    data class Binary(val bytes: ByteString) : WsEvent()
    data class Error(val throwable: Throwable) : WsEvent()
}

class WebSocketConnection(
    private val client: OkHttpClient,
    private val sessionManager: SessionManager,
    /**
     * Returns the URL to connect to, or `null` when the caller should
     * abandon the connect attempt (e.g. because the user is logged out
     * and no agent URL is stored). **Must not throw** — historically a
     * throw here propagated through the scope's unhandled coroutine
     * exception handler and crashed the app.
     */
    private val urlProvider: () -> String?,
    /**
     * Predicate that gates reconnection attempts. Defaults to the
     * agent-scoped session check (`FullyConnected`) which is correct
     * for per-agent channels, but user-scoped channels (see
     * [WebSocketManager.createUserConnection]) override this to keep
     * reconnecting while the user is merely logged in.
     */
    private val isAuthenticated: () -> Boolean = sessionManager::isLoggedIn,
    /**
     * Invoked exactly once when the server closes the handshake in a way
     * that signals the local credentials are no longer valid:
     *  * code 4001 (authentication failed) or HTTP-upgrade 401 →
     *    [SessionManager.InvalidationReason.TokenRejected];
     *  * code 4010 (admin revoked / user unregistered) →
     *    [SessionManager.InvalidationReason.AccountRemoved].
     *
     * Used by user-scoped channels to invalidate the dashboard JWT — the
     * matching REST interceptor does the same on 401, and the two paths
     * race on cold start, so this callback must route through
     * [SessionManager.invalidateUserSession] which is idempotent and
     * filters the reason to the right login-screen message. Default is
     * a no-op (agent-scoped channels rely on the pre-connect refresh
     * in their URL provider instead).
     */
    private val onAuthFailure: ((SessionManager.InvalidationReason) -> Unit)? = null,
    /**
     * Invoked exactly once when the server closes with code 4002
     * (PROTOCOL_INCOMPATIBLE). The receiver is expected to mark the session
     * as [SessionManager.AuthState.IncompatibleServer] so the UI swaps to
     * the upgrade screen. Reconnection is suppressed permanently for this
     * connection.
     */
    private val onIncompatibleServer: ((reason: String) -> Unit)? = null,
    /**
     * Opens the socket for the URL that [urlProvider] gave. The default opens
     * it as it is. A connection to an agent with a pinned key opens a secure
     * connection here instead, whose listener events have the same meaning.
     */
    private val openSocket: (url: String, listener: WebSocketListener) -> WebSocket =
        { url, listener -> client.newWebSocket(Request.Builder().url(url).build(), listener) },
    /**
     * How long the next attempt must wait before it opens anything, asked
     * before each attempt: an agent in strict mode takes at most one plaintext
     * try in 30 seconds, and an agent that has not answered the approval ticket
     * of this device takes only the connection that brings the ticket.
     */
    private val holdMs: () -> Long = { 0L },
) {
    /**
     * Degrade uncaught coroutine exceptions to [WsEvent.Error] instead of
     * propagating to Android's default handler and terminating the process.
     */
    private val exceptionHandler = CoroutineExceptionHandler { _, t ->
        _events.tryEmit(WsEvent.Error(t))
    }

    private val scope = CoroutineScope(
        SupervisorJob() + Dispatchers.Default + exceptionHandler,
    )
    private val mutex = Mutex()

    /**
     * `@Volatile` because [pause] reads and clears it synchronously on the
     * caller's thread while [doConnect] publishes it from [scope]'s dispatcher.
     * Without it a pause is not even guaranteed to observe the socket it needs
     * to close.
     */
    @Volatile
    private var webSocket: WebSocket? = null
    private var reconnectJob: Job? = null

    /**
     * `@Volatile` for the same reason [generation] is: [pause] and [disconnect]
     * write it synchronously from the caller's thread, while `scheduleReconnect`
     * and `doConnect` read it from [scope]'s dispatcher and from OkHttp's, with
     * no lock in between.
     */
    @Volatile
    private var shouldReconnect = true
    private var backoffMs = INITIAL_BACKOFF_MS

    /**
     * Monotonic id incremented every time [doConnect] (or [forceReconnect])
     * spins up a new OkHttp [WebSocket]. Each listener instance captures the
     * id when it is created and short-circuits its callbacks once the id no
     * longer matches — so a stale `onClosed`/`onFailure` from the previous
     * socket cannot inject a phantom `Disconnected` after we have already
     * built its replacement.
     *
     * `@Volatile` is load-bearing: the increment runs under [mutex] on a
     * coroutine thread, but the reads happen inside OkHttp's
     * [WebSocketListener] callbacks on OkHttp's internal dispatcher,
     * **without** acquiring the mutex. Without `@Volatile` the JMM permits
     * the reader thread to cache the old value indefinitely — which would
     * silently re-introduce the phantom-`Disconnected` race the guard is
     * here to prevent.
     */
    @Volatile
    private var generation: Int = 0

    private val _events = MutableSharedFlow<WsEvent>(replay = 1, extraBufferCapacity = EVENT_BUFFER)
    val events: SharedFlow<WsEvent> = _events.asSharedFlow()

    fun connect() {
        scope.launch {
            mutex.withLock {
                shouldReconnect = true
                doConnect()
            }
        }
    }

    fun send(text: String): Boolean {
        val sent = webSocket?.send(text) ?: false
        if (!sent) {
            _events.tryEmit(WsEvent.Error(IllegalStateException("WebSocket send failed")))
        }
        return sent
    }

    fun sendBinary(bytes: ByteString): Boolean {
        val sent = webSocket?.send(bytes) ?: false
        if (!sent) {
            _events.tryEmit(WsEvent.Error(IllegalStateException("WebSocket send failed")))
        }
        return sent
    }

    fun disconnect() {
        shouldReconnect = false
        reconnectJob?.cancel()
        reconnectJob = null
        webSocket?.close(1000, "Client disconnect")
        webSocket = null
        scope.cancel()
    }

    /**
     * Close the socket but keep the connection usable, so [connect] can re-arm
     * it later.
     *
     * [disconnect] ends [scope], and every [connect] body runs inside
     * `scope.launch` — so after a disconnect a reconnect is a silent no-op.
     * That is right for teardown and useless for a client that stops streaming
     * on purpose and means to come back.
     *
     * Bumps [generation] for the same reason [forceReconnect] does: OkHttp
     * delivers the old listener's `onClosed` asynchronously, and without the
     * bump it would arrive after a resume as a phantom [WsEvent.Disconnected].
     */
    fun pause() {
        // The caller pauses and resumes from one thread and two `scope.launch`
        // bodies on [Dispatchers.Default] have no ordering guarantee between
        // them. A resume's `connect()` overtaking this body would leave
        // `shouldReconnect = false` — wedged until the screen is popped.
        shouldReconnect = false
        generation++
        reconnectJob?.cancel()
        reconnectJob = null
        try {
            webSocket?.close(1000, "Client pause")
        } catch (_: Throwable) {
            // Already CLOSED — either way it is gone.
        }
        webSocket = null
    }

    /**
     * Tear the live socket down and rebuild immediately with the backoff
     * reset to [INITIAL_BACKOFF_MS]. The lifecycle layer calls this on
     * screen-on so the user does not sit through a 30 s Doze-accumulated
     * backoff before the next reconnect attempt fires.
     *
     * Bumps [generation] so the previous listener's `onClosed`/`onFailure`
     * (which OkHttp delivers asynchronously after `webSocket.close`) cannot
     * push a phantom `Disconnected` after the new socket is already up.
     *
     * Respects `shouldReconnect = false` — set by [disconnect] and by the
     * auth-failure / protocol-incompatible paths — so a force-reconnect
     * never hammers a session the server has permanently rejected.
     */
    fun forceReconnect() {
        if (!shouldReconnect || !isAuthenticated()) return
        scope.launch {
            mutex.withLock {
                generation++
                reconnectJob?.cancel()
                reconnectJob = null
                backoffMs = INITIAL_BACKOFF_MS
                try {
                    webSocket?.close(1000, "Force reconnect")
                } catch (_: Throwable) {
                    // OkHttp throws on a socket already in CLOSED state;
                    // either way it's gone — proceed with the rebuild.
                }
                webSocket = null
                if (shouldReconnect && isAuthenticated()) doConnect()
            }
        }
    }

    private fun doConnect() {
        val hold = try {
            holdMs()
        } catch (t: Throwable) {
            0L
        }
        if (hold > 0) {
            scheduleHeldAttempt(hold)
            return
        }

        // Catch URL provider throws so they don't escape the coroutine scope.
        val url = try {
            urlProvider()
        } catch (t: Throwable) {
            _events.tryEmit(WsEvent.Error(t))
            return
        } ?: run {
            // No URL (logged out / no agent URL / session dead) — emit
            // Disconnected and stop; a fresh login produces a new connection.
            _events.tryEmit(WsEvent.Disconnected)
            return
        }

        // Re-checked after the URL resolves, because resolving it can block on a
        // token refresh. [pause] is synchronous and is the one `generation++`
        // that does not hold [mutex], so an attempt parked here would otherwise
        // wake, capture the *new* generation, and build a socket that passes its
        // own staleness guard — live and streaming while the caller believes the
        // session is suspended, then orphaned when the next resume overwrites
        // [webSocket].
        if (!shouldReconnect) return

        val myGeneration = generation
        val opened = openSocket(url, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                if (myGeneration != generation) return
                backoffMs = INITIAL_BACKOFF_MS
                _events.tryEmit(WsEvent.Connected)
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                if (myGeneration != generation) return
                _events.tryEmit(WsEvent.Message(text))
            }

            override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
                if (myGeneration != generation) return
                _events.tryEmit(WsEvent.Binary(bytes))
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(code, reason)
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                if (myGeneration != generation) return
                _events.tryEmit(WsEvent.Disconnected)
                if (code == AUTH_FAILED_CLOSE_CODE) {
                    handleAuthFailure(SessionManager.InvalidationReason.TokenRejected)
                    return
                }
                if (code == ADMIN_REVOKED_CLOSE_CODE) {
                    handleAuthFailure(SessionManager.InvalidationReason.AccountRemoved)
                    return
                }
                if (code == PROTOCOL_INCOMPATIBLE_CLOSE_CODE) {
                    handleProtocolIncompatible(reason.ifBlank { "Server protocol incompatible" })
                    return
                }
                scheduleReconnect()
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                if (myGeneration != generation) return
                _events.tryEmit(WsEvent.Error(t))
                _events.tryEmit(WsEvent.Disconnected)
                // okhttp surfaces a rejected WebSocket upgrade with the
                // original HTTP status in `response.code`; 401 here means
                // the server refused the handshake for the same reason a
                // 4001 `onClosed` would — treat them identically.
                if (response?.code == 401) {
                    handleAuthFailure(SessionManager.InvalidationReason.TokenRejected)
                    return
                }
                scheduleReconnect()
            }
        })

        // Publish first, then re-read. OkHttp starts the socket inside
        // `newWebSocket`, so a [pause] landing across that call bumps
        // [generation] and nulls [webSocket] *before* this assignment — leaving
        // a live socket whose listener is deaf on its stale generation and which
        // nothing would ever close, streaming a full ring replay onto a
        // connection the caller believes is suspended. Assigning before the
        // recheck also covers the mirror case, a pause arriving just after it:
        // the field then holds this socket for that pause to close.
        webSocket = opened
        if (!shouldReconnect || myGeneration != generation) {
            webSocket = null
            try {
                opened.close(1000, "Client pause")
            } catch (_: Throwable) {
                // Already CLOSED — either way it is gone.
            }
        }
    }

    private fun scheduleReconnect() {
        // Skip retry if the caller disconnected or the session is no longer valid.
        if (!shouldReconnect || !isAuthenticated()) return
        reconnectJob?.cancel()
        reconnectJob = scope.launch {
            delay(backoffMs)
            backoffMs = (backoffMs * 2).coerceAtMost(MAX_BACKOFF_MS)
            mutex.withLock {
                if (shouldReconnect && isAuthenticated()) doConnect()
            }
        }
    }

    /**
     * The attempt asks again after [holdMs]. A hold opened nothing, so it is
     * no failure: the backoff stays as it is. The attempt that the hold
     * replaced came after the backoff already.
     */
    private fun scheduleHeldAttempt(holdMs: Long) {
        if (!shouldReconnect || !isAuthenticated()) return
        reconnectJob?.cancel()
        reconnectJob = scope.launch {
            delay(holdMs)
            mutex.withLock {
                if (shouldReconnect && isAuthenticated()) doConnect()
            }
        }
    }

    /**
     * Stop reconnecting and notify the caller that the server rejected
     * our credentials. Safe to call multiple times — the `onAuthFailure`
     * callback routes through [SessionManager.invalidateUserSession]
     * which is itself idempotent.
     *
     * The [reason] flows through to the login-screen snackbar so the user
     * can tell "session expired" (TokenRejected) from "account removed"
     * (AccountRemoved).
     */
    private fun handleAuthFailure(reason: SessionManager.InvalidationReason) {
        shouldReconnect = false
        reconnectJob?.cancel()
        reconnectJob = null
        onAuthFailure?.invoke(reason)
    }

    private fun handleProtocolIncompatible(reason: String) {
        shouldReconnect = false
        reconnectJob?.cancel()
        reconnectJob = null
        onIncompatibleServer?.invoke(reason)
    }

    companion object {
        private const val INITIAL_BACKOFF_MS = 1000L
        private const val MAX_BACKOFF_MS = 30_000L

        /**
         * Events held for a collector that is behind. `tryEmit` drops what does
         * not fit, and a lost `session_io` frame corrupts the terminal until the
         * next reconnect. So this covers the longest burst the relay can send at
         * once: its queue of 5,000 frames for one client.
         */
        private const val EVENT_BUFFER = 8_192

        /**
         * Close code emitted by the server when the token is missing,
         * malformed, or rejected. 4001 is in the application-private
         * range 4000–4999 per RFC 6455 §7.4.2.
         */
        private const val AUTH_FAILED_CLOSE_CODE = 4001

        /**
         * Close code emitted by the server when the client's
         * ``protocol_version`` is outside the server's supported range.
         */
        private const val PROTOCOL_INCOMPATIBLE_CLOSE_CODE = 4002

        /**
         * Close code emitted by the server when the user's credentials
         * are no longer valid for a user-scoped operation — either the
         * admin destructively unregistered the user/agent, the user
         * filed a self-delete via Settings and the server is
         * tearing the live session down before committing the schedule,
         * or the deletion-sweeper finalised a 14-day-expired schedule.
         * Distinct from [AUTH_FAILED_CLOSE_CODE] so the login-screen
         * snackbar can say "your account was removed" instead of the
         * generic "session expired" — and so reconnection is permanently
         * suppressed (signed re-issue cannot recover a deleted account).
         */
        private const val ADMIN_REVOKED_CLOSE_CODE = 4010
    }
}

/**
 * Watches one plaintext connection to [agentId] for strict mode: `4026` is a
 * refusal (never an auth failure), and the first message means the agent
 * serves plaintext. Every callback goes on to [inner] unchanged.
 */
private class StrictModeWatch(
    private val agentId: String,
    private val gate: StrictModeGate,
    private val inner: WebSocketListener,
) : WebSocketListener() {
    @Volatile
    private var served = false

    override fun onOpen(webSocket: WebSocket, response: Response) = inner.onOpen(webSocket, response)

    override fun onMessage(webSocket: WebSocket, text: String) {
        markServed()
        inner.onMessage(webSocket, text)
    }

    override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
        markServed()
        inner.onMessage(webSocket, bytes)
    }

    override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
        if (code == SecureCloseCodes.REQUIRED) gate.secureChannelRequired(agentId)
        inner.onClosing(webSocket, code, reason)
    }

    override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
        if (code == SecureCloseCodes.REQUIRED) gate.secureChannelRequired(agentId)
        inner.onClosed(webSocket, code, reason)
    }

    override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) =
        inner.onFailure(webSocket, t, response)

    private fun markServed() {
        if (served) return
        served = true
        gate.plaintextServed(agentId)
    }
}

class WebSocketManager(
    private val client: OkHttpClient,
    private val tokenStore: TokenStore,
    private val sessionManager: SessionManager,
    private val userIdentityStore: UserIdentityStore,
    /**
     * Client for user-scoped channels — see [createUserConnection]. Never
     * [client]: its agent-scoped interceptor answers every request made
     * before an agent is connected with a synthetic 401, which the socket
     * would read as a rejected token and sign the user out.
     */
    private val userClient: OkHttpClient,
    /**
     * Base for user-scoped channels when [TokenStore] holds no relay URL
     * yet — see [resolveUserEventsUrl].
     */
    private val centralServerUrl: String = BuildConfig.CENTRAL_SERVER_URL,
    /**
     * Decides between the secure channel and the plaintext route for each
     * agent connection. Null only where no agent has a pinned key (tests of
     * the plaintext routes): production always passes both.
     */
    private val secureDialer: SecureDialer? = null,
    private val secureSockets: SecureSocketOpener? = null,
    /** Hears the strict mode refusals of the plaintext routes and paces their retries. */
    private val strictModeGate: StrictModeGate? = null,
) {
    // Weak: a connection that its owner dropped needs no reconnect.
    private val agentConnections: MutableSet<WebSocketConnection> =
        Collections.synchronizedSet(Collections.newSetFromMap(WeakHashMap()))

    // The same for the channels to other agents, each with its agent.
    private val otherAgentConnections: MutableMap<WebSocketConnection, String> =
        Collections.synchronizedMap(WeakHashMap())

    /**
     * Opens every live agent connection again. Call it when the answer to
     * "secure or plaintext" changed for an agent: after a new pin, each
     * connection must leave the plaintext route at once.
     */
    fun reconnectAgentConnections() {
        val connections = synchronized(agentConnections) { agentConnections.toList() }
        connections.forEach { it.forceReconnect() }
    }

    /** [reconnectAgentConnections] for the channels to other agents: those of [agentId], or all for null. */
    fun reconnectOtherAgentConnections(agentId: String?) {
        val connections = synchronized(otherAgentConnections) {
            otherAgentConnections.filterValues { agentId == null || it == agentId }.keys.toList()
        }
        connections.forEach { it.forceReconnect() }
    }

    /**
     * Build a [WebSocketConnection] whose URL provider pulls the latest
     * credentials from [TokenStore] every reconnect, so a token rotated
     * by [SessionManager] is picked up on the next handshake without
     * rebuilding the connection object.
     *
     * The [path] is rewritten to use the central server's relay WebSocket
     * endpoints with the paired agent's ID.
     */
    fun createConnection(path: String): WebSocketConnection {
        // The path is read one time, into values. No later step parses a URL
        // to find the agent, the purpose or the session.
        val route = AgentSocketRoute.of(path)
        // The provider and the opener of one attempt run one after the other
        // under the connection's mutex, so this slot holds the secure values
        // of the URL that the provider returned last.
        val secureAttempt = AtomicReference<SecureConnectionParams?>(null)
        // The agent of the plaintext URL that the provider returned last.
        val plaintextAgent = AtomicReference<String?>(null)
        // Use an anonymous function instead of a lambda so early `return null`
        // exits only the URL provider (not the enclosing function).
        val provider: () -> String? = fun(): String? {
            secureAttempt.set(null)
            plaintextAgent.set(null)
            if (!sessionManager.isLoggedIn()) return null

            if (tokenStore.isAccessTokenExpiringSoon()) {
                when (runBlocking { sessionManager.refresh() }) {
                    SessionManager.RefreshResult.Terminal -> return null
                    else -> Unit
                }
            }

            val token = tokenStore.getAccessToken() ?: return null

            val serverUrl = tokenStore.getRelayServerUrl() ?: return null
            val agentId = tokenStore.getAgentId()?.takeIf(::isValidAgentId) ?: return null
            return agentSocketUrl(route, serverUrl, agentId, token, secureAttempt, plaintextAgent)
        }

        return WebSocketConnection(
            client = client,
            sessionManager = sessionManager,
            urlProvider = provider,
            openSocket = agentSocketOpener(secureAttempt, plaintextAgent),
            holdMs = agentSocketHold { tokenStore.getAgentId() },
        ).also(agentConnections::add)
    }

    /**
     * The `ws/events` channel of [agentId], an agent other than the connected
     * one, for the sessions panel. It takes the same route as
     * [createConnection] would for that agent (the same secure channel
     * decision), with that agent's own token from [token].
     *
     * It never touches the signed-in session: a rejected token (401, 4001,
     * 4010) only reaches [onStopped] with `rejected = true`, and an attempt
     * that opens nothing (no token, a blocked secure channel) reaches it with
     * false. Either way the connection stops for good and its owner opens a
     * new one. A 4002 stops it with no upgrade screen: that agent is not the
     * one the app is connected to.
     */
    fun createOtherAgentEventsConnection(
        agentId: String,
        token: () -> String?,
        onStopped: (rejected: Boolean) -> Unit,
    ): WebSocketConnection {
        val route = AgentSocketRoute.of("ws/events")
        val secureAttempt = AtomicReference<SecureConnectionParams?>(null)
        val plaintextAgent = AtomicReference<String?>(null)
        val provider: () -> String? = {
            secureAttempt.set(null)
            plaintextAgent.set(null)
            val serverUrl = tokenStore.getRelayServerUrl()
            val accessToken = if (sessionManager.isLoggedIn() && isValidAgentId(agentId)) token() else null
            val url = if (serverUrl != null && accessToken != null) {
                agentSocketUrl(route, serverUrl, agentId, accessToken, secureAttempt, plaintextAgent)
            } else {
                null
            }
            if (url == null) onStopped(false)
            url
        }
        return WebSocketConnection(
            client = client,
            sessionManager = sessionManager,
            urlProvider = provider,
            onAuthFailure = { onStopped(true) },
            openSocket = agentSocketOpener(secureAttempt, plaintextAgent),
            holdMs = agentSocketHold { agentId },
        ).also { otherAgentConnections[it] = agentId }
    }

    /**
     * The URL of one attempt to open [route] on [agentId]. The secure route is
     * the answer when this account has a pinned key for the agent (its values
     * go to [secureAttempt]); the plaintext route only when no account on this
     * device has one. Every other state opens nothing (null).
     */
    private fun agentSocketUrl(
        route: AgentSocketRoute,
        serverUrl: String,
        agentId: String,
        token: String,
        secureAttempt: AtomicReference<SecureConnectionParams?>,
        plaintextAgent: AtomicReference<String?>,
    ): String? {
        // A session ID that could change the shape of the route opens nothing.
        if (route is AgentSocketRoute.Session && !isValidSessionId(route.sessionId)) return null

        if (secureDialer != null && secureSockets != null) {
            // A route that this class does not know never opens.
            val purpose = route.purpose ?: return null
            val sessionId = (route as? AgentSocketRoute.Session)?.sessionId.orEmpty()
            val secure = try {
                secureDialer.paramsFor(agentId, purpose, sessionId)
            } catch (e: SecureChannelBlockedException) {
                return null
            }
            if (secure != null) {
                secureAttempt.set(secure)
                return secureRelayUrl(serverUrl, agentId, purpose, token, sessionId)
            }
        }

        val wsScheme = if (serverUrl.startsWith("https")) "wss" else "ws"
        val host = serverUrl.removePrefix("https://").removePrefix("http://")
        val url = "$wsScheme://$host/${route.plaintextRelayPath(agentId)}"

        val separator = if (url.contains("?")) "&" else "?"
        plaintextAgent.set(agentId)
        return "$url${separator}token=$token"
    }

    /**
     * Opens the socket of an attempt: a secure connection when [agentSocketUrl]
     * chose one, else a plaintext one that [StrictModeWatch] watches.
     */
    private fun agentSocketOpener(
        secureAttempt: AtomicReference<SecureConnectionParams?>,
        plaintextAgent: AtomicReference<String?>,
    ): (String, WebSocketListener) -> WebSocket = { url, listener ->
        val request = Request.Builder().url(url).build()
        val secure = secureAttempt.getAndSet(null)
        val plaintextAgentId = plaintextAgent.getAndSet(null)
        when {
            secure != null && secureSockets != null -> secureSockets.open(client, request, secure, listener)
            plaintextAgentId != null && strictModeGate != null ->
                client.newWebSocket(request, StrictModeWatch(plaintextAgentId, strictModeGate, listener))
            else -> client.newWebSocket(request, listener)
        }
    }

    /** The `holdMs` of one connection to the agent that [agentId] names at each attempt. */
    private fun agentSocketHold(agentId: () -> String?): () -> Long {
        // The waits of the current ticket hold so far. Read and written only
        // in holdMs, which runs under the connection's mutex.
        var ticketHolds = 0
        return {
            agentId()?.takeIf(::isValidAgentId)?.let { id ->
                // Pairing order: the requests connection brings the approval
                // ticket first, and no other connection opens before its result.
                if (secureDialer?.holdsApprovalTicket(id) == true) {
                    // The end of the ticket reconnects at once, so a long hold can ask less often.
                    (TICKET_HOLD_MS shl ticketHolds.coerceAtMost(5)).coerceAtMost(TICKET_HOLD_MAX_MS)
                        .also { ticketHolds++ }
                } else {
                    ticketHolds = 0
                    strictModeGate?.claimPlaintextTry(id)
                }
            } ?: 0L
        }
    }

    /**
     * An agent WebSocket path as values. [purpose] is the secure connection
     * that replaces it, or null for a path that this class does not know.
     *
     * | Agent Path               | Relay Path                                     |
     * |--------------------------|------------------------------------------------|
     * | `ws/session/{sid}`       | `relay/ws/session/{agentId}/{sid}`             |
     * | `ws/events`              | `relay/ws/events/{agentId}`                    |
     * | `ws/sessions`            | `relay/ws/sessions/{agentId}`                  |
     * | `ws/autoscan`            | `relay/ws/autoscan/{agentId}`                  |
     */
    private sealed interface AgentSocketRoute {
        val purpose: Purpose?

        fun plaintextRelayPath(agentId: String): String

        class Session(val sessionId: String) : AgentSocketRoute {
            override val purpose = Purpose.SESSION_IO

            // The session ID is one path segment, whatever characters it holds.
            override fun plaintextRelayPath(agentId: String): String {
                val segment = HttpUrl.Builder().scheme("http").host("relay").addPathSegment(sessionId)
                    .build().encodedPathSegments.last()
                return "relay/ws/session/$agentId/$segment"
            }
        }

        class Stream(private val name: String, override val purpose: Purpose) : AgentSocketRoute {
            override fun plaintextRelayPath(agentId: String) = "relay/ws/$name/$agentId"
        }

        class Other(private val path: String) : AgentSocketRoute {
            override val purpose: Purpose? = null

            override fun plaintextRelayPath(agentId: String) = "relay/$path/$agentId"
        }

        companion object {
            fun of(path: String): AgentSocketRoute = when {
                path.startsWith("ws/session/") -> Session(path.removePrefix("ws/session/"))
                path == "ws/events" -> Stream("events", Purpose.EVENTS)
                path == "ws/sessions" -> Stream("sessions", Purpose.SESSIONS_LIST)
                path == "ws/autoscan" -> Stream("autoscan", Purpose.AUTOSCAN)
                else -> Other(path)
            }
        }
    }

    /**
     * Resolve the URL of a user-scoped channel such as `ws/user-events`, or
     * `null` when nobody is signed in.
     *
     * The base is the stored relay URL, otherwise [centralServerUrl]: an
     * account that never connected an agent, or disconnected one, has no relay
     * URL yet still needs this socket for the `agent.status_changed` push.
     */
    internal fun resolveUserEventsUrl(path: String): String? {
        if (!userIdentityStore.isUserLoggedIn()) return null
        val token = userIdentityStore.getUserAccessToken() ?: return null

        val baseUrl = tokenStore.getRelayServerUrl() ?: centralServerUrl

        val wsScheme = if (baseUrl.startsWith("https")) "wss" else "ws"
        val host = baseUrl.removePrefix("https://").removePrefix("http://").trimEnd('/')
        val url = "$wsScheme://$host/$path"

        val separator = if (url.contains("?")) "&" else "?"
        return "$url${separator}token=$token"
    }

    /**
     * Build a WebSocket connection authenticated with the **user** JWT
     * (central-server dashboard token), not the agent-scoped mobile
     * token. Used for user-wide channels that span all of a user's
     * agents — e.g. presence events on `ws/user-events`. The URL comes
     * from [resolveUserEventsUrl] on every (re)connect, and the upgrade
     * goes through [userClient] so no agent-scoped interceptor can reject
     * it locally while the account has no connected agent.
     */
    fun createUserConnection(path: String): WebSocketConnection {
        return WebSocketConnection(
            client = userClient,
            sessionManager = sessionManager,
            urlProvider = { resolveUserEventsUrl(path) },
            isAuthenticated = { userIdentityStore.isUserLoggedIn() },
            // 4001/401 (TokenRejected) or 4010 (AccountRemoved) on the
            // user-scoped channel both mean the locally-stored credentials
            // can no longer authenticate. Forward the [reason] so the
            // login screen can render the right message; SessionManager
            // is idempotent and dedupes the race with the REST 401 handler.
            onAuthFailure = { reason ->
                sessionManager.invalidateUserSession(reason)
            },
            onIncompatibleServer = { reason ->
                sessionManager.markIncompatibleServer(
                    SessionManager.AuthState.IncompatibleServer(
                        reason = reason,
                        minClientVersion = 0,
                        playStoreUrl = VersionGateRepository.PLAY_DEEP_LINK_PRIMARY,
                        playStoreFallbackUrl = VersionGateRepository.PLAY_DEEP_LINK_FALLBACK,
                    )
                )
            },
        )
    }

    private companion object {
        /**
         * A connection that waits for the answer to an approval ticket asks
         * again after this time first; each next wait doubles, up to
         * [TICKET_HOLD_MAX_MS].
         */
        const val TICKET_HOLD_MS = 1_000L
        const val TICKET_HOLD_MAX_MS = 30_000L
    }
}
