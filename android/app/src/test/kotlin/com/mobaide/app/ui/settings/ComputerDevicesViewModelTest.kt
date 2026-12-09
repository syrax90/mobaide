package com.mobaide.app.ui.settings

import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.network.dto.AgentSummaryResponse
import com.mobaide.app.data.network.dto.DeviceResponse
import com.mobaide.app.data.network.dto.SecureDeviceListResponse
import com.mobaide.app.data.network.dto.SecureDeviceRecord
import com.mobaide.app.data.repository.AgentRepository
import com.mobaide.app.data.repository.DeviceRepository
import com.mobaide.app.data.securechannel.SecureChannelManager
import com.mobaide.app.data.securechannel.SecureChannelSnapshot
import com.mobaide.app.data.securechannel.SecureDeviceListState
import com.mobaide.app.data.securechannel.SecureDeviceRepository
import com.mobaide.app.testing.MainDispatcherRule
import com.mobaide.app.ui.securechannel.DeviceApprovalCopy
import io.mockk.coEvery
import io.mockk.coVerify
import io.mockk.every
import io.mockk.mockk
import java.io.IOException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test

/**
 * The strict mode switch of [ComputerDevicesViewModel]: on only after a question
 * that names the refused account devices, off at once; it reverts when the
 * order fails.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class ComputerDevicesViewModelTest {

    @get:Rule
    val mainDispatcherRule = MainDispatcherRule()

    private val deviceLists = MutableStateFlow<Map<String, SecureDeviceListState>>(emptyMap())
    private val repository = mockk<SecureDeviceRepository>(relaxed = true)
    private val deviceRepository = mockk<DeviceRepository>()
    private val messages = ArrayList<String>()

    private fun showList(strict: Boolean) {
        deviceLists.value = mapOf(
            AGENT to SecureDeviceListState.Loaded(
                SecureDeviceListResponse(
                    devices = listOf(SecureDeviceRecord(device_key = "a".repeat(64), name = "Pixel", device_id = PHONE)),
                    strict_mode = strict,
                    this_device = "a".repeat(64),
                ),
            ),
        )
    }

    private fun TestScope.viewModel(): ComputerDevicesViewModel {
        every { repository.lists } returns deviceLists
        val manager = mockk<SecureChannelManager>(relaxed = true) {
            every { snapshot } returns MutableStateFlow(SecureChannelSnapshot(ready = true, pins = mapOf(AGENT to "aaaa bbbb")))
        }
        val agents = mockk<AgentRepository>(relaxed = true) {
            every { observeAgents() } returns MutableStateFlow(
                listOf(AgentSummaryResponse(agent_id = AGENT, name = "Work Mac", online = true, created_at = "2026-12-01T10:00:00Z")),
            )
        }
        val tokenStore = mockk<TokenStore>(relaxed = true) { every { getAgentId() } returns AGENT }
        val vm = ComputerDevicesViewModel(repository, manager, agents, tokenStore, deviceRepository)
        backgroundScope.launch { vm.uiState.collect { } }
        backgroundScope.launch { vm.messages.collect { messages += it } }
        return vm
    }

    private fun ComputerDevicesViewModel.strictSwitch(): Boolean? =
        (uiState.value.content as ComputerDevicesContent.Loaded).strictMode

    @Test
    fun turningStrictModeOff_showsAtOnce_andShowsTheComputersValueAgainWhenTheOrderFails() = runTest {
        showList(strict = true)
        val answer = CompletableDeferred<String?>()
        coEvery { repository.setStrictMode(AGENT, false) } coAnswers { answer.await() }
        val vm = viewModel()
        advanceUntilIdle()

        vm.setStrictMode(false)
        runCurrent()
        assertEquals(false, vm.strictSwitch())
        assertTrue(vm.uiState.value.busy)

        answer.complete(SecureDeviceRepository.CHANGE_FAILED)
        advanceUntilIdle()

        assertEquals(true, vm.strictSwitch())
        assertEquals(listOf(SecureDeviceRepository.CHANGE_FAILED), messages)
        assertNull(vm.uiState.value.strictConfirm)
    }

    @Test
    fun turningStrictModeOn_asksFirst_namingTheAccountDevicesThatAreNotOnTheList() = runTest {
        showList(strict = false)
        coEvery { deviceRepository.listDevices() } returns listOf(
            DeviceResponse(device_id = PHONE.uppercase(), name = "Pixel", created_at = "2026-12-01T10:00:00Z"),
            DeviceResponse(device_id = "9b2d7c41-0000-4000-8000-000000000001", name = "iPad", created_at = "2026-12-01T10:00:00Z"),
            DeviceResponse(device_id = "5c6e1f20-0000-4000-8000-000000000002", name = null, created_at = "2026-12-01T10:00:00Z"),
            // A blank ID matches no record: it is left out, not listed.
            DeviceResponse(device_id = " ", name = "Ghost", created_at = "2026-12-01T10:00:00Z"),
        )
        coEvery { repository.setStrictMode(AGENT, true) } coAnswers {
            showList(strict = true)
            null
        }
        val vm = viewModel()
        advanceUntilIdle()

        vm.setStrictMode(true)
        advanceUntilIdle()

        assertEquals(
            StrictModeConfirm.Ready(listOf("iPad", DeviceApprovalCopy.UNNAMED_DEVICE)),
            vm.uiState.value.strictConfirm,
        )
        assertEquals(false, vm.strictSwitch())
        coVerify(exactly = 0) { repository.setStrictMode(any(), any()) }

        vm.confirmStrictMode()
        advanceUntilIdle()

        assertEquals(true, vm.strictSwitch())
        assertNull(vm.uiState.value.strictConfirm)
        assertEquals(emptyList<String>(), messages)
    }

    @Test
    fun anAccountListThatCannotBeRead_stillAsks_andADismissSendsNothing() = runTest {
        showList(strict = false)
        coEvery { deviceRepository.listDevices() } throws IOException("offline")
        val vm = viewModel()
        advanceUntilIdle()

        vm.setStrictMode(true)
        advanceUntilIdle()
        assertEquals(StrictModeConfirm.Ready(null), vm.uiState.value.strictConfirm)

        vm.dismissStrictMode()
        advanceUntilIdle()

        assertNull(vm.uiState.value.strictConfirm)
        assertEquals(false, vm.strictSwitch())
        coVerify(exactly = 0) { repository.setStrictMode(any(), any()) }
    }

    private companion object {
        const val AGENT = "agent-1"
        const val PHONE = "0f8fad5b-d9cb-469f-a165-70867728950e"
    }
}
