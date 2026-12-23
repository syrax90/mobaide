package com.mobaide.app.data.repository

import com.mobaide.app.data.auth.SessionManager
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.auth.UserIdentityStore
import com.mobaide.app.data.events.AgentEvent
import com.mobaide.app.data.events.AgentEventBus
import com.mobaide.app.data.network.CentralApi
import com.mobaide.app.data.network.RestApi
import com.mobaide.app.data.network.dto.CustomAgentTypeDto
import com.mobaide.app.data.network.dto.CustomAgentTypesResponse
import com.mobaide.app.data.network.dto.UpdateCustomAgentTypeRequest
import io.mockk.Runs
import io.mockk.coEvery
import io.mockk.coVerify
import io.mockk.every
import io.mockk.just
import io.mockk.mockk
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * [ComputerCustomTypesRepository] reads and changes the custom agent types on
 * the connected computer. The account list of the relay is never asked: its
 * client is a mock with no answer.
 */
class ComputerCustomTypesRepositoryTest {

    private val restApi = mockk<RestApi>()
    private val tokenStore = mockk<TokenStore>()
    private val cache = CustomAgentTypesRepository(mockk<CentralApi>(), mockk<UserIdentityStore>())
    private val repo: ComputerCustomTypesRepository

    init {
        every { tokenStore.getAgentId() } returns "agent-1"
        repo = ComputerCustomTypesRepository(
            restApi = restApi,
            customTypes = cache,
            tokenStore = tokenStore,
            eventBus = mockk<AgentEventBus> { every { events } returns MutableSharedFlow<AgentEvent>() },
            sessionManager = mockk<SessionManager> {
                every { authState } returns MutableStateFlow(SessionManager.AuthState.FullyConnected)
            },
        )
    }

    private fun type(id: String, name: String = "Agent $id", command: String = "run-$id") = CustomAgentTypeDto(
        id = id,
        name = name,
        command = command,
        created_at = "2026-07-28T12:00:00Z",
        updated_at = "2026-07-28T12:00:00Z",
    )

    private fun shown() = cache.observeTypes().value.map { it.id to it.name }

    @Test
    fun theTypes_areReadAndChangedOnTheComputer() = runTest {
        coEvery { restApi.listCustomAgentTypes() } returns CustomAgentTypesResponse(listOf(type("t-1", "Old"), type("t-2")))
        repo.applyCapability(local = true)

        repo.refresh()
        assertEquals(listOf("t-1" to "Old", "t-2" to "Agent t-2"), shown())

        coEvery { restApi.createCustomAgentType("Aider", "aider") } returns type("t-3", "Aider")
        repo.create("Aider", "aider")
        assertEquals(listOf("t-1" to "Old", "t-2" to "Agent t-2", "t-3" to "Aider"), shown())

        // Both fields go every time: `{}` is a 422 on the computer.
        val body = UpdateCustomAgentTypeRequest(name = "New", command = "new-cmd")
        coEvery { restApi.updateCustomAgentType("t-1", body) } returns type("t-1", "New", "new-cmd")
        repo.update("t-1", "New", "new-cmd")
        assertEquals(listOf("t-1" to "New", "t-2" to "Agent t-2", "t-3" to "Aider"), shown())

        coEvery { restApi.deleteCustomAgentType("t-2") } just Runs
        repo.delete("t-2")
        assertEquals(listOf("t-1" to "New", "t-3" to "Aider"), shown())
        coVerify(exactly = 1) { restApi.deleteCustomAgentType("t-2") }
    }

    @Test
    fun anAnswerOfAComputerThatIsNoLongerConnected_isDropped() = runTest {
        repo.applyCapability(local = true)
        coEvery { restApi.listCustomAgentTypes() } answers {
            // The user switched to another computer while the read was out.
            every { tokenStore.getAgentId() } returns "agent-2"
            CustomAgentTypesResponse(listOf(type("t-stale")))
        }

        repo.refresh()

        assertTrue(shown().isEmpty())
    }
}
