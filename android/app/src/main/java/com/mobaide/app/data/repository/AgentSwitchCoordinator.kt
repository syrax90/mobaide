package com.mobaide.app.data.repository

import com.mobaide.app.BuildConfig
import com.mobaide.app.data.auth.ConnectionStore
import com.mobaide.app.data.auth.DeviceIdentityStore
import com.mobaide.app.data.auth.SessionManager
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.events.AgentEventBus
import com.mobaide.app.data.network.dto.AgentSummaryResponse
import com.mobaide.app.data.securechannel.isValidAgentId
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.receiveAsFlow
import kotlinx.coroutines.launch
import javax.inject.Inject
import javax.inject.Singleton

/** The user signed out while the agent tokens were being minted. */
class SignedOutException : IllegalStateException("Signed out while connecting")

/** The screen a successful switch opens. */
enum class SwitchDestination {
    Sessions,

    /** The agent's own settings, from the agent list's Settings action. */
    AgentSettings,
}

/**
 * Connects the app to a different agent. One install talks to one agent at
 * a time, so a switch tears the current connection down before the new
 * credentials are minted; the auth state cycles FullyConnected → UserOnly →
 * FullyConnected and `AppNavigation` resets the back stack on the way.
 *
 * Runs on its own app-scoped [scope], never a ViewModel's: that stack reset
 * destroys the screen that asked for the switch, and cancelling the job
 * mid-way would leave the user signed in with no agent at all.
 */
@Singleton
class AgentSwitchCoordinator @Inject constructor(
    private val agentRepository: AgentRepository,
    private val connectionStore: ConnectionStore,
    private val tokenStore: TokenStore,
    private val sessionManager: SessionManager,
    private val agentEventBus: AgentEventBus,
    private val deviceIdentityStore: DeviceIdentityStore,
) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)

    private val _switchingAgentId = MutableStateFlow<String?>(null)

    /** The agent a switch is in flight for, or null when idle. */
    val switchingAgentId: StateFlow<String?> = _switchingAgentId.asStateFlow()

    private val _pendingDestination = MutableStateFlow<SwitchDestination?>(null)

    /** Set after a [switchAndOpen] succeeded, until `AppNavigation` consumes
     *  it by opening that screen of the new agent. */
    val pendingDestination: StateFlow<SwitchDestination?> = _pendingDestination.asStateFlow()

    private val _pendingSessionId = MutableStateFlow<String?>(null)

    /** The session a tapped alert opens on top of the new agent's sessions
     *  list; set and cleared together with [pendingDestination]. */
    val pendingSessionId: StateFlow<String?> = _pendingSessionId.asStateFlow()

    private val _errors = Channel<String>(Channel.BUFFERED)

    /** Failures of [switchAndOpen], surfaced by the agent list the
     *  user lands on (the switch disconnects before it can fail). */
    val errors: Flow<String> = _errors.receiveAsFlow()

    fun consumePendingDestination() {
        _pendingDestination.value = null
        _pendingSessionId.value = null
    }

    /**
     * Switches to [agent] and, on success, asks `AppNavigation` to open
     * [destination] for it, and then [sessionId] when given (a tapped alert
     * of that agent). No-op while another switch is in flight.
     */
    fun switchAndOpen(
        agent: AgentSummaryResponse,
        destination: SwitchDestination = SwitchDestination.Sessions,
        sessionId: String? = null,
    ) {
        if (_switchingAgentId.value != null) return
        scope.launch {
            try {
                _pendingSessionId.value = sessionId
                _pendingDestination.value = destination
                switchTo(agent)
            } catch (e: SignedOutException) {
                // The user is on the login screen; a message buffered for the
                // next sign-in would read as an error on a session that had none.
                consumePendingDestination()
            } catch (e: Exception) {
                consumePendingDestination()
                // Same rule when the mint itself failed because the central
                // session expired (401 → forced sign-out): no message for the
                // next sign-in to find.
                if (sessionManager.isUserAuthenticated()) {
                    _errors.trySend(e.message ?: "Failed to connect to ${agent.name}")
                }
            }
        }
    }

    /**
     * The connect sequence itself. Throws on failure; the caller owns any
     * navigation and error surface. Not reentrant: a second call while one is
     * running throws rather than racing the credential rewrite.
     */
    suspend fun switchTo(agent: AgentSummaryResponse) {
        if (!isValidAgentId(agent.agent_id)) throw IllegalArgumentException("This computer has an ID that is not valid.")
        check(_switchingAgentId.compareAndSet(null, agent.agent_id)) { "Already connecting to an agent" }
        try {
            if (sessionManager.isLoggedIn()) {
                agentEventBus.stop()
                sessionManager.agentDisconnect()
            }

            val deviceId = deviceIdentityStore.getOrCreateDeviceId()
            val deviceName = deviceIdentityStore.getDeviceName()
            val tokens = agentRepository.getMobileTokensForAgent(
                agent.agent_id,
                mobileDeviceId = deviceId,
                mobileDeviceName = deviceName,
            )

            // This scope outlives a sign-out. A logout (manual, or a forced 401)
            // that landed while the mint was in flight must win: persisting the
            // relay credentials now would resurrect FullyConnected with no user.
            val connected = sessionManager.tryMarkAgentConnected {
                tokenStore.saveRelayCredentials(
                    serverUrl = BuildConfig.CENTRAL_SERVER_URL,
                    agentId = agent.agent_id,
                    pairingId = agent.agent_id,
                    deviceId = deviceId,
                    accessToken = tokens.access_token,
                    refreshToken = tokens.refresh_token,
                )
            }
            if (!connected) throw SignedOutException()

            val existingProfile = connectionStore.listProfiles()
                .find { it.agentId == agent.agent_id }
            if (existingProfile != null) {
                connectionStore.saveProfile(
                    existingProfile.copy(
                        accessToken = tokens.access_token,
                        refreshToken = tokens.refresh_token,
                    ),
                )
                connectionStore.setActiveProfileId(existingProfile.id)
            } else {
                connectionStore.captureActiveProfile(
                    tokenStore,
                    label = "Agent: ${agent.name}",
                )
            }

            agentEventBus.start()
        } finally {
            _switchingAgentId.value = null
        }
    }
}
