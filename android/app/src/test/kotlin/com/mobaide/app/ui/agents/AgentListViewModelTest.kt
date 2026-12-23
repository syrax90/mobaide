package com.mobaide.app.ui.agents

import androidx.lifecycle.ViewModelStore
import app.cash.turbine.test
import com.mobaide.app.data.auth.ConnectionStore
import com.mobaide.app.data.auth.SessionManager
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.auth.DeviceIdentityStore
import com.mobaide.app.data.events.AgentEventBus
import com.mobaide.app.data.network.dto.AgentSummaryResponse
import com.mobaide.app.data.network.dto.MobileTokenResponse
import com.mobaide.app.data.repository.AgentRepository
import com.mobaide.app.data.repository.DeviceRepository
import com.mobaide.app.data.repository.AgentSwitchCoordinator
import com.mobaide.app.data.repository.AutoResumeClaim
import com.mobaide.app.data.repository.SwitchDestination
import com.mobaide.app.data.securechannel.SecureChannelEnrolment
import com.mobaide.app.data.securechannel.SecureChannelManager
import com.mobaide.app.data.securechannel.SecureChannelSnapshot
import com.mobaide.app.data.securechannel.SecureOrders
import com.mobaide.app.data.securechannel.SecureResponse
import com.mobaide.app.data.security.TrustKeyPinning
import com.mobaide.app.testing.MainDispatcherRule
import com.mobaide.app.ui.securechannel.SecureChannelCopy
import io.mockk.Runs
import io.mockk.coEvery
import io.mockk.coVerify
import io.mockk.coVerifyOrder
import io.mockk.every
import io.mockk.just
import io.mockk.mockk
import io.mockk.verify
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test

