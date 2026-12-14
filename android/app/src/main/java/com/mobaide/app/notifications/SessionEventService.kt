package com.mobaide.app.notifications

import android.app.Notification
import android.app.Service
import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.IBinder
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.ProcessLifecycleOwner
import com.mobaide.app.R
import com.mobaide.app.data.auth.SessionManager
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.events.AgentEvent
import com.mobaide.app.data.events.AgentEventBus
import com.mobaide.app.data.events.AttentionUserEvent
import com.mobaide.app.data.events.UserEventBus
import com.mobaide.app.data.network.dto.SessionResponse
import com.mobaide.app.data.repository.AgentRepository
import dagger.hilt.android.AndroidEntryPoint
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.launch
import javax.inject.Inject

/**
 * Foreground service that keeps the process and event sockets alive while the
 * app is backgrounded, and turns attention events into notifications.
 *
 * One source per computer, so nothing alerts twice: the connected computer
 * from [AgentEventBus] (full row, Allow/Deny), every other one from
 * [UserEventBus.attentionEvents]. Each source also removes its computer's
 * alerts once their attention clears. Sign-out removes the alerts in
 * [UserEventBus]; an agent switch keeps them.
 *
 * FGS type is `specialUse` (declared in the manifest): a persistent
 * self-hosted notification socket has no standard category, and `dataSync`'s
 * 6-hour Android-15 cap would silently sever delivery. Documented limitation:
 * a swipe-killed or deep-Doze app may still miss events (FCM is deferred).
 */
