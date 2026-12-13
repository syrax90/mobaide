package com.mobaide.app.data.securechannel

import android.content.Context
import com.mobaide.app.data.network.dto.AgentSummaryResponse
import com.mobaide.app.data.repository.AgentRepository
import io.mockk.every
import io.mockk.mockk
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.first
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
 * The computers that the prompt "Encrypt this device" names, and which of them
 * refuse this device. The asked set is real (plain prefs under Robolectric);
 * the keys and the agent list are set flows.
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
    fun aComputerWithNoPin_isStrict_whenItsListEntrySaysStrictMode_beforeTheKeysHaveTheHint() = runTest {
        managerState.value = SecureChannelSnapshot(
            ready = true,
            pins = mapOf(PINNED_AGENT to "aaaa bbbb"),
            otherAccount = setOf(OTHER_ACCOUNT_AGENT),
        )
        agents.value = listOf(
            agent(AGENT, strictMode = true),
            // Listed before its tunnel reported a version.
            agent(UNKNOWN_VERSION_AGENT, strictMode = true, protocolVersion = null),
            agent(PLAINTEXT_AGENT, strictMode = false),
            agent(PINNED_AGENT, strictMode = true),
            agent(OTHER_ACCOUNT_AGENT, strictMode = true),
        )

        assertEquals(
            listOf(
                PromptComputer(AGENT, "Mac", strict = true),
                PromptComputer(UNKNOWN_VERSION_AGENT, "Mac", strict = true),
                PromptComputer(PLAINTEXT_AGENT, "Mac", strict = false),
            ),
            prompt().candidates.first(),
        )
    }

    private companion object {
        const val PREFS = "enrolment-prompt-test"
        const val USER = "user-1"
        const val AGENT = "agent-1"
        const val UNKNOWN_VERSION_AGENT = "agent-2"
        const val PLAINTEXT_AGENT = "agent-3"
        const val PINNED_AGENT = "agent-4"
        const val OTHER_ACCOUNT_AGENT = "agent-5"

        fun agent(
            agentId: String,
            strictMode: Boolean,
            protocolVersion: Int? = SECURE_CHANNEL_MIN_AGENT_PROTOCOL,
        ) = AgentSummaryResponse(
            agent_id = agentId,
            name = "Mac",
            online = true,
            created_at = "2026-12-01T00:00:00Z",
            strict_mode = strictMode,
            agent_protocol_version = protocolVersion,
        )
    }
}
