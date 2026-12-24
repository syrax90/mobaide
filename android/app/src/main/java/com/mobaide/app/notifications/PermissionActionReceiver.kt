package com.mobaide.app.notifications

import android.app.KeyguardManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.SystemClock
import com.mobaide.app.data.auth.SessionManager
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.events.OtherAgentChannels
import com.mobaide.app.data.network.ApiException
import com.mobaide.app.data.network.RestApi
import com.mobaide.app.data.network.dto.ChatRespondRequest
import com.mobaide.app.data.repository.extractDetail
import com.mobaide.app.data.securechannel.ApprovalRefusal
import com.mobaide.app.data.securechannel.SecureOrders
import com.mobaide.app.data.securechannel.SecureRequestChannels
import com.mobaide.app.data.securechannel.SecureRequestInterceptor
import com.mobaide.app.data.repository.AgentRepository
import com.mobaide.app.ui.securechannel.SecureChannelCopy
import dagger.hilt.EntryPoint
import dagger.hilt.InstallIn
import dagger.hilt.android.EntryPointAccessors
import dagger.hilt.components.SingletonComponent
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.withTimeoutOrNull
import java.io.IOException

/**
 * Answers a chat permission from the Allow or Deny action of its alert
 * ([AttentionNotifier]) with one REST call to the computer that raised it:
 * through the connected agent's connection, or, for another computer, with a
 * token minted for that agent and kept in memory only ([OtherAgentChannels]),
 * never in [TokenStore]. The alert goes at once, so a second tap cannot send
 * a second answer; when the answer fails, an alert says why. Neither touches the
 * alert of another request of the session (the next one) when it shows.
 *
 * Allow is refused while the device stays locked, on every Android version.
 * Android 12+ asks for the unlock itself (`setAuthenticationRequired`) but
 * delivers the broadcast while the keyguard is still going away, so the
 * receiver waits for it a moment; that flag holds only for a tap in the
 * shade, not for another app that sends the action (a notification
 * listener). Older versions cannot ask, so a locked Allow is refused at once.
 */
class PermissionActionReceiver : BroadcastReceiver() {

    /** The alert an action belongs to: enough to answer it and to post it again. */
    data class Target(
        val sessionId: String,
        val requestId: String,
        val title: String,
        val body: String,
        // The computer the alert is from, which the answer goes to. Also the
        // alert's tag. Null only for an alert posted before alerts named
        // their computer: the connected one.
        val agentId: String?,
    )

    @EntryPoint
    @InstallIn(SingletonComponent::class)
    interface Dependencies {
        fun restApi(): RestApi
        fun notifier(): AttentionNotifier
        fun tokenStore(): TokenStore
        fun sessionManager(): SessionManager
        fun agentRepository(): AgentRepository
        fun otherAgentChannels(): OtherAgentChannels
    }