@AndroidEntryPoint
class SessionEventService : Service() {
    @Inject lateinit var agentEventBus: AgentEventBus
    @Inject lateinit var userEventBus: UserEventBus
    @Inject lateinit var sessionManager: SessionManager
    @Inject lateinit var tokenStore: TokenStore
    @Inject lateinit var agentRepository: AgentRepository
    @Inject lateinit var notifier: AttentionNotifier
    @Inject lateinit var foregroundSessionTracker: ForegroundSessionTracker

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val recentAttentions = RecentAttentions()
    /** The connected computer's last full session list; read and written by its one collector. */
    private var lastListed: Pair<String?, Set<String>>? = null
    private var started = false

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (!started) {
            started = true
            startForeground(NOTIFICATION_ID, buildPersistentNotification())
            observeAttention()
            observeAuth()
        }
        // NOT sticky: a system-killed process is the documented "may miss
        // events" case; re-starting a FGS from the background would also risk a
        // ForegroundServiceStartNotAllowedException on Android 12+. The service
        // is re-started from the foreground (MainActivity) on next launch.
        return START_NOT_STICKY
    }

    private fun observeAttention() {
        // One collector for the connected computer's socket keeps its events in
        // order: a clear must not land after the next alert of its session.
        scope.launch {
            agentEventBus.events.collect { event ->
                when (event) {
                    is AgentEvent.SessionAttention -> notifyConnected(event.session)
                    // Attention cleared (the user responded, possibly from
                    // another device): the alert must not linger.
                    is AgentEvent.SessionUpdated ->
                        if (event.session.attention == null) dismissConnected(tokenStore.getAgentId(), event.session.session_id)
                    is AgentEvent.SessionsChanged -> dismissRemovedSessions(event.sessions)
                    else -> Unit
                }
            }
        }
        // The visible session is always the connected computer's, so another
        // computer's alert is never suppressed as "already on screen". The
        // connected computer's clears are skipped too: its own socket clears
        // them, and a late one from this socket could remove its next alert.
        scope.launch {
            userEventBus.attentionEvents.collect { event ->
                if (!sessionManager.isUserAuthenticated()) return@collect
                val otherComputer = isOtherComputer(
                    authState = sessionManager.authState.value,
                    connectedAgentId = tokenStore.getAgentId(),
                    eventAgentId = event.agentId,
                )
                if (!otherComputer) return@collect
                when (event) {
                    is AttentionUserEvent.Raised -> {
                        val attention = event.event
                        val key = RecentAttentions.Key(
                            attention.agent_id, attention.session_id, attention.reason, attention.request_id,
                        )
                        if (recentAttentions.firstSighting(key)) notifier.notifyOtherComputer(attention)
                    }
                    is AttentionUserEvent.Cleared -> {
                        recentAttentions.forget(event.agentId, event.sessionId)
                        notifier.cancel(event.agentId, event.sessionId)
                    }
                }
            }
        }
    }

    private fun notifyConnected(session: SessionResponse) {
        // An event still buffered at sign-out must not post after the
        // sign-out removed the account's alerts.
        if (!sessionManager.isUserAuthenticated()) return
        val notify = shouldNotify(
            appForeground = isAppForeground(),
            visibleSessionId = foregroundSessionTracker.visibleSessionId.value,
            eventSessionId = session.session_id,
        )
        val key = RecentAttentions.Key(
            agentId = tokenStore.getAgentId(),
            sessionId = session.session_id,
            reason = session.attention,
            requestId = session.attention_request?.id,
        )
        if (notify && recentAttentions.firstSighting(key)) notifier.notify(session)
    }

    private fun dismissConnected(agentId: String?, sessionId: String) {
        recentAttentions.forget(agentId, sessionId)
        notifier.cancel(agentId, sessionId)
    }

    /**
     * A removed session sends no `session.updated`; the next full list just
     * leaves it out. Compared only with the last list of the same computer and
     * cancelled under that computer's tag, so a late list of the previous
     * computer removes nothing.
     */
    private fun dismissRemovedSessions(sessions: List<SessionResponse>) {
        val agentId = tokenStore.getAgentId()
        val listed = sessions.mapTo(HashSet()) { it.session_id }
        val previous = lastListed?.takeIf { it.first == agentId }?.second.orEmpty()
        lastListed = agentId to listed
        for (sessionId in previous - listed) dismissConnected(agentId, sessionId)
    }

    private fun observeAuth() {
        scope.launch {
            combine(sessionManager.authState, agentRepository.observeAgents()) { state, agents ->
                state to agents.isNotEmpty()
            }.collect { (state, hasComputers) ->
                if (!shouldRun(state, hasComputers)) {
                    stopForegroundCompat()
                    stopSelf()
                }
            }
        }
    }

    private fun isAppForeground(): Boolean =
        ProcessLifecycleOwner.get().lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)

    private fun buildPersistentNotification(): Notification =
        NotificationCompat.Builder(this, NotificationChannels.CONNECTION_STATUS)
            .setSmallIcon(R.drawable.ic_stat_notification)
            .setContentTitle("Mobaide connected")
            .setContentText("Listening for session alerts")
            .setOngoing(true)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .build()

    private fun stopForegroundCompat() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
            stopForeground(STOP_FOREGROUND_REMOVE)
        } else {
            @Suppress("DEPRECATION")
            stopForeground(true)
        }
    }

    override fun onDestroy() {
        scope.cancel()
        super.onDestroy()
    }

    companion object {
        private const val NOTIFICATION_ID = 1001

        /**
         * Pure suppression rule: notify unless the app is in the foreground AND
         * the user is already looking at the very session the event is for.
         * Alerts for a *different* session fire even when the app is open.
         */
        fun shouldNotify(
            appForeground: Boolean,
            visibleSessionId: String?,
            eventSessionId: String,
        ): Boolean = !(appForeground && visibleSessionId == eventSessionId)

        /**
         * Whether a user-events attention is the one to post: every computer
         * but the connected one, whose own socket brings the richer alert.
         */
        fun isOtherComputer(
            authState: SessionManager.AuthState,
            connectedAgentId: String?,
            eventAgentId: String,
        ): Boolean = !(authState == SessionManager.AuthState.FullyConnected && eventAgentId == connectedAgentId)

        /**
         * Whether alerts can arrive: signed in, and connected to a computer or
         * with one paired. Without a computer the ongoing notification would
         * promise alerts that cannot come.
         */
        fun shouldRun(authState: SessionManager.AuthState, hasComputers: Boolean): Boolean =
            when (authState) {
                SessionManager.AuthState.FullyConnected -> true
                SessionManager.AuthState.UserOnly -> hasComputers
                else -> false
            }

        fun start(context: Context) {
            ContextCompat.startForegroundService(
                context,
                Intent(context, SessionEventService::class.java),
            )
        }

        fun stop(context: Context) {
            context.stopService(Intent(context, SessionEventService::class.java))
        }
    }
}
