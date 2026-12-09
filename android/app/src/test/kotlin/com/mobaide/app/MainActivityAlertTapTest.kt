package com.mobaide.app

import android.content.Intent
import android.os.Looper
import com.mobaide.app.data.auth.SessionManager
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.network.dto.AgentSummaryResponse
import com.mobaide.app.data.repository.AgentRepository
import com.mobaide.app.data.repository.AgentSwitchCoordinator
import com.mobaide.app.data.repository.SwitchDestination
import io.mockk.coEvery
import io.mockk.every
import io.mockk.mockk
import io.mockk.verify
import kotlinx.coroutines.flow.MutableStateFlow
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.shadows.ShadowSystemClock
import java.io.IOException
import java.time.Duration

/**
 * A tap on another computer's alert, delivered through `onNewIntent` while
 * "agent-a" is connected. The activity is never created: `onCreate` would
 * inject the real app graph, so the collaborators the tap reads are set by
 * hand. The cached list still names "agent-b" in every test, as it does after
 * that computer is removed from another device.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class MainActivityAlertTapTest {

    private val agents = MutableStateFlow(listOf(computer("agent-a", "Work Mac"), computer("agent-b", "Studio Mac")))
    private val agentRepository = mockk<AgentRepository>()
    private val coordinator = mockk<AgentSwitchCoordinator>(relaxed = true)
    private val switching = MutableStateFlow<String?>(null)
    private var connected = "agent-a"

    private fun computer(id: String, name: String, online: Boolean = true) =
        AgentSummaryResponse(agent_id = id, name = name, online = online, created_at = "t")

    /**
     * The server's list: what the next refresh puts in the cache. [whileLoading]
     * is what happens in the app before that slow refresh returns.
     */
    private fun serverLists(vararg computers: AgentSummaryResponse, whileLoading: () -> Unit = {}) {
        coEvery { agentRepository.refreshAgents() } answers {
            whileLoading()
            agents.value = computers.toList()
        }
    }

    private fun tapAlert(agentId: String, sessionId: String): MainActivity {
        val controller = Robolectric.buildActivity(MainActivity::class.java)
        val tokenStore = mockk<TokenStore>()
        every { tokenStore.getAgentId() } answers { connected }
        val sessionManager = mockk<SessionManager>()
        every { sessionManager.isUserAuthenticated() } returns true
        controller.get().also {
            it.tokenStore = tokenStore
            it.sessionManager = sessionManager
            it.agentRepository = agentRepository
            it.agentSwitchCoordinator = coordinator
        }
        controller.newIntent(
            Intent()
                .putExtra(MainActivity.EXTRA_AGENT_ID, agentId)
                .putExtra(MainActivity.EXTRA_SESSION_ID, sessionId),
        )
        shadowOf(Looper.getMainLooper()).idle()
        return controller.get()
    }

    /** The session the activity hands to navigation: private, and nothing renders it here. */
    @Suppress("UNCHECKED_CAST")
    private fun MainActivity.deepLinkedSession(): String? =
        (MainActivity::class.java.getDeclaredField("deepLinkSessionId").apply { isAccessible = true }
            .get(this) as MutableStateFlow<String?>).value

    @Before
    fun setUp() {
        every { agentRepository.observeAgents() } returns agents
        every { coordinator.switchingAgentId } returns switching
    }

    @Test
    fun alertTap_onAComputerRemovedElsewhere_staysOnTheCurrentComputer() {
        serverLists(computer("agent-a", "Work Mac"))

        tapAlert("agent-b", "s-1")

        verify(exactly = 0) { coordinator.switchAndOpen(any(), any(), any()) }
    }

    @Test
    fun alertTap_whenTheComputerListCannotLoad_staysOnTheCurrentComputer() {
        coEvery { agentRepository.refreshAgents() } throws IOException("offline")

        tapAlert("agent-b", "s-1")

        verify(exactly = 0) { coordinator.switchAndOpen(any(), any(), any()) }
    }

    @Test
    fun alertTap_onAPairedComputer_switchesToItsFreshEntry_andOpensTheSession() {
        val fresh = computer("agent-b", "Studio Mac (renamed)", online = false)
        serverLists(computer("agent-a", "Work Mac"), fresh)

        tapAlert("agent-b", "s-1")

        verify(exactly = 1) { coordinator.switchAndOpen(fresh, SwitchDestination.Sessions, "s-1") }
    }

    @Test
    fun alertTap_whenTheUserPicksAnotherComputerWhileTheListLoads_staysOnTheirChoice() {
        serverLists(computer("agent-a", "Work Mac"), computer("agent-b", "Studio Mac")) { connected = "agent-c" }

        tapAlert("agent-b", "s-1")

        verify(exactly = 0) { coordinator.switchAndOpen(any(), any(), any()) }
    }

    @Test
    fun alertTap_whenASwitchStartsWhileTheListLoads_leavesThatSwitchAlone() {
        serverLists(computer("agent-a", "Work Mac"), computer("agent-b", "Studio Mac")) { switching.value = "agent-c" }

        tapAlert("agent-b", "s-1")

        verify(exactly = 0) { coordinator.switchAndOpen(any(), any(), any()) }
    }

    @Test
    fun alertTap_whenItsComputerIsConnectedOnceTheListLoads_opensTheSessionWithoutASwitch() {
        serverLists(computer("agent-a", "Work Mac"), computer("agent-b", "Studio Mac")) { connected = "agent-b" }

        val activity = tapAlert("agent-b", "s-1")

        verify(exactly = 0) { coordinator.switchAndOpen(any(), any(), any()) }
        assertEquals("s-1", activity.deepLinkedSession())
    }

    @Test
    fun alertTap_whenTheListLoadsAfterTheSwitchWindow_staysOnTheCurrentComputer() {
        serverLists(computer("agent-a", "Work Mac"), computer("agent-b", "Studio Mac")) {
            ShadowSystemClock.advanceBy(Duration.ofSeconds(6))
        }

        tapAlert("agent-b", "s-1")

        verify(exactly = 0) { coordinator.switchAndOpen(any(), any(), any()) }
    }
}
