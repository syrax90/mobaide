package com.mobaide.app.data.securechannel

import android.content.Context
import com.mobaide.app.data.network.dto.AgentSummaryResponse
import com.mobaide.app.data.network.dto.MobileTokenResponse
import com.mobaide.app.data.repository.AgentRepository
import com.mobaide.app.ui.devices.removalTitle
import com.mobaide.app.ui.securechannel.DeviceApprovalCopy
import io.mockk.coEvery
import io.mockk.every
import io.mockk.mockk
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

/**
 * The order queue of PROTOCOL.md "Secure channel order queue": what stays in
 * the stored queue after each answer, and what a full queue does. The store is
 * real (plain prefs under Robolectric); the request channel answers each
 * request ID with a set status.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class SecureOrdersTest {

    private lateinit var store: SecureChannelAccountStore
    private val answers = HashMap<String, Int>()

    /** A whole response for a request ID, in place of the status in [answers]. */
    private val replies = HashMap<String, SecureResponse>()
    private val sent = ArrayList<String>()

    /** The approval ticket of each open of the request channel that sent no call. */
    private val opened = ArrayList<String?>()
    private val managerState = MutableStateFlow(SecureChannelSnapshot())
    private val agents = MutableStateFlow(listOf(agent(online = true)))

    @Before
    fun setUp() {
        val context: Context = RuntimeEnvironment.getApplication()
        context.deleteSharedPreferences(PREFS)
        val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        store = SecureChannelAccountStore { prefs }
    }

    private fun TestScope.orders(
        pinned: Set<String> = emptySet(),
        ticket: String? = null,
        nowMs: () -> Long = { NOW },
    ): SecureOrders {
        val channels = mockk<SecureRequestChannels>()
        coEvery { channels.execute(AGENT, any(), any(), any(), any()) } answers {
            val requestId = arg<String?>(4).orEmpty()
            sent += requestId
            replies[requestId] ?: SecureResponse(answers[requestId] ?: 503, null, fromAgent = true)
        }
        coEvery { channels.open(AGENT, any(), any()) } answers {
            opened += thirdArg<SecureConnectionParams>().approvalTicket
            SecureResponse.detail(503, "Agent is offline")
        }
        val dialer = mockk<SecureDialer>()
        every { dialer.paramsFor(AGENT, Purpose.REQUESTS, any()) } returns SecureConnectionParams(
            purpose = Purpose.REQUESTS,
            agentId = AGENT,
            sessionId = "",
            deviceKey = X25519KeyPair.generate(),
            agentKey = ByteArray(32),
            hello = DeviceHello("Pixel 9"),
            deviceId = DEVICE_ID,
            approvalTicket = ticket,
        )
        val agentRepository = mockk<AgentRepository>()
        every { agentRepository.observeAgents() } returns agents
        coEvery { agentRepository.getMobileTokensForAgent(AGENT, any(), any()) } returns
            MobileTokenResponse(access_token = "agent-token", refresh_token = "refresh-token")
        var next = 0
        return SecureOrders(
            channels = channels,
            dialer = dialer,
            manager = mockk {
                every { pinnedAgentIds() } returns pinned
                every { snapshot } returns managerState
            },
            agentRepository = agentRepository,
            deviceIdentityStore = mockk(relaxed = true),
            store = store,
            currentUserId = { USER },
            scope = backgroundScope,
            relayUrl = "https://relay.test",
            nowMs = nowMs,
            randomBytes = { size -> ByteArray(size) { (++next).toByte() } },
            io = StandardTestDispatcher(testScheduler),
        )
    }

    private fun entry(requestId: String, agentId: String = AGENT) = QueuedOrder(
        agent_id = agentId,
        path = SecureOrderPaths.DEVICES,
        body = buildJsonObject { put("device_key", "ab".repeat(32)) },
        request_id = requestId,
        created_at = NOW,
    )

    private fun queued(): List<String> = store.orders(USER).map { it.request_id }

    @Test
    fun drain_dropsAnOrderAfter2xx400403404Or409_andKeepsItAfterAnyOtherAnswer() = runTest {
        val orders = orders()
        for (status in ENDS + KEEPS) {
            store.saveOrders(USER, listOf(entry("r-1")))
            answers["r-1"] = status

            orders.drain(AGENT)

            assertEquals("$status", if (status in ENDS) emptyList() else listOf("r-1"), queued())
        }
    }

    @Test
    fun drain_sendsTheOrdersOfOneAgentInOrder_andStopsAtTheFirstThatStays() = runTest {
        val orders = orders()
        store.saveOrders(USER, listOf(entry("r-1"), entry("r-2"), entry("r-3"), entry("r-4", OTHER_AGENT)))
        answers["r-1"] = 409
        answers["r-2"] = 503

        orders.drain(AGENT)
        val afterFirstRun = queued()
        answers["r-2"] = 201
        answers["r-3"] = 201
        orders.drain(AGENT)

        assertEquals(listOf("r-2", "r-3", "r-4"), afterFirstRun)
        assertEquals(listOf("r-1", "r-2", "r-2", "r-3"), sent)
        assertEquals(listOf("r-4"), queued())
    }

    @Test
    fun drain_keepsAnOrderAfterA403ThatThisAppMade_andDropsItAfterA403FromTheAgent() = runTest {
        val orders = orders()
        store.saveOrders(USER, listOf(entry("r-1").copy(path = SecureOrderPaths.REMOVE)))

        // What the request channel answers itself when the relay closes with 4003.
        replies["r-1"] = SecureResponse.detail(403, "Token not valid for this agent")
        orders.drain(AGENT)
        val afterTheClose = queued()
        replies["r-1"] = SecureResponse(
            403,
            buildJsonObject { put("detail", "browsers_cannot_approve") },
            fromAgent = true,
        )
        orders.drain(AGENT)

        assertEquals(listOf("r-1"), afterTheClose)
        assertEquals(listOf("r-1", "r-1"), sent)
        assertEquals(emptyList<String>(), queued())
    }

    @OptIn(ExperimentalCoroutinesApi::class)
    @Test
    fun drain_triesAnAgentThatStaysOnlineAgainAfter30Seconds_withoutANewAgentList() = runTest {
        val orders = orders()
        store.saveOrders(USER, listOf(entry("r-1")))
        answers["r-1"] = 503

        orders.drain(AGENT)
        advanceTimeBy(RETRY_MS - 1)
        runCurrent()
        val beforeTheRetry = sent.toList()
        answers["r-1"] = 201
        advanceTimeBy(1)
        runCurrent()

        assertEquals(listOf("r-1"), beforeTheRetry)
        assertEquals(listOf("r-1", "r-1"), sent)
        assertEquals(emptyList<String>(), queued())
    }

    @OptIn(ExperimentalCoroutinesApi::class)
    @Test
    fun drain_opensTheRequestChannelForAHeldTicket_withNoOrderInTheQueue_andAgainAfter30SecondsWhileTheTicketWaits() = runTest {
        val orders = orders(ticket = TICKET)

        orders.drain(AGENT)
        val withNoTicket = opened.toList()
        managerState.value = SecureChannelSnapshot(approvalTickets = mapOf(AGENT to "Pixel 8"))
        orders.drain(AGENT)
        val afterThePass = opened.toList()
        advanceTimeBy(RETRY_MS)
        runCurrent()
        val afterTheRetry = opened.toList()
        // The agent answered the ticket: the manager holds none.
        managerState.value = SecureChannelSnapshot()
        advanceTimeBy(2 * RETRY_MS)
        runCurrent()

        assertEquals(emptyList<String?>(), withNoTicket)
        assertEquals(listOf<String?>(TICKET), afterThePass)
        assertEquals(listOf<String?>(TICKET, TICKET), afterTheRetry)
        assertEquals(listOf<String?>(TICKET, TICKET), opened)
        assertEquals(emptyList<String>(), sent)
    }

    @OptIn(ExperimentalCoroutinesApi::class)
    @Test
    fun waitingOrders_dropsAnEntryWhenItGrowsTooOld_alsoWhenTheQueueAndTheAgentListStayTheSame() = runTest {
        val orders = orders(nowMs = { NOW + testScheduler.currentTime })
        store.saveOrders(
            USER,
            listOf(entry("r-old").copy(created_at = NOW - SecureOrders.MAX_ORDER_AGE_MS + 10_000), entry("r-new")),
        )
        val shown = ArrayList<List<String>>()
        backgroundScope.launch { orders.waitingOrders().collect { list -> shown += list.map { it.requestId } } }

        runCurrent()
        advanceTimeBy(10_000)
        runCurrent()
        val beforeTheLimit = shown.last()
        advanceTimeBy(1)
        runCurrent()

        assertEquals(listOf("r-old", "r-new"), beforeTheLimit)
        assertEquals(listOf("r-new"), shown.last())
    }

    @Test
    fun sendOrQueue_keepsAnOrderForAnOfflineAgent_butNoNewOneInAFullQueue() = runTest {
        agents.value = listOf(agent(online = false))
        val orders = orders()
        val body = buildJsonObject { put("device_id", DEVICE_ID) }

        val waiting = orders.sendOrQueue(AGENT, SecureOrderPaths.REMOVE, body)
        val full = List(SecureOrders.MAX_QUEUED_ORDERS) { entry("old-$it") }
        store.saveOrders(USER, full)
        val refused = orders.sendOrQueue(AGENT, SecureOrderPaths.REMOVE, body)

        assertEquals(OrderResult.Queued, waiting)
        assertEquals(SecureOrders.QUEUE_FULL_DETAIL, (refused as OrderResult.NotSent).detail)
        assertEquals(full.map { it.request_id }, queued())
        assertEquals(emptyList<String>(), sent)
    }

    @Test
    fun sendOrQueue_sendsAndKeepsNoOrderForAnAgentThatTakesNone_butKeepsOneForAnAgentNotInTheList() = runTest {
        agents.value = listOf(agent(online = true).copy(supports_device_orders = false))
        val orders = orders()
        val body = buildJsonObject { put("device_id", DEVICE_ID) }

        val outdated = orders.sendOrQueue(AGENT, SecureOrderPaths.REMOVE, body)
        val unlisted = orders.sendOrQueue(OTHER_AGENT, SecureOrderPaths.REMOVE, body)

        assertEquals(OrderResult.UpdateComputer, outdated)
        assertEquals(OrderResult.Queued, unlisted)
        assertEquals(emptyList<String>(), sent)
        assertEquals(listOf(OTHER_AGENT), store.orders(USER).map { it.agent_id })
    }

    @Test
    fun removeFromAgents_reportsAComputerWithNoPinAsNotRemoved_alsoWhenNoOrderGoesOut() = runTest {
        agents.value = listOf(
            agent(online = true).copy(agent_protocol_version = SECURE_CHANNEL_MIN_AGENT_PROTOCOL),
            agent(online = true).copy(agent_id = OTHER_AGENT, agent_protocol_version = SECURE_CHANNEL_MIN_AGENT_PROTOCOL),
            agent(online = true).copy(agent_id = "agent-3", agent_protocol_version = SECURE_CHANNEL_MIN_AGENT_PROTOCOL - 1),
        )
        answers[FIRST_REQUEST_ID] = 200

        val withOnePin = orders(pinned = setOf(AGENT)).removeFromAgents(DEVICE_ID, NOW / 1000L).await()
        val withNoPin = orders().removeFromAgents(DEVICE_ID, NOW / 1000L).await()

        assertEquals(
            listOf(AGENT to RemovalStatus.SENT, OTHER_AGENT to RemovalStatus.NO_KEY),
            withOnePin.map { it.agentId to it.status },
        )
        assertEquals(DeviceApprovalCopy.REMOVAL_TITLE_PARTIAL, removalTitle(withOnePin))
        assertEquals(
            listOf(AGENT to RemovalStatus.NO_KEY, OTHER_AGENT to RemovalStatus.NO_KEY),
            withNoPin.map { it.agentId to it.status },
        )
        assertEquals(listOf(FIRST_REQUEST_ID), sent)
    }

    private companion object {
        const val USER = "user-1"
        const val FIRST_REQUEST_ID = "0102030405060708090a0b0c0d0e0f10"
        const val AGENT = "agent-1"
        const val OTHER_AGENT = "agent-2"
        const val DEVICE_ID = "0f8fad5b-d9cb-469f-a165-70867728950e"
        const val NOW = 1_700_000_000_000L
        const val PREFS = "secure-orders-test"
        const val RETRY_MS = 30_000L
        const val TICKET = "dGlja2V0LTE"
        val ENDS = listOf(200, 201, 400, 403, 404, 409)
        val KEEPS = listOf(401, 405, 408, 422, 429, 500, 503, 504)

        fun agent(online: Boolean) =
            AgentSummaryResponse(
                agent_id = AGENT,
                name = "Mac",
                online = online,
                created_at = "2026-12-01T00:00:00Z",
                supports_device_orders = true,
            )
    }
}
