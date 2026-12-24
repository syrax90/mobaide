package com.mobaide.app.ui.settings

import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.network.dto.AgentSettingsResponse
import com.mobaide.app.data.network.dto.KeepAwakeStatus
import com.mobaide.app.data.network.dto.PreviewsSettings
import com.mobaide.app.data.repository.AgentRepository
import com.mobaide.app.data.repository.AgentSettingsRepository
import com.mobaide.app.testing.MainDispatcherRule
import io.mockk.coEvery
import io.mockk.every
import io.mockk.mockk
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import java.io.IOException

/**
 * The "Allow previews" switch of [PreviewsSettingViewModel]: shown only for an
 * agent that has it and has sent its value; a failed save says so and frees the box.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class PreviewsSettingViewModelTest {

    @get:Rule
    val mainDispatcherRule = MainDispatcherRule()

    private val settings = MutableStateFlow<AgentSettingsResponse?>(null)
    private val repository = mockk<AgentSettingsRepository>().also { every { it.settings } returns settings }

    private fun settings(previews: PreviewsSettings?) = AgentSettingsResponse(
        keep_awake = KeepAwakeStatus(enabled = false, state = KeepAwakeStatus.STATE_OFF),
        previews = previews,
    )

    private fun TestScope.viewModel(): PreviewsSettingViewModel {
        val agentRepository = mockk<AgentRepository> { every { observeAgents() } returns MutableStateFlow(emptyList()) }
        val tokenStore = mockk<TokenStore> { every { getAgentId() } returns "a1b2c3d4e5f6" }
        val vm = PreviewsSettingViewModel(repository, agentRepository, tokenStore)
        backgroundScope.launch { vm.uiState.collect { } }
        return vm
    }

    @Test
    fun switch_showsOnlyWhenTheAgentHasIt_andHasSentItsValue() = runTest {
        // capabilities.agent_settings.previews (null: the probe failed), the settings -> shown
        val cases: List<Triple<Boolean?, AgentSettingsResponse?, Boolean>> = listOf(
            Triple(true, settings(PreviewsSettings(allowed = false)), true),
            Triple(true, settings(previews = null), false),
            Triple(true, null, false),
            Triple(false, settings(PreviewsSettings(allowed = true)), false),
            Triple(null, settings(PreviewsSettings(allowed = true)), false),
        )

        for ((capability, value, visible) in cases) {
            if (capability == null) {
                coEvery { repository.previewsSettingSupported() } throws IOException("offline")
            } else {
                coEvery { repository.previewsSettingSupported() } returns capability
            }
            settings.value = value
            val vm = viewModel()
            runCurrent()
            assertEquals("$capability $value", visible, vm.uiState.value.visible)
        }
    }

    @Test
    fun aFailedSave_saysSo_andShowsTheAgentsValueAgain() = runTest {
        coEvery { repository.previewsSettingSupported() } returns true
        coEvery { repository.setPreviewsAllowed(false) } throws IOException("offline")
        settings.value = settings(PreviewsSettings(allowed = true))
        val vm = viewModel()
        runCurrent()

        vm.setAllowed(false)
        runCurrent()

        val state = vm.uiState.value
        assertTrue(state.saveFailed)
        assertNull(state.saving)
        assertTrue(state.allowed)
    }
}
