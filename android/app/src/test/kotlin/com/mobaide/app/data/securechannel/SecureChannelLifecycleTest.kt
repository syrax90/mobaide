package com.mobaide.app.data.securechannel

import app.cash.turbine.test
import com.mobaide.app.data.auth.SessionManager
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.network.dto.AgentSummaryResponse
import com.mobaide.app.data.repository.AgentRepository
import io.mockk.every
import io.mockk.mockk
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * [SecureChannelLifecycle.connectedAgentBlock] replaces the "Reconnecting…"
 * screens of the connected computer, so it must agree with the notice that the
 * agent list shows for the same computer.
 */
class SecureChannelLifecycleTest {

    private fun agent(online: Boolean) = AgentSummaryResponse(
        agent_id = AGENT,
        name = "dev box",
        online = online,
        created_at = "2026-12-01T10:00:00Z",
    )

    private fun TestScope.lifecycle(
        snapshot: MutableStateFlow<SecureChannelSnapshot>,
        agents: MutableStateFlow<List<AgentSummaryResponse>>,
    ): SecureChannelLifecycle {
        val manager = mockk<SecureChannelManager>()
        every { manager.snapshot } returns snapshot
        val sessionManager = mockk<SessionManager>()
        every { sessionManager.authState } returns
            MutableStateFlow<SessionManager.AuthState>(SessionManager.AuthState.FullyConnected)
        val tokenStore = mockk<TokenStore>()
        every { tokenStore.getAgentId() } returns AGENT
        val agentRepository = mockk<AgentRepository>()
        every { agentRepository.observeAgents() } returns agents
        return SecureChannelLifecycle(
            sessionManager,
            tokenStore,
            manager,
            mockk(relaxed = true),
            agentRepository,
            StandardTestDispatcher(testScheduler),
        )
    }

    @Test
    fun aDeviceWithNoPin_blocksTheConnectedComputer_onlineAndOffline_untilThePinArrives() = runTest {
        // The key store is not read yet: no screen may claim that this device has no access.
        val snapshot = MutableStateFlow(SecureChannelSnapshot())
        val agents = MutableStateFlow(listOf(agent(online = true)))

        lifecycle(snapshot, agents).connectedAgentBlock.distinctUntilChanged().test {
            assertNull(awaitItem())

            snapshot.value = SecureChannelSnapshot(ready = true)
            assertEquals(AgentSecurityState.NotEnrolled, awaitItem())
            agents.value = listOf(agent(online = false))
            expectNoEvents()

            snapshot.value = SecureChannelSnapshot(ready = true, pins = mapOf(AGENT to FINGERPRINT))
            assertNull(awaitItem())
            cancelAndIgnoreRemainingEvents()
        }
    }

    @Test
    fun aComputerFromBeforeTheSecureChannel_needsAnUpdate_andAnUnknownVersionDoesNot() = runTest {
        val agents = MutableStateFlow(listOf(agent(online = true).copy(agent_protocol_version = 7)))

        lifecycle(MutableStateFlow(SecureChannelSnapshot(ready = true)), agents).connectedAgentBlock.test {
            assertEquals(AgentSecurityState.UpdateComputer, awaitItem())

            agents.value = listOf(agent(online = true).copy(agent_protocol_version = null))
            assertEquals(AgentSecurityState.NotEnrolled, awaitItem())
            cancelAndIgnoreRemainingEvents()
        }
    }

    @Test
    fun aComputerWhoseKeyChanged_blocksOnlyWhileItIsOnline() = runTest {
        val snapshot = MutableStateFlow(
            SecureChannelSnapshot(ready = true, pins = mapOf(AGENT to FINGERPRINT), keyChanged = setOf(AGENT)),
        )
        // Not loaded yet: an unknown computer counts as online.
        val agents = MutableStateFlow(emptyList<AgentSummaryResponse>())

        lifecycle(snapshot, agents).connectedAgentBlock.test {
            assertEquals(AgentSecurityState.KeyChanged(FINGERPRINT), awaitItem())

            // An offline computer proves nothing about its key: the screens
            // show it as offline, not as a blank page with no notice.
            agents.value = listOf(agent(online = false))
            assertNull(awaitItem())

            agents.value = listOf(agent(online = true))
            assertEquals(AgentSecurityState.KeyChanged(FINGERPRINT), awaitItem())
            cancelAndIgnoreRemainingEvents()
        }
    }

    private companion object {
        const val AGENT = "agent-1"
        const val FINGERPRINT = "aaaa bbbb"
    }
}
