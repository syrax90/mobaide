package com.mobaide.app.data.securechannel

import app.cash.turbine.test
import com.mobaide.app.data.auth.SessionManager
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.network.dto.AgentSummaryResponse
import com.mobaide.app.data.repository.AgentRepository
import io.mockk.every
import io.mockk.mockk
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.test.StandardTestDispatcher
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

    @Test
    fun aComputerWhoseKeyChanged_blocksOnlyWhileItIsOnline() = runTest {
        val manager = mockk<SecureChannelManager>()
        every { manager.snapshot } returns MutableStateFlow(
            SecureChannelSnapshot(ready = true, pins = mapOf(AGENT to FINGERPRINT), keyChanged = setOf(AGENT)),
        )
        val sessionManager = mockk<SessionManager>()
        every { sessionManager.authState } returns
            MutableStateFlow<SessionManager.AuthState>(SessionManager.AuthState.FullyConnected)
        val tokenStore = mockk<TokenStore>()
        every { tokenStore.getAgentId() } returns AGENT
        // Not loaded yet: an unknown computer counts as online.
        val agents = MutableStateFlow(emptyList<AgentSummaryResponse>())
        val agentRepository = mockk<AgentRepository>()
        every { agentRepository.observeAgents() } returns agents
        val lifecycle = SecureChannelLifecycle(
            sessionManager,
            tokenStore,
            manager,
            mockk(relaxed = true),
            agentRepository,
            StandardTestDispatcher(testScheduler),
        )

        lifecycle.connectedAgentBlock.test {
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
