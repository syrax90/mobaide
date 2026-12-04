package com.mobaide.app.data.chat

import com.mobaide.app.data.auth.SessionManager
import com.mobaide.app.data.network.WebSocketConnection
import com.mobaide.app.data.network.WsEvent
import com.mobaide.app.data.repository.SessionRepository
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.filter
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.mapNotNull
import kotlinx.coroutines.flow.merge
import kotlinx.coroutines.flow.receiveAsFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull
import javax.inject.Inject
import javax.inject.Singleton

/**
 * Waits for the result of a fork whose chat screen closed before it came.
 *
 * The screen hands its session socket over instead of closing it: the agent
 * sends a command result to every client of the session, so it still arrives
 * here. Sign-out or a switch to another agent ends the wait at once: the fork
 * belongs to the agent the user left.
 */
@Singleton
class ChatForkWatcher internal constructor(
    private val sessionRepository: SessionRepository,
    private val sessionManager: SessionManager,
    private val scope: CoroutineScope,
    private val timeoutMs: Long,
) {
    @Inject
    constructor(sessionRepository: SessionRepository, sessionManager: SessionManager) : this(
        sessionRepository,
        sessionManager,
        CoroutineScope(SupervisorJob() + Dispatchers.Default),
        RESULT_TIMEOUT_MS,
    )

    private val _notices = Channel<String>(Channel.BUFFERED)

    /** One-shot messages for whichever screen is on. */
    val notices: Flow<String> = _notices.receiveAsFlow()

    /** Owns [connection] from now on: closes it once the result of [commandId] came, or after the timeout. */
    fun adopt(connection: WebSocketConnection, commandId: String) {
        // Undispatched: frames the socket gets during the hand-over must not be missed.
        scope.launch(start = CoroutineStart.UNDISPATCHED) {
            try {
                val result = withTimeoutOrNull(timeoutMs) {
                    merge(
                        connection.events.mapNotNull { event ->
                            val frame = (event as? WsEvent.Binary)?.let { ChatProtocol.decode(it.bytes) }
                            (frame as? ChatFrame.Result)?.takeIf { it.id == commandId }
                        },
                        sessionManager.authState
                            .filter { it != SessionManager.AuthState.FullyConnected }
                            .map { null },
                    ).first()
                }
                result?.let(::onResult)
            } finally {
                connection.disconnect()
            }
        }
    }

    private fun onResult(result: ChatFrame.Result) {
        if (!result.ok) {
            _notices.trySend(result.error ?: FORK_FAILED)
            return
        }
        // Seeded so the Sessions list shows the fork at once.
        ChatProtocol.forkResult(result.data)?.session?.let(sessionRepository::noteCreatedSession)
        _notices.trySend(FORKED)
    }

    companion object {
        const val FORKED = "Forked the chat. Open it from Sessions."
        const val FORK_FAILED = "Could not fork the chat"

        /** Longer than the agent's 20 s fork budget, after which it sends an error. */
        private const val RESULT_TIMEOUT_MS = 60_000L
    }
}
