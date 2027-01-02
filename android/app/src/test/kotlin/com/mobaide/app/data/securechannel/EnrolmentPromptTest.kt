package com.mobaide.app.data.securechannel

import android.content.Context
import app.cash.turbine.test
import com.mobaide.app.data.network.dto.AgentSummaryResponse
import com.mobaide.app.data.repository.AgentRepository
import io.mockk.every
import io.mockk.mockk
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

/**
 * The computers that the prompt "Encrypt this device" names. The asked set is
 * real (plain prefs under Robolectric); the keys and the agent list are set
 * flows.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class EnrolmentPromptTest {

    private lateinit var store: SecureChannelAccountStore
    private val managerState = MutableStateFlow(SecureChannelSnapshot(ready = true))
    private val agents = MutableStateFlow(emptyList<AgentSummaryResponse>())

    @Before
    fun setUp() {
        val context: Context = RuntimeEnvironment.getApplication()
        context.deleteSharedPreferences(PREFS)
        val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        store = SecureChannelAccountStore { prefs }
    }

    private fun TestScope.prompt(): EnrolmentPrompt {
        val agentRepository = mockk<AgentRepository>()
        every { agentRepository.observeAgents() } returns agents
        return EnrolmentPrompt(
            manager = mockk { every { snapshot } returns managerState },
            agentRepository = agentRepository,
            store = store,
            currentUserId = { USER },
            io = StandardTestDispatcher(testScheduler),
        )
    }

    @Test
    fun onlyAComputerThatThisDeviceHasNoAccessTo_isNamed_onceItsVersionIsKnown() = runTest {
        managerState.value = SecureChannelSnapshot(
            ready = true,
            pins = mapOf(PINNED_AGENT to "aaaa bbbb"),
            otherAccount = setOf(OTHER_ACCOUNT_AGENT),
            approvalPending = mapOf(APPROVED_AGENT to "Pixel 8"),
        )
        agents.value = listOf(
            agent(AGENT),
            agent(OFFLINE_AGENT, online = false),
            // Listed before its tunnel reported a version.
            agent(UNKNOWN_VERSION_AGENT, protocolVersion = null),
            // Too old for the secure channel: no way in works there.
            agent(OLD_AGENT, protocolVersion = SECURE_CHANNEL_MIN_AGENT_PROTOCOL - 1),
            agent(PINNED_AGENT),
            agent(OTHER_ACCOUNT_AGENT),
            agent(APPROVED_AGENT),
        )

        prompt().candidates.test {
            assertEquals(listOf(AGENT, OFFLINE_AGENT), awaitItem().map { it.agentId })

            agents.value = agents.value.map {
                if (it.agent_id == UNKNOWN_VERSION_AGENT) it.copy(agent_protocol_version = 9) else it
            }
            assertEquals(listOf(AGENT, OFFLINE_AGENT, UNKNOWN_VERSION_AGENT), awaitItem().map { it.agentId })
            cancelAndIgnoreRemainingEvents()
        }
    }

    private companion object {
        const val PREFS = "enrolment-prompt-test"
        const val USER = "user-1"
        const val AGENT = "agent-1"
        const val UNKNOWN_VERSION_AGENT = "agent-2"
        const val OFFLINE_AGENT = "agent-3"
        const val PINNED_AGENT = "agent-4"
        const val OTHER_ACCOUNT_AGENT = "agent-5"
        const val OLD_AGENT = "agent-6"
        const val APPROVED_AGENT = "agent-7"

        fun agent(
            agentId: String,
            online: Boolean = true,
            protocolVersion: Int? = SECURE_CHANNEL_MIN_AGENT_PROTOCOL,
        ) = AgentSummaryResponse(
            agent_id = agentId,
            name = "Mac",
            online = online,
            created_at = "2026-12-01T00:00:00Z",
            agent_protocol_version = protocolVersion,
        )
    }
}
