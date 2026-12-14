package com.mobaide.app.notifications

import android.Manifest
import android.app.Application
import android.app.Notification
import android.app.NotificationManager
import androidx.core.app.NotificationCompat
import androidx.test.core.app.ApplicationProvider
import com.mobaide.app.MainActivity
import com.mobaide.app.R
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.events.SessionAttentionUserEvent
import com.mobaide.app.data.network.dto.AgentSummaryResponse
import com.mobaide.app.data.network.dto.AttentionRequest
import com.mobaide.app.data.network.dto.ChatRespondRequest
import com.mobaide.app.data.network.dto.SessionKind
import com.mobaide.app.data.network.dto.SessionResponse
import com.mobaide.app.data.repository.AgentRepository
import io.mockk.every
import io.mockk.mockk
import kotlinx.coroutines.flow.MutableStateFlow
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config

/**
 * Copy-mapping tests for [AttentionNotifier.attentionContent] via the public
 * [AttentionNotifier.notify] path. Mirrors the existing `awaiting_permission`
 * deserialization coverage in `SessionResponseAttentionTest`, but asserts the
 * user-visible notification title/text the agent's `awaiting_os_permission`
 * heuristic produces.
 *
 * Robolectric (SDK 33) so the real notification post can be read back through
 * the shadow `NotificationManager`; POST_NOTIFICATIONS is granted up front
 * because [AttentionNotifier.notify] is a no-op without it on Tiramisu+.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class AttentionNotifierTest {

    private lateinit var application: Application
    private lateinit var manager: NotificationManager
    private lateinit var notifier: AttentionNotifier

    private fun session(
        attention: String?,
        title: String? = null,
        workspaceName: String? = null,
        exitReason: String? = null,
        kind: SessionKind = SessionKind.Claude,
        kindLabel: String? = null,
        attentionRequest: AttentionRequest? = null,
    ) = SessionResponse(
        session_id = "s1",
        state = "running",
        created_at = "2026-04-11T10:00:00Z",
        title = title,
        workspace_name = workspaceName,
        kind = kind,
        kind_label = kindLabel,
        attention = attention,
        exit_reason = exitReason,
        attention_request = attentionRequest,
    )

    private fun request(
        choices: List<String> = listOf(ChatRespondRequest.ALLOW, ChatRespondRequest.DENY),
    ) = AttentionRequest(id = "r:3:a1b2c3", title = "npm test", tool_kind = "execute", choices = choices)

    private fun otherComputerEvent(reason: String = "awaiting_permission") = SessionAttentionUserEvent(
        session_id = "s1",
        reason = reason,
        agent_id = "agent-b",
        request_id = "r:3:a1b2c3",
        request_tool_kind = "execute",
    )

    private fun computer(id: String, name: String) =
        AgentSummaryResponse(agent_id = id, name = name, online = true, created_at = "t")

    /** The one alert shown with [tag], the computer it is from. */
    private fun shownAlert(tag: String): Notification {
        val shown = manager.activeNotifications.filter { it.tag == tag }
        assertEquals("expected one alert of $tag", 1, shown.size)
        return shown.single().notification
    }

    private fun lastNotification(): Notification {
        val posted = shadowOf(manager).allNotifications
        assertTrue("expected a posted notification", posted.isNotEmpty())
        return posted.last()
    }

    @Before
    fun setUp() {
        application = ApplicationProvider.getApplicationContext()
        shadowOf(application).grantPermissions(Manifest.permission.POST_NOTIFICATIONS)
        NotificationChannels.ensureCreated(application)
        manager = application.getSystemService(NotificationManager::class.java)
        val tokenStore = mockk<TokenStore>()
        every { tokenStore.getAgentId() } returns "agent-a"
        val agentRepository = mockk<AgentRepository>()
        every { agentRepository.observeAgents() } returns
            MutableStateFlow(listOf(computer("agent-a", "Work Mac"), computer("agent-b", "Studio Mac")))
        notifier = AttentionNotifier(application, tokenStore, agentRepository)
    }

    @Test
    fun awaitingOsPermission_blankLabelsFallBackToDefault() {
        notifier.notify(
            session(attention = "awaiting_os_permission", title = "  ", workspaceName = ""),
        )

        val body = lastNotification().extras.getString(Notification.EXTRA_TEXT).orEmpty()
        assertTrue(body.startsWith("Claude session is paused"))
    }

    @Test
    fun expandedNotification_showsTheWholeBody() {
        notifier.notify(session(attention = "awaiting_os_permission", title = "deploy"))

        assertEquals(
            "deploy is paused — your Mac is asking to allow file access. Approve it on the Mac to continue.",
            lastNotification().extras.getCharSequence(Notification.EXTRA_BIG_TEXT)?.toString(),
        )
    }

    @Test
    fun untitledCursorSession_isNamedAfterItsKind() {
        notifier.notify(
            session(attention = "turn_failed", title = " ", workspaceName = "", kind = SessionKind.Cursor),
        )

        val body = lastNotification().extras.getString(Notification.EXTRA_TEXT).orEmpty()
        assertTrue(body, body.startsWith("Cursor session hit an error"))
    }

    @Test
    fun titleAndWorkspace_stillWinOverTheKind() {
        notifier.notify(
            session(attention = "turn_failed", workspaceName = "mobaide", kind = SessionKind.Codex),
        )

        val body = lastNotification().extras.getString(Notification.EXTRA_TEXT).orEmpty()
        assertTrue(body.startsWith("mobaide hit an error"))
    }

    @Test
    fun answerableChatPermission_offersAllowBehindAnUnlockAndDeny() {
        notifier.notify(
            session(attention = "awaiting_permission", title = "api refactor", attentionRequest = request()),
        )

        val notification = lastNotification()
        assertEquals(
            "api refactor wants to run a command\nnpm test",
            notification.extras.getCharSequence(Notification.EXTRA_BIG_TEXT)?.toString(),
        )
        val actions = notification.actions.orEmpty().toList()
        assertEquals(listOf("Allow", "Deny"), actions.map { it.title.toString() })
        assertEquals(listOf(true, false), actions.map { it.isAuthenticationRequired })
        val answers = actions.map { shadowOf(it.actionIntent).savedIntent }
        assertEquals(listOf("r:3:a1b2c3", "r:3:a1b2c3"), answers.map { it.getStringExtra("request_id") })
        assertEquals(
            listOf(ChatRespondRequest.ALLOW, ChatRespondRequest.DENY),
            answers.map { it.getStringExtra("choice") },
        )
        // The receiver answers only through the agent that posted the alert.
        assertEquals(listOf("agent-a", "agent-a"), answers.map { it.getStringExtra("agent_id") })
    }

    @Test
    fun shownRequestId_namesTheRequestTheShownAlertAnswers() {
        // The receiver skips its failure alert only when the session's shown
        // alert names another request, so a plain alert must read as "".
        assertNull(notifier.shownRequestId("agent-a", "s1"))

        notifier.notify(session(attention = "awaiting_permission", attentionRequest = request()))
        assertEquals("r:3:a1b2c3", notifier.shownRequestId("agent-a", "s1"))
        // The same session ID on another computer is another session.
        assertNull(notifier.shownRequestId("agent-b", "s1"))

        notifier.notify(session(attention = "turn_finished"))
        assertEquals("", notifier.shownRequestId("agent-a", "s1"))
    }

    @Test
    fun otherComputersPermission_namesTheComputer_andOffersAnswersThatGoToIt() {
        // The user event never carries the request's title. The connected
        // computer may have a request of the same ID: its answers stay its own.
        notifier.notify(
            session(attention = "awaiting_permission", title = "api refactor", attentionRequest = request()),
        )
        notifier.notifyOtherComputer(otherComputerEvent())

        val notification = shownAlert("agent-b")
        assertEquals("Studio Mac", notification.extras.getCharSequence(Notification.EXTRA_SUB_TEXT)?.toString())
        // Reason-only text: the user event passes the relay, so its title is never read.
        assertEquals(
            "A session wants to run a command",
            notification.extras.getCharSequence(Notification.EXTRA_BIG_TEXT)?.toString(),
        )
        assertEquals("r:3:a1b2c3", notifier.shownRequestId("agent-b", "s1"))
        for (agentId in listOf("agent-a", "agent-b")) {
            val actions = shownAlert(agentId).actions.orEmpty().toList()
            assertEquals(listOf("Allow", "Deny"), actions.map { it.title.toString() })
            val answers = actions.map { shadowOf(it.actionIntent).savedIntent }
            assertEquals(listOf(agentId, agentId), answers.map { it.getStringExtra("agent_id") })
            assertEquals(
                listOf(ChatRespondRequest.ALLOW, ChatRespondRequest.DENY),
                answers.map { it.getStringExtra("choice") },
            )
        }
    }

    @Test
    fun otherComputersAlertThatIsNotAPermission_offersNoAnswer() {
        // The event can name a request with any reason; only a permission is answered.
        notifier.notifyOtherComputer(otherComputerEvent(reason = "turn_finished"))

        assertTrue(shownAlert("agent-b").actions.isNullOrEmpty())
        assertEquals("", notifier.shownRequestId("agent-b", "s1"))
    }

    @Test
    fun sameSessionIdOnTwoComputers_givesTwoAlerts_thatEachOpenTheirOwnComputer() {
        notifier.notify(session(attention = "turn_finished"))
        notifier.notifyOtherComputer(otherComputerEvent(reason = "turn_finished"))

        for (agentId in listOf("agent-a", "agent-b")) {
            val tap = shadowOf(shownAlert(agentId).contentIntent).savedIntent
            assertEquals(agentId, tap.getStringExtra(MainActivity.EXTRA_AGENT_ID))
            assertEquals("s1", tap.getStringExtra(MainActivity.EXTRA_SESSION_ID))
        }
    }

    @Test
    fun cancel_removesThatComputersAlertOnly_whenTwoShareTheSessionId() {
        // Another computer's attention cleared: the connected computer's alert
        // for its own session of that ID stays.
        notifier.notify(session(attention = "turn_finished"))
        notifier.notifyOtherComputer(otherComputerEvent())

        notifier.cancel("agent-b", "s1")

        assertEquals(listOf("agent-a"), manager.activeNotifications.map { it.tag })
    }

    @Test
    fun cancelAll_removesEveryComputersAlerts_butNotTheServiceNotification() {
        // Sign-out: the foreground service may still be stopping, and its
        // notification must not be pulled from under it.
        val ongoing = NotificationCompat.Builder(application, NotificationChannels.CONNECTION_STATUS)
            .setSmallIcon(R.drawable.ic_stat_notification)
            .build()
        manager.notify(SERVICE_NOTIFICATION_ID, ongoing)
        notifier.notify(session(attention = "turn_finished"))
        notifier.notifyOtherComputer(otherComputerEvent())

        notifier.cancelAll()

        assertEquals(listOf(SERVICE_NOTIFICATION_ID), manager.activeNotifications.map { it.id })
    }

    @Test
    fun requestThisBuildCannotAnswer_getsAPlainAlert() {
        // A newer agent that offers other choices: no action may send one it
        // did not offer.
        notifier.notify(
            session(
                attention = "awaiting_permission",
                attentionRequest = request(choices = listOf(ChatRespondRequest.ALLOW, "allow_always")),
            ),
        )

        assertTrue(lastNotification().actions.isNullOrEmpty())
    }

    @Test
    fun unknownAttention_postsNothing() {
        // Unknown reasons fall through to a null content pair → no post, so a
        // future server-side reason can't crash the client.
        notifier.notify(session(attention = "some_future_reason"))
        assertTrue(shadowOf(manager).allNotifications.isEmpty())
    }

    @Test
    fun awaitingOsPermission_doesNotPostWithoutNotificationPermission() {
        shadowOf(application).denyPermissions(Manifest.permission.POST_NOTIFICATIONS)
        notifier.notify(session(attention = "awaiting_os_permission"))
        assertTrue(shadowOf(manager).allNotifications.isEmpty())
    }

    private companion object {
        const val SERVICE_NOTIFICATION_ID = 1001
    }
}
