package com.mobaide.app.notifications

import android.Manifest
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import androidx.core.os.bundleOf
import com.mobaide.app.MainActivity
import com.mobaide.app.R
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.events.SessionAttentionUserEvent
import com.mobaide.app.data.network.dto.ChatRespondRequest
import com.mobaide.app.data.network.dto.SessionKind
import com.mobaide.app.data.network.dto.SessionResponse
import com.mobaide.app.data.repository.AgentRepository
import dagger.hilt.android.qualifiers.ApplicationContext
import javax.inject.Inject
import javax.inject.Singleton

/**
 * Builds and posts the heads-up "session needs you" notification.
 *
 * The connected computer alerts via [notify], every other one via
 * [notifyOtherComputer]. An alert's tag is the agent ID and its id the session
 * ID's hash, so one session ID on two computers gives two alerts. Posting is a
 * no-op when `POST_NOTIFICATIONS` is denied.
 */
@Singleton
class AttentionNotifier @Inject constructor(
    @ApplicationContext private val context: Context,
    private val tokenStore: TokenStore,
    private val agentRepository: AgentRepository,
) {
    /** An alert of the computer Mobaide is connected to now, from its full session row. */
    fun notify(session: SessionResponse) {
        val request = session.attention_request
        val content = attentionContent(
            reason = session.attention,
            label = attentionLabel(session.title, session.workspace_name, session.kind, session.kind_label),
            exitReason = session.exit_reason,
            requestToolKind = request?.tool_kind,
            requestTitle = request?.title,
        ) ?: return
        val requestId = request
            ?.takeIf { session.attention == "awaiting_permission" && it.isAnswerable }
            ?.id
        post(tokenStore.getAgentId(), session.session_id, content.first, content.second, requestId)
    }

    /**
     * An alert of another paired computer, from the wake notice of the user
     * events: the reason-only text, which names no session. A permission
     * alert that names its request offers Allow and Deny: the agent names one
     * only when Allow and Deny can answer it, and the answer goes to that
     * computer.
     */
    fun notifyOtherComputer(event: SessionAttentionUserEvent) {
        val content = anonymousAttentionContent(event.reason, event.request_tool_kind) ?: return
        val requestId = event.request_id?.takeIf { event.reason == "awaiting_permission" && it.isNotBlank() }
        post(event.agent_id, event.session_id, content.first, content.second, requestId)
    }

    /**
     * Posts (or replaces) the alert of [agentId]'s session. With [requestId],
     * it also offers Allow and Deny for that chat request, on that computer.
     * [alertOnce]: no sound or vibration when the alert already shows.
     */
    fun post(
        agentId: String?,
        sessionId: String,
        title: String,
        body: String,
        requestId: String? = null,
        alertOnce: Boolean = false,
    ) {
        if (!hasPermission()) return
        val notificationId = sessionId.hashCode()
        val tapIntent = Intent(context, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_NEW_TASK
            // Intent.filterEquals ignores extras: without a URI of its own, the
            // alerts of two computers' sessions with the same hash would share
            // one PendingIntent, and a tap could open the wrong one.
            data = alertUri(agentId, sessionId)
            putExtra(MainActivity.EXTRA_SESSION_ID, sessionId)
            if (agentId != null) putExtra(MainActivity.EXTRA_AGENT_ID, agentId)
        }
        val pending = PendingIntent.getActivity(
            context,
            notificationId,
            tapIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val builder = NotificationCompat.Builder(context, NotificationChannels.SESSION_ALERTS)
            .setSmallIcon(R.drawable.ic_stat_notification)
            .setContentTitle(title)
            .setContentText(body.substringBefore('\n'))
            // Collapsed, Android shows one line of body; the expanded form
            // keeps the end of a long one ("Approve it on the Mac …") and the
            // request's own title on its second line.
            .setStyle(NotificationCompat.BigTextStyle().bigText(body))
            .setAutoCancel(true)
            .setContentIntent(pending)
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setOnlyAlertOnce(alertOnce)
        computerName(agentId)?.let { builder.setSubText(it) }
        if (requestId != null) {
            builder.addExtras(bundleOf(EXTRA_REQUEST_ID to requestId))
            val target = PermissionActionReceiver.Target(sessionId, requestId, title, body, agentId)
            // Allow needs the device unlocked first; the receiver checks it
            // too. Deny stays usable when locked.
            builder.addAction(action("Allow", target, ChatRespondRequest.ALLOW, authenticate = true))
            builder.addAction(action("Deny", target, ChatRespondRequest.DENY, authenticate = false))
        }
        try {
            NotificationManagerCompat.from(context).notify(agentId, notificationId, builder.build())
        } catch (_: SecurityException) {
            // POST_NOTIFICATIONS revoked between the check and the post — ignore.
        }
    }

    private fun action(
        label: String,
        target: PermissionActionReceiver.Target,
        choice: String,
        authenticate: Boolean,
    ): NotificationCompat.Action {
        val intent = PermissionActionReceiver.intent(context, target, choice)
        // One request code per computer, request and choice: no alert reuses
        // another's PendingIntent extras. One shot: a captured action cannot
        // answer again.
        val pending = PendingIntent.getBroadcast(
            context,
            "${target.agentId}|${target.requestId}|$choice".hashCode(),
            intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_ONE_SHOT,
        )
        return NotificationCompat.Action.Builder(0, label, pending)
            .setAuthenticationRequired(authenticate)
            .build()
    }

    /**
     * The request the shown alert of [agentId]'s session offers Allow and
     * Deny for: null when no such alert shows, `""` when it offers none.
     */
    fun shownRequestId(agentId: String?, sessionId: String): String? {
        val id = sessionId.hashCode()
        val shown = context.getSystemService(NotificationManager::class.java)
            ?.activeNotifications
            ?.firstOrNull { it.id == id && it.tag == agentId }
            ?: return null
        return shown.notification.extras.getString(EXTRA_REQUEST_ID).orEmpty()
    }

    /** Dismiss a previously-posted alert once the session no longer needs the
     *  user (e.g. they responded from another device), so it doesn't linger. */
    fun cancel(agentId: String?, sessionId: String) {
        NotificationManagerCompat.from(context).cancel(agentId, sessionId.hashCode())
    }

    /** [cancel] for a session of the computer Mobaide is connected to now. */
    fun cancelConnected(sessionId: String) {
        cancel(tokenStore.getAgentId(), sessionId)
    }

    /**
     * Dismiss the alert of every session, of every computer. The foreground
     * service's own notification is on another channel and stays.
     */
    fun cancelAll() {
        val manager = context.getSystemService(NotificationManager::class.java) ?: return
        manager.activeNotifications
            .filter { it.notification.channelId == NotificationChannels.SESSION_ALERTS }
            .forEach { manager.cancel(it.tag, it.id) }
    }

    /** The name the user gave the computer, when the agent list knows it. */
    private fun computerName(agentId: String?): String? {
        if (agentId == null) return null
        return agentRepository.observeAgents().value
            .firstOrNull { it.agent_id == agentId }
            ?.name
            ?.takeIf { it.isNotBlank() }
    }

    private fun hasPermission(): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return true
        return ContextCompat.checkSelfPermission(
            context,
            Manifest.permission.POST_NOTIFICATIONS,
        ) == PackageManager.PERMISSION_GRANTED
    }

    companion object {
        private const val EXTRA_REQUEST_ID = "com.mobaide.app.request_id"
        private const val ALERT_URI_SCHEME = "mobaide-alert"

        /** What a chat request asks for, by its ACP tool kind. */
        private val PERMISSION_PHRASES = mapOf(
            "execute" to "wants to run a command",
            "edit" to "wants to edit files",
            "delete" to "wants to delete files",
            "move" to "wants to move files",
            "read" to "wants to read files",
            "search" to "wants to search files",
            "fetch" to "wants to fetch from the web",
        )

        /** One URI per computer and session: `mobaide-alert://<agentId>/<sessionId>`. */
        private fun alertUri(agentId: String?, sessionId: String): Uri =
            Uri.Builder()
                .scheme(ALERT_URI_SCHEME)
                .authority(agentId.orEmpty())
                .appendPath(sessionId)
                .build()

        /** `title` → workspace name → a label by kind, each only when not blank. */
        internal fun attentionLabel(
            title: String?,
            workspaceName: String?,
            kind: SessionKind,
            kindLabel: String?,
        ): String =
            title?.takeIf { it.isNotBlank() }
                ?: workspaceName?.takeIf { it.isNotBlank() }
                ?: fallbackLabel(kind, kindLabel)

        /**
         * The alert's title and body for an attention reason, or null when the
         * reason is absent or unknown. Mirrors web `attentionContent.ts` and
         * server `push/content.py`.
         */
        internal fun attentionContent(
            reason: String?,
            label: String,
            exitReason: String?,
            requestToolKind: String?,
            requestTitle: String?,
        ): Pair<String, String>? = when (reason) {
            "awaiting_permission" -> "Permission needed" to permissionBody(label, requestToolKind, requestTitle)
            "awaiting_os_permission" -> "Action needed on your Mac" to
                "$label is paused — your Mac is asking to allow file access. Approve it on the Mac to continue."
            "turn_finished" -> "Your move" to "$label finished its turn — tap to continue"
            "turn_failed" -> "Turn failed" to "$label hit an error — tap to see what happened"
            "ended" -> {
                val suffix = exitReason
                    ?.takeIf { it.isNotBlank() }
                    ?.let { " ($it)" }
                    .orEmpty()
                "Session ended$suffix" to label
            }
            else -> null
        }

        /**
         * The alert for a session with no row (PROTOCOL.md "Secure channel
         * alerts"), from the reason and the tool kind only. Mirrors web
         * `anonymousAttentionContent`.
         */
        internal fun anonymousAttentionContent(reason: String?, requestToolKind: String?): Pair<String, String>? =
            if (reason == "ended") {
                "Session ended" to "A session ended"
            } else {
                attentionContent(reason, ANONYMOUS_LABEL, exitReason = null, requestToolKind, requestTitle = null)
            }

        private const val ANONYMOUS_LABEL = "A session"

        /**
         * "<label> wants to run a command", then the request's title on a
         * second line when known. The server's `push/content.py` sends the same
         * words without the title.
         */
        private fun permissionBody(label: String, toolKind: String?, requestTitle: String?): String {
            val phrase = PERMISSION_PHRASES[toolKind] ?: "is waiting for your approval"
            val title = requestTitle?.trim().orEmpty()
            return if (title.isEmpty()) "$label $phrase" else "$label $phrase\n$title"
        }

        /** The label for a session with neither a title nor a workspace. */
        private fun fallbackLabel(kind: SessionKind, kindLabel: String?): String = when (kind) {
            SessionKind.Claude -> "Claude session"
            SessionKind.Codex -> "Codex session"
            SessionKind.Antigravity -> "Antigravity session"
            SessionKind.OpenCode -> "OpenCode session"
            SessionKind.Copilot -> "GitHub Copilot session"
            SessionKind.Cursor -> "Cursor session"
            SessionKind.Junie -> "Junie session"
            SessionKind.Pi -> "Pi session"
            SessionKind.AutoScan -> "Auto Scan session"
            SessionKind.Shell -> "Terminal session"
            is SessionKind.Custom -> kindLabel?.takeIf { it.isNotBlank() }
                ?.let { "$it session" }
                ?: "Agent session"
        }
    }
}
