package com.mobaide.app.notifications

import android.Manifest
import android.app.Application
import android.app.Notification
import android.app.NotificationManager
import android.os.Looper
import androidx.test.core.app.ApplicationProvider
import com.mobaide.app.data.auth.SessionManager
import com.mobaide.app.data.auth.SessionManager.AuthState
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.events.OtherAgentChannels
import com.mobaide.app.data.network.ApiException
import com.mobaide.app.data.network.RestApi
import com.mobaide.app.data.network.dto.AgentSummaryResponse
import com.mobaide.app.data.network.dto.ChatRespondRequest
import com.mobaide.app.data.repository.AgentRepository
import dagger.hilt.android.EntryPointAccessors
import io.mockk.Runs
import io.mockk.coEvery
import io.mockk.every
import io.mockk.just
import io.mockk.mockk
import io.mockk.mockkStatic
import io.mockk.unmockkStatic
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.MutableStateFlow
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import okio.Buffer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.shadow.api.Shadow
import org.robolectric.shadows.ShadowBroadcastPendingResult
import org.robolectric.shadows.ShadowBroadcastReceiver
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.TimeUnit

/**
 * An Allow or Deny tap removes the alert it came from, but never the alert of
 * a newer request of the same session: Android 12+ delivers an Allow only
 * after the unlock, and the next request's alert can show by then. The answer
 * to another computer's alert goes to that computer, on a token minted for it.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class PermissionActionReceiverTest {

    private lateinit var application: Application
    private lateinit var notifier: AttentionNotifier
    private lateinit var agentRepository: AgentRepository

    /** The account's computers, as the central server lists them. */
    private val listed = MutableStateFlow(listOf(computer(AGENT), computer(OTHER_AGENT)))

    /** Answers sent through the connected computer's connection. */
    private val connectedAnswers = CopyOnWriteArrayList<ChatRespondRequest>()

    /** What the connection to the connected computer answers in place of taking the answer. */
    private var refusal: ApiException? = null

    /** Requests that reached another computer, and the agents a token was minted for. */
    private val otherRequests = CopyOnWriteArrayList<Request>()
    private val mints = CopyOnWriteArrayList<String>()
    private val channelsScope = CoroutineScope(SupervisorJob() + Dispatchers.Unconfined)

    private fun computer(id: String) =
        AgentSummaryResponse(agent_id = id, name = id, online = true, created_at = "t")

    @Before
    fun setUp() {
        application = ApplicationProvider.getApplicationContext()
        shadowOf(application).grantPermissions(Manifest.permission.POST_NOTIFICATIONS)
        NotificationChannels.ensureCreated(application)
        val tokenStore = mockk<TokenStore>()
        every { tokenStore.getAgentId() } returns AGENT
        val restApi = mockk<RestApi>()
        coEvery { restApi.respondToChatRequest(any(), any()) } coAnswers {
            refusal?.let { throw it }
            connectedAnswers += secondArg<ChatRespondRequest>()
        }
        agentRepository = mockk<AgentRepository>()
        every { agentRepository.observeAgents() } returns listed
        coEvery { agentRepository.refreshAgents() } just Runs
        val auth = MutableStateFlow<AuthState>(AuthState.FullyConnected)
        val sessionManager = mockk<SessionManager>()
        every { sessionManager.authState } returns auth
        every { sessionManager.isUserAuthenticated() } returns true
        val http = OkHttpClient.Builder()
            .addInterceptor { chain ->
                otherRequests += chain.request()
                Response.Builder()
                    .request(chain.request())
                    .protocol(Protocol.HTTP_1_1)
                    .code(200)
                    .message("test")
                    .body("""{"answered":true}""".toResponseBody())
                    .build()
            }
            .build()
        val channels = OtherAgentChannels(
            authState = auth,
            connectedAgentId = { AGENT },
            sockets = { _, _, _ -> error("no channel is opened for an answer") },
            mintToken = { agentId -> mints += agentId; "minted-for-$agentId" },
            http = http,
            relayUrl = { "https://relay.test" },
            scope = channelsScope,
        )
        notifier = AttentionNotifier(application, tokenStore, agentRepository)
        val deps = object : PermissionActionReceiver.Dependencies {
            override fun restApi() = restApi
            override fun notifier() = notifier
            override fun tokenStore() = tokenStore
            override fun sessionManager() = sessionManager
            override fun agentRepository() = agentRepository
            override fun otherAgentChannels() = channels
        }
        mockkStatic(EntryPointAccessors::class)
        every {
            EntryPointAccessors.fromApplication(any(), PermissionActionReceiver.Dependencies::class.java)
        } returns deps
    }

    @After
    fun tearDown() {
        unmockkStatic(EntryPointAccessors::class)
        channelsScope.cancel()
    }

    private fun target(requestId: String, agentId: String = AGENT) = PermissionActionReceiver.Target(
        sessionId = SESSION,
        requestId = requestId,
        title = "Permission needed",
        body = "api refactor wants to run a command\nnpm test",
        agentId = agentId,
    )

    private fun showAlertFor(requestId: String, agentId: String = AGENT) {
        val alert = target(requestId, agentId)
        notifier.post(alert.agentId, alert.sessionId, alert.title, alert.body, alert.requestId)
    }

    /** Delivers the action and waits until the receiver's answer ends. */
    private fun tap(requestId: String, choice: String, agentId: String = AGENT) {
        val intent = PermissionActionReceiver.intent(application, target(requestId, agentId), choice)
        val receiver = shadowOf(application).registeredReceivers
            .map { it.broadcastReceiver }
            .filterIsInstance<PermissionActionReceiver>()
            .single()
        application.sendBroadcast(intent)
        shadowOf(Looper.getMainLooper()).idle()
        val pending = Shadow.extract<ShadowBroadcastReceiver>(receiver).originalPendingResult
        Shadow.extract<ShadowBroadcastPendingResult>(pending).future.get(5, TimeUnit.SECONDS)
    }

    @Test
    fun lateAnswer_keepsTheAlertOfANewerRequest() {
        showAlertFor(NEWER)

        tap(OLDER, ChatRespondRequest.ALLOW)

        assertEquals(NEWER, notifier.shownRequestId(AGENT, SESSION))
    }

    @Test
    fun answer_removesTheAlertItCameFrom() {
        // A second tap on the same alert must not send a second answer.
        showAlertFor(OLDER)

        tap(OLDER, ChatRespondRequest.ALLOW)

        assertNull(notifier.shownRequestId(AGENT, SESSION))
    }

    @Test
    fun answer_keepsTheAlertOfTheSameSessionIdOnAnotherComputer() {
        // Session IDs are unique only on one computer.
        showAlertFor(OLDER)
        notifier.post(OTHER_AGENT, SESSION, "Your move", "api refactor finished its turn — tap to continue")

        tap(OLDER, ChatRespondRequest.ALLOW)

        assertNull(notifier.shownRequestId(AGENT, SESSION))
        assertEquals("", notifier.shownRequestId(OTHER_AGENT, SESSION))
    }

    @Test
    fun answerToAnotherComputersAlert_goesToThatComputer_onATokenMintedForIt() {
        showAlertFor(OLDER, OTHER_AGENT)

        tap(OLDER, ChatRespondRequest.DENY, OTHER_AGENT)

        // Never through the connected computer: it does not have this request.
        assertTrue(connectedAnswers.isEmpty())
        assertEquals(listOf(OTHER_AGENT), mints)
        val sent = otherRequests.single()
        assertEquals("https://relay.test/proxy/$OTHER_AGENT/api/sessions/$SESSION/chat/respond", sent.url.toString())
        assertEquals("Bearer minted-for-$OTHER_AGENT", sent.header("Authorization"))
        val body = Buffer().also { sent.body!!.writeTo(it) }.readUtf8()
        assertTrue(body, body.contains("\"request_id\":\"$OLDER\"") && body.contains("\"choice\":\"${ChatRespondRequest.DENY}\""))
        assertNull(notifier.shownRequestId(OTHER_AGENT, SESSION))
    }

    @Test
    fun answerToAComputerNoLongerPaired_mintsNoToken_andSaysWhy() {
        showAlertFor(OLDER, OTHER_AGENT)
        // Removed from the account since its alert came.
        coEvery { agentRepository.refreshAgents() } coAnswers { listed.value = listOf(computer(AGENT)) }

        tap(OLDER, ChatRespondRequest.DENY, OTHER_AGENT)

        assertTrue(mints.isEmpty())
        assertTrue(otherRequests.isEmpty())
        assertTrue(connectedAnswers.isEmpty())
        assertEquals(PermissionActionReceiver.NOT_PAIRED, shownText(OTHER_AGENT))
    }

    private fun shownText(agentId: String): String? =
        application.getSystemService(NotificationManager::class.java)
            .activeNotifications.single { it.tag == agentId }.notification
            .extras.getCharSequence(Notification.EXTRA_TEXT)?.toString()

    @Test
    fun answerOnADeviceThatTheComputerDoesNotAccept_namesBothWaysIn_andAnOfflineComputerIsToldApart() {
        for ((detail, text) in listOf(
            "This computer accepts only encrypted devices." to
                "This computer accepts only encrypted devices. " +
                "Approve this device from a phone that this computer already accepts. " +
                "Or run mobaide-agent devices add on the computer (on Windows, as administrator) and scan the code.",
            "Agent is offline" to "Your computer is offline. Tap to open.",
        )) {
            showAlertFor(OLDER)
            refusal = ApiException(503, """{"detail":"$detail"}""")

            tap(OLDER, ChatRespondRequest.ALLOW)

            assertEquals(text, shownText(AGENT))
        }
        assertTrue(connectedAnswers.isEmpty())
    }

    private companion object {
        const val SESSION = "s1"
        const val AGENT = "agent-a"
        const val OTHER_AGENT = "agent-b"
        const val OLDER = "r:1:aaaaaa"
        const val NEWER = "r:2:bbbbbb"
    }
}