/**
 * Unit tests for [AgentListViewModel] -- exercises the init side-effects,
 * refresh, the removal of an agent (with the uninstall order first, when the
 * user asks for it), the auto-connect flow ([connectToAgent]), error
 * propagation, and the guard against concurrent connects.
 *
 * Dependencies exposing flows are stubbed with real [MutableStateFlow]
 * instances. [MainDispatcherRule] installs a `StandardTestDispatcher` as the
 * Main replacement so that `viewModelScope.launch { }` blocks are
 * deterministic under `runTest { advanceUntilIdle() }`.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class AgentListViewModelTest {

    @get:Rule
    val mainDispatcherRule = MainDispatcherRule()

    // ---- Helpers ---------------------------------------------------------------

    private fun agent(
        id: String,
        name: String = "agent-$id",
        online: Boolean = true,
        supportsUninstallOrder: Boolean = false,
    ): AgentSummaryResponse = AgentSummaryResponse(
        agent_id = id,
        name = name,
        online = online,
        created_at = "2026-04-16T12:00:00Z",
        last_seen_at = null,
        supports_uninstall_order = supportsUninstallOrder,
        agent_protocol_version = 9,
    )

    private class Fixture(
        val agentRepository: AgentRepository,
        val connectionStore: ConnectionStore,
        val tokenStore: TokenStore,
        val sessionManager: SessionManager,
        val agentEventBus: AgentEventBus,
        val deviceIdentityStore: DeviceIdentityStore,
        val trustKeyPinning: TrustKeyPinning,
        val agentsFlow: MutableStateFlow<List<AgentSummaryResponse>>,
        val coordinator: AgentSwitchCoordinator,
        val secureOrders: SecureOrders = mockk(),
    ) {
        // Real, and shared by the ViewModels of one fixture as the app shares its singleton.
        val removals = AgentRemovals(agentRepository, tokenStore, sessionManager, agentEventBus, secureOrders)
    }

    private fun newFixture(
        initialAgents: List<AgentSummaryResponse> = emptyList(),
        connectedAgentId: String? = null,
    ): Fixture {
        val agentRepository = mockk<AgentRepository>(relaxed = true)
        val connectionStore = mockk<ConnectionStore>(relaxed = true)
        val tokenStore = mockk<TokenStore>(relaxed = true)
        val sessionManager = mockk<SessionManager>(relaxed = true)
        val agentEventBus = mockk<AgentEventBus>(relaxed = true)
        val deviceIdentityStore = mockk<DeviceIdentityStore>(relaxed = true)
        val trustKeyPinning = mockk<TrustKeyPinning>(relaxed = true)

        val agentsFlow = MutableStateFlow(initialAgents)
        every { agentRepository.observeAgents() } returns agentsFlow
        var storedAgentId = connectedAgentId
        every { tokenStore.getAgentId() } answers { storedAgentId }
        every { agentEventBus.stop() } just Runs
        every { agentEventBus.start() } just Runs
        every { sessionManager.agentDisconnect() } answers { storedAgentId = null }
        every { sessionManager.tryMarkAgentConnected(any()) } answers { firstArg<() -> Unit>().invoke(); true }
        every { sessionManager.isUserAuthenticated() } returns true
        every { sessionManager.isLoggedIn() } returns (connectedAgentId != null)
        coEvery { agentRepository.refreshAgents() } just Runs
        coEvery { deviceIdentityStore.getOrCreateDeviceId() } returns TEST_DEVICE_ID
        every { deviceIdentityStore.getDeviceName() } returns TEST_DEVICE_NAME

        return Fixture(
            agentRepository, connectionStore, tokenStore,
            sessionManager, agentEventBus, deviceIdentityStore,
            trustKeyPinning, agentsFlow,
            AgentSwitchCoordinator(
                agentRepository, connectionStore, tokenStore,
                sessionManager, agentEventBus, deviceIdentityStore, AutoResumeClaim(),
            ),
        )
    }

    private fun Fixture.buildVm(): AgentListViewModel =
        AgentListViewModel(
            agentRepository, tokenStore, deviceIdentityStore,
            trustKeyPinning,
            coordinator,
            mockk<SecureChannelManager>(relaxed = true).also {
                every { it.snapshot } returns MutableStateFlow(
                    SecureChannelSnapshot(ready = true, pins = mapOf(PINNED to "aaaa bbbb")),
                )
            },
            mockk<SecureChannelEnrolment>(relaxed = true),
            mockk<DeviceRepository>(relaxed = true),
            removals,
        )

    companion object {
        /** The only agent that this device has a key for. */
        private const val PINNED = "a-1"
        private const val TEST_DEVICE_ID = "dev-uuid-vm"
        private const val TEST_DEVICE_NAME = "Test Device"
    }

    // ---- init() side-effects ---------------------------------------------------

    @Test
    fun init_callsRefreshAgents_andSeedsEmptyUiState() = runTest {
        val fx = newFixture()
        val vm = fx.buildVm()
        advanceUntilIdle()

        coVerify(atLeast = 1) { fx.agentRepository.refreshAgents() }
        assertTrue(vm.uiState.value.agents.isEmpty())
        assertFalse(vm.uiState.value.isLoading)
        assertNull(vm.uiState.value.error)
    }

    // ---- refresh() -------------------------------------------------------------

    @Test
    fun refresh_onException_setsErrorMessage() = runTest {
        val fx = newFixture()
        val vm = fx.buildVm()
        advanceUntilIdle()

        coEvery { fx.agentRepository.refreshAgents() } throws RuntimeException("network down")

        vm.refresh()
        advanceUntilIdle()

        assertEquals("network down", vm.uiState.value.error)
        assertFalse(vm.uiState.value.isLoading)
    }

    // ---- QR scan ---------------------------------------------------------------

    @Test
    fun onScanResult_clearsIsScannerLaunching_onSuccess() = runTest {
        val fx = newFixture()
        val vm = fx.buildVm()
        advanceUntilIdle()

        vm.onScanQrClicked()
        advanceUntilIdle()
        assertTrue(vm.uiState.value.isScannerLaunching)

        // Trigger a benign expired-payload result; the VM clears the flag on entry
        // before the expiry check, so the path used here doesn't matter.
        val expired = ParsedQrPairingPayload(
            version = "MOBA1",
            relayUrl = "https://relay.test",
            nonce = "nonce-x",
            trustKeyFp = "f".repeat(64),
            expUnix = 0L,
        )
        vm.onScanResult(Result.success(expired))
        advanceUntilIdle()

        assertFalse(vm.uiState.value.isScannerLaunching)
    }

    @Test
    fun onScanQrClicked_whileAlreadyLaunching_isDebounced() = runTest {
        val fx = newFixture()
        val vm = fx.buildVm()
        advanceUntilIdle()

        // Drain initial scan request emissions
        vm.scanRequests.test {
            vm.onScanQrClicked()
            assertEquals(Unit, awaitItem())

            // Second click while still launching -- must not emit again
            vm.onScanQrClicked()
            expectNoEvents()

            cancelAndIgnoreRemainingEvents()
        }
    }

    @Test
    fun onScanQrClicked_afterPreviousScanCompletes_emitsAgain() = runTest {
        // Re-arm semantics: once a scan resolves (success or failure), the
        // debounce guard releases and a subsequent click must produce a
        // fresh _scanRequests emission. Protects against a regression
        // where the flag is left set or the predicate references a stale
        // field.
        val fx = newFixture()
        val vm = fx.buildVm()
        advanceUntilIdle()

        vm.scanRequests.test {
            vm.onScanQrClicked()
            assertEquals(Unit, awaitItem())

            // First scan resolves (failure path keeps the qrPairing flow
            // out of trustKeyPinning, so no extra mocking is needed).
            vm.onScanResult(Result.failure(RuntimeException("user cancelled")))
            advanceUntilIdle()
            assertFalse(vm.uiState.value.isScannerLaunching)

            // Second click after resolution must re-emit
            vm.onScanQrClicked()
            assertEquals(Unit, awaitItem())
            assertTrue(vm.uiState.value.isScannerLaunching)

            cancelAndIgnoreRemainingEvents()
        }
    }

    // ---- Removal ---------------------------------------------------------------

    private fun Fixture.answerTheUninstallOrder(answer: suspend () -> SecureResponse) =
        coEvery { secureOrders.call(PINNED, "POST", "/api/secure/uninstall") } coAnswers { answer() }

    private fun fromAgent(status: Int, detail: String) =
        SecureResponse(status, buildJsonObject { put("detail", detail) }, fromAgent = true)

    /** The removal of the connected computer resets the back stack: this screen is gone. */
    private fun AgentListViewModel.leave() = ViewModelStore().also { it.put("agents", this) }.clear()

    private fun uninstalling() =
        SecureResponse(200, buildJsonObject { put("uninstalling", true) }, fromAgent = true)

    private val removable = agent(PINNED, name = "Laptop", supportsUninstallOrder = true)

    @Test
    fun confirmRemove_withUninstall_deletesTheAgent_onlyAfterTheComputerTookTheOrder() = runTest {
        val fx = newFixture(initialAgents = listOf(removable), connectedAgentId = PINNED)
        val order = CompletableDeferred<SecureResponse>()
        fx.answerTheUninstallOrder { order.await() }
        val vm = fx.buildVm()
        advanceUntilIdle()

        vm.messages.test {
            vm.askRemove(removable)
            runCurrent()
            assertTrue(vm.uiState.value.removal!!.canUninstall)
            vm.confirmRemove(uninstall = true)
            advanceUntilIdle()

            // The order is out: nothing is removed yet, and the question cannot be left or asked twice.
            vm.dismissRemove()
            vm.confirmRemove(uninstall = true)
            advanceUntilIdle()
            assertTrue(vm.uiState.value.removal!!.working)
            coVerify(exactly = 0) { fx.agentRepository.deleteAgent(any()) }
            verify(exactly = 0) { fx.sessionManager.agentDisconnect() }

            order.complete(uninstalling())
            advanceUntilIdle()

            coVerify(exactly = 1) { fx.secureOrders.call(PINNED, "POST", "/api/secure/uninstall") }
            coVerify(exactly = 1) { fx.agentRepository.deleteAgent(PINNED) }
            assertEquals("“Laptop” is uninstalling Mobaide.", awaitItem())
            expectNoEvents()
            cancelAndIgnoreRemainingEvents()
        }
        assertNull(vm.uiState.value.removal)
        assertNull(vm.uiState.value.error)
    }

    @Test
    fun confirmRemove_whenTheUninstallOrderFails_removesNothing_andSaysSo() = runTest {
        val fx = newFixture(initialAgents = listOf(removable), connectedAgentId = PINNED)
        val vm = fx.buildVm()
        advanceUntilIdle()
        val refused = "Mobaide was not uninstalled, and nothing was removed: “Laptop” is still in your account."
        val notConfirmed = "The computer did not confirm the uninstall, so “Laptop” is still in your account. " +
            "If it stays offline, remove it here."
        val answers = mapOf(
            fromAgent(404, "Not found") to "$refused ${SecureChannelCopy.APPROVAL_NEEDS_UPDATE}",
            fromAgent(409, "not_installed") to "$refused Mobaide runs there without an installation.",
            fromAgent(503, "The uninstaller did not start") to "$refused The uninstaller did not start.",
            // A code is not a text for the user.
            fromAgent(403, "browsers_cannot_uninstall") to "$refused The computer refused the order.",
            SecureResponse(500, null, fromAgent = true) to "$refused The computer refused the order.",
            // Accepted is not done.
            SecureResponse(202, null, fromAgent = true) to "$refused The computer refused the order.",
            // This app made these answers: the computer can have taken the order.
            SecureResponse.detail(503, "Agent is offline") to notConfirmed,
            SecureResponse.detail(504, "The computer did not answer.") to notConfirmed,
        )

        vm.messages.test {
            for ((answer, text) in answers) {
                fx.answerTheUninstallOrder { answer }
                vm.askRemove(removable)
                vm.confirmRemove(uninstall = true)
                advanceUntilIdle()

                val removal = vm.uiState.value.removal!!
                assertFalse(removal.working)
                assertEquals(text, removal.error)
            }
            expectNoEvents()
            cancelAndIgnoreRemainingEvents()
        }
        coVerify(exactly = 0) { fx.agentRepository.deleteAgent(any()) }
        verify(exactly = 0) { fx.sessionManager.agentDisconnect() }
        assertEquals(PINNED, vm.uiState.value.connectedAgentId)
    }

    @Test
    fun confirmRemove_whenOnlyTheAccountRemovalFails_saysThatTheAgentIsStillInTheAccount() = runTest {
        val fx = newFixture(initialAgents = listOf(removable))
        fx.answerTheUninstallOrder { uninstalling() }
        coEvery { fx.agentRepository.deleteAgent(PINNED) } throws RuntimeException("offline")
        val vm = fx.buildVm()
        advanceUntilIdle()

        vm.messages.test {
            vm.askRemove(removable)
            vm.confirmRemove(uninstall = true)
            advanceUntilIdle()

            expectNoEvents()
            cancelAndIgnoreRemainingEvents()
        }
        assertEquals(
            "“Laptop” is uninstalling Mobaide, but it is still in your account. Remove it again.",
            vm.uiState.value.error,
        )
        assertNull(vm.uiState.value.removal)
    }

    @Test
    fun theUninstallIsOffered_onlyForAnOnlineAgentThatTakesTheOrder_onADeviceWithItsKey() = runTest {
        val fx = newFixture()
        val vm = fx.buildVm()
        advanceUntilIdle()
        val notPinned = agent("a-2", supportsUninstallOrder = true)
        val offline = removable.copy(online = false)
        val tooOld = removable.copy(supports_uninstall_order = false)

        for (agent in listOf(notPinned, offline, tooOld)) {
            vm.askRemove(agent)
            runCurrent()
            assertFalse(vm.uiState.value.removal!!.canUninstall)

            // The strict mock of the orders fails on any call: only the account removal goes out.
            vm.confirmRemove(uninstall = true)
            advanceUntilIdle()
            assertNull(vm.uiState.value.removal)
        }
        coVerify(exactly = 1) { fx.agentRepository.deleteAgent("a-2") }
        coVerify(exactly = 2) { fx.agentRepository.deleteAgent(PINNED) }
        coVerify(exactly = 0) { fx.secureOrders.call(any(), any(), any(), any(), any()) }
    }

    @Test
    fun confirmRemove_withoutUninstall_sendsNoOrder_andPostsNoMessage() = runTest {
        val fx = newFixture(initialAgents = listOf(removable))
        val vm = fx.buildVm()
        advanceUntilIdle()

        vm.messages.test {
            vm.askRemove(removable)
            vm.confirmRemove(uninstall = false)
            advanceUntilIdle()

            expectNoEvents()
            cancelAndIgnoreRemainingEvents()
        }
        assertNull(vm.uiState.value.removal)
        coVerify(exactly = 1) { fx.agentRepository.deleteAgent(PINNED) }
        coVerify(exactly = 0) { fx.secureOrders.call(any(), any(), any(), any(), any()) }
    }

    @Test
    fun confirmRemove_onFailure_showsTheReason_andClosesTheQuestion() = runTest {
        val fx = newFixture()
        coEvery { fx.agentRepository.deleteAgent("a-2") } throws RuntimeException("forbidden")
        val vm = fx.buildVm()
        advanceUntilIdle()

        vm.askRemove(agent("a-2"))
        vm.confirmRemove(uninstall = false)
        advanceUntilIdle()

        assertEquals("forbidden", vm.uiState.value.error)
        assertNull(vm.uiState.value.removal)
    }

    @Test
    fun confirmRemove_ofConnectedAgent_disconnectsFirst() = runTest {
        val fx = newFixture(connectedAgentId = "a-1")
        val vm = fx.buildVm()
        advanceUntilIdle()

        vm.askRemove(agent("a-1"))
        vm.confirmRemove(uninstall = false)
        advanceUntilIdle()

        coVerifyOrder {
            fx.agentEventBus.stop()
            fx.sessionManager.agentDisconnect()
            fx.agentRepository.deleteAgent("a-1")
        }
        assertNull(vm.uiState.value.connectedAgentId)
    }

    @Test
    fun confirmRemove_ofDifferentAgent_doesNotDisconnect() = runTest {
        val fx = newFixture(connectedAgentId = "a-1")
        val vm = fx.buildVm()
        advanceUntilIdle()

        vm.askRemove(agent("a-2"))
        vm.confirmRemove(uninstall = false)
        advanceUntilIdle()

        coVerify(exactly = 1) { fx.agentRepository.deleteAgent("a-2") }
        verify(exactly = 0) { fx.agentEventBus.stop() }
        verify(exactly = 0) { fx.sessionManager.agentDisconnect() }
        assertEquals("a-1", vm.uiState.value.connectedAgentId)
    }

    @Test
    fun aRemovalThatOutlivesTheScreen_stillDeletesTheAgent_andTheNextScreenTellsTheResult() = runTest {
        val fx = newFixture(initialAgents = listOf(removable), connectedAgentId = PINNED)
        val order = CompletableDeferred<SecureResponse>()
        fx.answerTheUninstallOrder { order.await() }
        val first = fx.buildVm()
        advanceUntilIdle()
        first.askRemove(removable)
        first.confirmRemove(uninstall = true)
        advanceUntilIdle()

        first.leave()
        val next = fx.buildVm()
        advanceUntilIdle()
        assertTrue("the next screen shows the running removal", next.uiState.value.removal!!.working)

        next.messages.test {
            order.complete(uninstalling())
            advanceUntilIdle()

            coVerify(exactly = 1) { fx.agentRepository.deleteAgent(PINNED) }
            assertEquals("“Laptop” is uninstalling Mobaide.", awaitItem())
            cancelAndIgnoreRemainingEvents()
        }
        assertNull(next.uiState.value.removal)
        assertNull(next.uiState.value.connectedAgentId)
    }

    @Test
    fun aQuestionThatIsStillOpen_isNotAskedAgainOnTheNextScreen() = runTest {
        val fx = newFixture(initialAgents = listOf(removable))
        val first = fx.buildVm()
        advanceUntilIdle()
        first.askRemove(removable)

        first.leave()
        val next = fx.buildVm()
        advanceUntilIdle()

        assertNull(next.uiState.value.removal)
        coVerify(exactly = 0) { fx.agentRepository.deleteAgent(any()) }
    }

    /** The user signs out while the order is out, the computer answers [answer], and an account signs in. */
    private suspend fun TestScope.assertTheNextAccountIsToldNothing(answer: SecureResponse) {
        val fx = newFixture(initialAgents = listOf(removable), connectedAgentId = PINNED)
        val order = CompletableDeferred<SecureResponse>()
        fx.answerTheUninstallOrder { order.await() }
        val first = fx.buildVm()
        advanceUntilIdle()
        first.askRemove(removable)
        first.confirmRemove(uninstall = true)
        advanceUntilIdle()

        every { fx.sessionManager.isUserAuthenticated() } returns false
        first.leave()
        order.complete(answer)
        advanceUntilIdle()
        every { fx.sessionManager.isUserAuthenticated() } returns true
        val next = fx.buildVm()

        next.messages.test {
            advanceUntilIdle()
            expectNoEvents()
            cancelAndIgnoreRemainingEvents()
        }
        assertNull(next.uiState.value.error)
        assertNull(next.uiState.value.removal)
    }

    @Test
    fun aRemovalThatEndsAfterTheSignOut_tellsTheNextAccountNothing() = runTest {
        assertTheNextAccountIsToldNothing(uninstalling())
    }

    @Test
    fun aFailedOrderThatEndsAfterTheSignOut_showsTheNextAccountNoQuestion() = runTest {
        assertTheNextAccountIsToldNothing(SecureResponse.detail(503, "Agent is offline"))
    }

    // ---- connectToAgent --------------------------------------------------------

    @Test
    fun connectToAgent_happyPath_mintsTokensSavesCredentialsAndRequestsSessionsList() = runTest {
        val fx = newFixture()
        val vm = fx.buildVm()
        advanceUntilIdle()

        val tokens = MobileTokenResponse("access-tok", "refresh-tok", "bearer")
        // The mint suspends like the real network call, so the screen observes the in-flight state.
        coEvery { fx.agentRepository.getMobileTokensForAgent("a-1", TEST_DEVICE_ID, TEST_DEVICE_NAME) } coAnswers {
            delay(100)
            tokens
        }
        every { fx.connectionStore.listProfiles() } returns emptyList()

        vm.navigateToSessions.test {
            vm.connectToAgent(agent("a-1", name = "TestAgent"))
            runCurrent()
            assertTrue(vm.uiState.value.isConnecting)
            // saveRelayCredentials is mocked; the screen re-reads the stored id once the switch ends.
            every { fx.tokenStore.getAgentId() } returns "a-1"
            advanceUntilIdle()

            // Verify full orchestration chain
            verify(exactly = 1) {
                fx.tokenStore.saveRelayCredentials(
                    serverUrl = any(),
                    agentId = "a-1",
                    pairingId = "a-1",
                    deviceId = TEST_DEVICE_ID,
                    accessToken = "access-tok",
                    refreshToken = "refresh-tok",
                )
            }
            verify(exactly = 1) { fx.sessionManager.tryMarkAgentConnected(any()) }
            verify(exactly = 1) { fx.connectionStore.captureActiveProfile(fx.tokenStore, "Agent: TestAgent") }
            verify(exactly = 1) { fx.agentEventBus.start() }

            // Verify state updates
            assertEquals("a-1", vm.uiState.value.connectedAgentId)
            assertFalse(vm.uiState.value.isConnecting)

            // Navigation now goes through the coordinator's pending flag, not this screen's event.
            assertEquals(SwitchDestination.Sessions, fx.coordinator.pendingDestination.value)
            assertNull(fx.coordinator.switchingAgentId.value)
            expectNoEvents()
            cancelAndIgnoreRemainingEvents()
        }
    }

    @Test
    fun connectToAgent_whileAlreadyConnecting_isIgnored() = runTest {
        val fx = newFixture()
        val vm = fx.buildVm()
        advanceUntilIdle()

        // Simulate a slow connect by not resolving the coEvery
        coEvery { fx.agentRepository.getMobileTokensForAgent("a-1", TEST_DEVICE_ID, TEST_DEVICE_NAME) } coAnswers {
            delay(10_000)
            MobileTokenResponse("at", "rt", "bearer")
        }

        // First connect
        vm.connectToAgent(agent("a-1"))
        // Do not advanceUntilIdle -- let the first connect be "in progress"
        // The isConnecting flag should be set after the coroutine starts
        runCurrent()
        assertTrue(vm.uiState.value.isConnecting)
        assertEquals("a-1", fx.coordinator.switchingAgentId.value)

        // Second connect should be ignored
        vm.connectToAgent(agent("a-2"))
        runCurrent()
        assertEquals("a-1", fx.coordinator.switchingAgentId.value)

        // Only one call to getMobileTokensForAgent should be made
        coVerify(exactly = 1) { fx.agentRepository.getMobileTokensForAgent(any(), any(), any()) }
    }
}