    override fun onReceive(context: Context, intent: Intent) {
        val target = targetFrom(intent) ?: return
        val choice = intent.getStringExtra(EXTRA_CHOICE)
            ?.takeIf { it == ChatRespondRequest.ALLOW || it == ChatRespondRequest.DENY }
            ?: return
        val deps = EntryPointAccessors.fromApplication(context.applicationContext, Dependencies::class.java)
        val notifier = deps.notifier()
        val sessionManager = deps.sessionManager()
        val connected = deps.tokenStore().getAgentId()
        // Another computer's alert, or one whose computer is no longer the
        // connected one: the answer goes to that computer on its own token.
        val otherAgentId = target.agentId?.takeIf {
            SessionEventService.isOtherComputer(sessionManager.authState.value, connected, it)
        }
        if (!sessionManager.isUserAuthenticated() || (otherAgentId == null && connected == null)) {
            notifier.post(target.agentId, target.sessionId, FAILURE_TITLE, failureBody(401))
            return
        }
        val locked = choice == ChatRespondRequest.ALLOW && isLocked(context)
        if (locked && Build.VERSION.SDK_INT < Build.VERSION_CODES.S) {
            notifier.post(
                target.agentId,
                target.sessionId,
                target.title,
                unlockFirst(target.body),
                target.requestId,
                alertOnce = true,
            )
            return
        }
        // A newer request's alert (raised while the unlock went on) stays.
        val shownNow = notifier.shownRequestId(target.agentId, target.sessionId)
        if (shownNow == null || shownNow == target.requestId) notifier.cancel(target.agentId, target.sessionId)
        val pending = goAsync()
        scope.launch {
            try {
                // Android 12+ sends an Allow that asked for the unlock while
                // the keyguard is still going away.
                val started = SystemClock.elapsedRealtime()
                if (locked && !unlockedWithin(context, UNLOCK_WAIT_MS)) {
                    val shown = notifier.shownRequestId(target.agentId, target.sessionId)
                    if (shown == null || shown == target.requestId) {
                        notifier.post(target.agentId, target.sessionId, target.title, unlockFirst(target.body), target.requestId)
                    }
                    return@launch
                }
                val left = TIMEOUT_MS - (SystemClock.elapsedRealtime() - started)
                val failure = if (otherAgentId != null) {
                    answerOnOtherComputer(deps.agentRepository(), deps.otherAgentChannels(), otherAgentId, target, choice, left)
                } else {
                    answer(deps.restApi(), target, choice, left)
                }
                // The alert of the next request may already show; the one
                // this tap cancelled can still be listed for a moment.
                val shown = notifier.shownRequestId(target.agentId, target.sessionId)
                if (failure != null && (shown == null || shown == target.requestId)) {
                    notifier.post(target.agentId, target.sessionId, FAILURE_TITLE, failure)
                }
            } finally {
                pending.finish()
            }
        }
    }

    private fun isLocked(context: Context): Boolean =
        context.getSystemService(KeyguardManager::class.java)?.isDeviceLocked == true

    private suspend fun unlockedWithin(context: Context, timeoutMs: Long): Boolean =
        withTimeoutOrNull(timeoutMs) {
            while (isLocked(context)) delay(UNLOCK_POLL_MS)
            true
        } ?: false

    private fun unlockFirst(body: String): String = "$UNLOCK_FIRST\n${body.removePrefix("$UNLOCK_FIRST\n")}"

