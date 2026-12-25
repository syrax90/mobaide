package com.mobaide.app.ui.settings

import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.network.dto.AgentSettingsResponse
import com.mobaide.app.data.network.dto.ContinueInterruptedChatsStatus
import com.mobaide.app.data.network.dto.KeepAwakeStatus
import com.mobaide.app.data.repository.AgentSettingsRepository
import com.mobaide.app.testing.MainDispatcherRule
import io.mockk.coEvery
import io.mockk.every
import io.mockk.mockk
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import java.io.IOException

/**
 * The "Continue interrupted chats" switch of [ContinueChatsViewModel]: shown only
 * for an agent that has it and has sent its value, and a save that fails goes back
 * to the value of the agent.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class ContinueChatsViewModelTest {

    @get:Rule
    val mainDispatcherRule = MainDispatcherRule()

    private val settings = MutableStateFlow<AgentSettingsResponse?>(null)
    private val repository = mockk<AgentSettingsRepository>().also { every { it.settings } returns settings }

    private fun settings(continueChats: ContinueInterruptedChatsStatus?) = AgentSettingsResponse(
        keep_awake = KeepAwakeStatus(enabled = false, state = KeepAwakeStatus.STATE_OFF),
        continue_interrupted_chats = continueChats,
    )

    private fun TestScope.viewModel(): ContinueChatsViewModel {
        val tokenStore = mockk<TokenStore> { every { getAgentId() } returns "a1b2c3d4e5f6" }
        val vm = ContinueChatsViewModel(repository, tokenStore)
        backgroundScope.launch { vm.uiState.collect { } }
        return vm
    }

    @Test
    fun switch_showsOnlyWhenTheAgentHasIt_andHasSentItsValue() = runTest {
        // capabilities.agent_settings.continue_interrupted_chats (null: the probe failed), the settings -> shown
        val cases: List<Triple<Boolean?, AgentSettingsResponse?, Boolean>> = listOf(
            Triple(true, settings(ContinueInterruptedChatsStatus(enabled = false)), true),
            Triple(true, settings(continueChats = null), false),
            Triple(true, null, false),
            Triple(false, settings(ContinueInterruptedChatsStatus(enabled = true)), false),
            Triple(null, settings(ContinueInterruptedChatsStatus(enabled = true)), false),
        )

        for ((capability, value, visible) in cases) {
            if (capability == null) {
                coEvery { repository.continueInterruptedChatsSupported() } throws IOException("offline")
            } else {
                coEvery { repository.continueInterruptedChatsSupported() } returns capability
            }
            settings.value = value
            val vm = viewModel()
            runCurrent()
            assertEquals("$capability $value", visible, vm.uiState.value.visible)
        }
    }

    @Test
    fun aFailedSave_goesBackToTheValueOfTheAgent() = runTest {
        coEvery { repository.continueInterruptedChatsSupported() } returns true
        settings.value = settings(ContinueInterruptedChatsStatus(enabled = false))
        val answer = CompletableDeferred<AgentSettingsResponse>()
        coEvery { repository.setContinueInterruptedChats(true) } coAnswers { answer.await() }
        val vm = viewModel()
        runCurrent()

        vm.setEnabled(true)
        runCurrent()
        assertEquals(true, vm.uiState.value.saving)

        answer.completeExceptionally(IOException("offline"))
        runCurrent()
        assertNull(vm.uiState.value.saving)
        assertFalse(vm.uiState.value.enabled)
        assertTrue(vm.uiState.value.saveFailed)
    }
}