    companion object {
        private const val ACTION = "com.mobaide.app.action.ANSWER_PERMISSION"
        private const val EXTRA_SESSION_ID = "session_id"
        private const val EXTRA_REQUEST_ID = "request_id"
        private const val EXTRA_TITLE = "title"
        private const val EXTRA_BODY = "body"
        private const val EXTRA_CHOICE = "choice"
        private const val EXTRA_AGENT_ID = "agent_id"

        // The whole hold of the broadcast, the unlock wait and, for another
        // computer, the agent list and the token mint included: well inside
        // the time a goAsync() receiver may keep it.
        private const val TIMEOUT_MS = 8_000L
        private const val UNLOCK_WAIT_MS = 2_000L
        private const val UNLOCK_POLL_MS = 100L

        private const val UNLOCK_FIRST = "Unlock your phone first, then tap Allow."
        private const val FAILURE_TITLE = "Could not answer"

        private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

        fun intent(context: Context, target: Target, choice: String): Intent =
            Intent(context, PermissionActionReceiver::class.java).apply {
                action = ACTION
                putExtra(EXTRA_SESSION_ID, target.sessionId)
                putExtra(EXTRA_REQUEST_ID, target.requestId)
                putExtra(EXTRA_TITLE, target.title)
                putExtra(EXTRA_BODY, target.body)
                putExtra(EXTRA_CHOICE, choice)
                putExtra(EXTRA_AGENT_ID, target.agentId)
            }

        private fun targetFrom(intent: Intent): Target? {
            if (intent.action != ACTION) return null
            return Target(
                sessionId = intent.getStringExtra(EXTRA_SESSION_ID) ?: return null,
                requestId = intent.getStringExtra(EXTRA_REQUEST_ID) ?: return null,
                title = intent.getStringExtra(EXTRA_TITLE).orEmpty(),
                body = intent.getStringExtra(EXTRA_BODY).orEmpty(),
                agentId = intent.getStringExtra(EXTRA_AGENT_ID),
            )
        }

        /** The answer sent through the connected agent, or the body of the "Could not answer" alert. */
        internal suspend fun answer(
            restApi: RestApi,
            target: Target,
            choice: String,
            timeoutMs: Long = TIMEOUT_MS,
        ): String? = failureOf(timeoutMs) {
            restApi.respondToChatRequest(target.sessionId, ChatRespondRequest(target.requestId, choice))
            null
        }

        /**
         * The answer sent to [agentId], another computer of the account, or
         * the body of the "Could not answer" alert. The computer comes from a
         * fresh agent list first: one removed since the alert mints no token.
         */
        internal suspend fun answerOnOtherComputer(
            agentRepository: AgentRepository,
            channels: OtherAgentChannels,
            agentId: String,
            target: Target,
            choice: String,
            timeoutMs: Long = TIMEOUT_MS,
        ): String? = failureOf(timeoutMs) {
            agentRepository.refreshAgents()
            if (agentRepository.observeAgents().value.none { it.agent_id == agentId }) {
                NOT_PAIRED
            } else {
                channels.respondToChatRequest(agentId, target.sessionId, ChatRespondRequest(target.requestId, choice))
                null
            }
        }

        /** What [block] gives within [timeoutMs], or the failure body of what it threw. */
        private suspend fun failureOf(timeoutMs: Long, block: suspend () -> String?): String? =
            try {
                withTimeout(timeoutMs) { block() }
            } catch (e: ApiException) {
                failureBody(e.code, extractDetail(e.errorBody) as? String)
            } catch (_: TimeoutCancellationException) {
                // A computer that hangs may still apply an answer the relay
                // already handed to it.
                NO_REPLY
            } catch (_: IOException) {
                NO_CONNECTION
            } catch (e: CancellationException) {
                throw e
            } catch (_: IllegalStateException) {
                // No agent connection is configured any more, or no user.
                failureBody(401)
            } catch (_: Exception) {
                failureBody(-1)
            }

        private const val NO_CONNECTION = "No connection to your computer. Tap to open."
        private const val NO_REPLY = "Your computer did not reply in time. Tap to open and check."

        /** Same words as iOS's `PermissionActionHandler.failureBody`. */
        internal const val NOT_PAIRED = "This computer is no longer paired. Tap to open."

        private val BLOCKED_PIN_DETAILS = setOf(
            SecureRequestChannels.DEVICE_REMOVED_DETAIL,
            SecureRequestChannels.KEY_CHANGED_DETAIL,
            SecureRequestChannels.APPROVAL_PENDING_DETAIL,
            SecureOrders.UPDATE_COMPUTER_DETAIL,
        ) + ApprovalRefusal.ALL_TEXTS

        /**
         * Same words as iOS's `PermissionActionHandler.failureBody`. [detail]
         * tells a secure channel refusal apart from a sign-out and an offline computer.
         */
        internal fun failureBody(code: Int, detail: String? = null): String = when {
            code == 503 && detail == SecureRequestInterceptor.NOT_ENROLLED_DETAIL ->
                "$detail ${SecureChannelCopy.NOT_ENROLLED_STEPS}"
            code == 503 && detail in BLOCKED_PIN_DETAILS -> "This device cannot use this computer now. Tap to open."
            code == 409 -> "The request was already answered. Tap to open."
            code == 404 -> "The chat session has ended. Tap to open."
            code == 401 || code == 403 -> "Sign in to Mobaide again. Tap to open."
            code == 503 -> "Your computer is offline. Tap to open."
            else -> "Something went wrong. Tap to open."
        }
    }
}
