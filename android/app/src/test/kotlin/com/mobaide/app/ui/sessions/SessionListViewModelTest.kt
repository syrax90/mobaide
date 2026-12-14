package com.mobaide.app.ui.sessions

import app.cash.turbine.test
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.events.AgentEventBus
import com.mobaide.app.data.local.PreferencesStore
import com.mobaide.app.data.local.SessionsPanelFolds
import com.mobaide.app.data.network.ApiException
import com.mobaide.app.data.network.dto.AutoScanInstanceDto
import com.mobaide.app.data.network.dto.AutoScanListResponse
import com.mobaide.app.data.network.dto.CustomAgentTypeDto
import com.mobaide.app.data.network.dto.ForceUpdateResponse
import com.mobaide.app.data.network.dto.SessionResponse
import com.mobaide.app.data.network.dto.WorkspaceInfo
import com.mobaide.app.data.repository.AgentUpdateRepository
import com.mobaide.app.data.repository.AgentVersionMonitor
import com.mobaide.app.data.repository.AutoResumeClaim
import com.mobaide.app.data.repository.AutoScanRepository
import com.mobaide.app.data.repository.autoScanNotRunningMessage
import com.mobaide.app.data.repository.CustomAgentTypesRepository
import com.mobaide.app.data.repository.SessionRepository
import com.mobaide.app.data.repository.WorkspacesRepository
import com.mobaide.app.data.review.ReviewPromptCoordinator
import com.mobaide.app.data.review.ReviewPromptState
import com.mobaide.app.notifications.ForegroundSessionTracker
import com.mobaide.app.testing.MainDispatcherRule
import com.mobaide.app.ui.sessions.panel.REORDER_FAILED
import com.mobaide.app.ui.sessions.panel.WorkspaceOrderSaves
import io.mockk.Runs
import io.mockk.coEvery
import io.mockk.coVerify
import io.mockk.every
import io.mockk.just
import io.mockk.mockk
import io.mockk.verify
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test

/**
 * Unit tests for [SessionListViewModel] — exercises auto-resume matching
 * (last-session id + running/starting state filter via [PreferencesStore]),
 * [AgentEventBus.connection]-driven `isReconnecting` state, the
 * `deleteSession` / `stopAutoScan` error-emission paths, and the
 * `observeSessionList` / `observeList` pass-through to the UI state.
 *
 * Dependencies exposing flows are stubbed with real [MutableStateFlow]
 * instances so that the ViewModel's `init { }` collectors attach and react to
 * emissions. [MainDispatcherRule] installs a `StandardTestDispatcher` as the
 * Main replacement so that the four `viewModelScope.launch { }` blocks are
 * deterministic under `runTest { advanceUntilIdle() }`.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class SessionListViewModelTest {

    @get:Rule
    val mainDispatcherRule = MainDispatcherRule()

    // ---- Helpers ------------------------------------------------------------

    private fun session(
        id: String,
        state: String = "running",
    ): SessionResponse = SessionResponse(
        session_id = id,
        state = state,
        created_at = "2026-04-11T00:00:00Z",
    )

    private class Fixture(
        val sessionRepo: SessionRepository,
        val autoScanRepo: AutoScanRepository,
        val prefs: PreferencesStore,
        val bus: AgentEventBus,
        val versionMonitor: AgentVersionMonitor,
        val updateRepo: AgentUpdateRepository,
        val sessionsFlow: MutableStateFlow<List<SessionResponse>>,
        val scanListFlow: MutableStateFlow<AutoScanListResponse>,
        val connectionFlow: MutableStateFlow<AgentEventBus.ConnState>,
        val outdatedFlow: MutableStateFlow<AgentVersionMonitor.Outdated?>,
        val customTypesRepo: CustomAgentTypesRepository,
        val customTypesFlow: MutableStateFlow<List<CustomAgentTypeDto>>,
        val syncedFlow: MutableStateFlow<Boolean>,
        val endedNotices: MutableSharedFlow<String>,
        val workspacesRepo: WorkspacesRepository,
        val workspacesFlow: MutableStateFlow<List<WorkspaceInfo>>,
    )

    /**
     * Builds all mocks and returns a [Fixture] WITHOUT constructing the
     * ViewModel — the caller decides when to instantiate it (so that
     * `preferencesStore.getLastUsedSessionId()` stubbing can happen first).
     */
    private fun newFixture(
        initialSessions: List<SessionResponse> = emptyList(),
        initialScanList: AutoScanListResponse = AutoScanListResponse(
            scans = emptyList(),
            capacity = 0,
            max_scans = 5,
            available_workspaces = emptyList(),
        ),
        initialConnection: AgentEventBus.ConnState = AgentEventBus.ConnState.Disconnected,
        initialSynced: Boolean = true,
    ): Fixture {
        val sessionRepo = mockk<SessionRepository>(relaxed = true)
        val autoScanRepo = mockk<AutoScanRepository>(relaxed = true)
        val prefs = mockk<PreferencesStore>(relaxed = true)
        val bus = mockk<AgentEventBus>(relaxed = true)
        val versionMonitor = mockk<AgentVersionMonitor>(relaxed = true)
        val updateRepo = mockk<AgentUpdateRepository>(relaxed = true)

        val sessionsFlow = MutableStateFlow(initialSessions)
        val scanListFlow = MutableStateFlow(initialScanList)
        val connectionFlow = MutableStateFlow(initialConnection)
        val outdatedFlow = MutableStateFlow<AgentVersionMonitor.Outdated?>(null)

        val syncedFlow = MutableStateFlow(initialSynced)
        val endedNotices = MutableSharedFlow<String>(extraBufferCapacity = 1)

        every { sessionRepo.observeSessionList() } returns sessionsFlow
        every { sessionRepo.observeSessionsSynced() } returns syncedFlow
        every { sessionRepo.endedSessionNotices } returns endedNotices
        every { autoScanRepo.observeList() } returns scanListFlow
        every { bus.connection } returns connectionFlow
        every { bus.start() } just Runs
        every { bus.forceReconnect() } just Runs
        every { versionMonitor.outdated } returns outdatedFlow
        coEvery { versionMonitor.probe() } returns true
        coEvery { autoScanRepo.refresh() } returns initialScanList
        // Safe default — individual tests may re-stub with a real id.
        coEvery { prefs.getLastUsedSessionId() } returns null
        coEvery { prefs.setLastUsedSessionId(any()) } just Runs

        // Real flow rather than the relaxed mock's inert stand-in, so the
        // init collector attaches. Seeded "already dismissed" to keep the
        // one-time notice out of the tests that are about something else.

        val customTypesFlow = MutableStateFlow<List<CustomAgentTypeDto>>(emptyList())
        val customTypesRepo = mockk<CustomAgentTypesRepository>()
        every { customTypesRepo.observeTypes() } returns customTypesFlow
        coEvery { customTypesRepo.refreshTypes() } just Runs

        val workspacesRepo = mockk<WorkspacesRepository>(relaxed = true)
        val workspacesFlow = MutableStateFlow<List<WorkspaceInfo>>(emptyList())
        every { workspacesRepo.observeWorkspaces() } returns workspacesFlow

        return Fixture(
            sessionRepo, autoScanRepo, prefs, bus, versionMonitor, updateRepo,
            sessionsFlow, scanListFlow, connectionFlow, outdatedFlow,
            customTypesRepo, customTypesFlow, syncedFlow, endedNotices,
            workspacesRepo, workspacesFlow,
        )
    }

    private fun Fixture.buildVm(
        reviewPromptCoordinator: ReviewPromptCoordinator = mockk(relaxed = true),
        autoResumeClaim: AutoResumeClaim = AutoResumeClaim(),
    ): SessionListViewModel {
        val tokenStore = mockk<TokenStore>().also { every { it.getAgentId() } returns CONNECTED_AGENT }
        return SessionListViewModel(
            sessionRepo, autoScanRepo, prefs, bus, versionMonitor, updateRepo,
            customTypesRepo, reviewPromptCoordinator, workspacesRepo,
            mockk<SessionsPanelFolds>().also { every { it.collapsed } returns MutableStateFlow(emptyList()) },
            WorkspaceOrderSaves(workspacesRepo, mockk(relaxed = true), tokenStore),
            autoResumeClaim,
            tokenStore,
        )
    }

    /**
     * A real review coordinator over [Fixture.prefs] holding one healthy,
     * clean visit, so whether the outing was spoiled shows as the good-session
     * count once the list settles. First launch, so it never requests.
     */
    private class ReviewOuting(prefs: PreferencesStore) {
        var goodSessions = 0
        val coordinator = ReviewPromptCoordinator(prefs, ForegroundSessionTracker())

        init {
            coEvery { prefs.incrementReviewGoodSessions() } answers {
                goodSessions += 1
                ReviewPromptState(launchCount = 1, goodSessions = goodSessions, lastRequestedAtMs = null)
            }
            coordinator.recordTerminalVisit(healthyMs = 60_000, endedCleanly = true)
        }
    }

    // ---- init() side-effects -----------------------------------------------

    @Test
    fun init_startsEventBus_andSeedsAutoScanList() = runTest {
        val fx = newFixture()
        val vm = fx.buildVm()
        advanceUntilIdle()

        verify(exactly = 1) { fx.bus.start() }
        coVerify(exactly = 1) { fx.autoScanRepo.refresh() }
        assertEquals(emptyList<SessionResponse>(), vm.uiState.value.sessions)
        assertEquals(emptyList<AutoScanInstanceDto>(), vm.uiState.value.activeScans)
        assertFalse(vm.uiState.value.isReconnecting)
        assertNull(vm.uiState.value.error)
    }

    @Test
    fun init_whenAutoScanRefreshThrows_doesNotCrash_andLeavesStateEmpty() = runTest {
        val fx = newFixture()
        coEvery { fx.autoScanRepo.refresh() } throws RuntimeException("no autoscan")
        val vm = fx.buildVm()
        advanceUntilIdle()

        // Ignored exception path — UI state is still the default empty.
        assertEquals(emptyList<AutoScanInstanceDto>(), vm.uiState.value.activeScans)
        assertNull(vm.uiState.value.error)
    }

    // ---- Auto-resume: PreferencesStore + state filter ----------------------

    @Test
    fun maybeAutoResume_emitsLastSessionId_whenStateIsRunning() = runTest {
        val fx = newFixture()
        coEvery { fx.prefs.getLastUsedSessionId() } returns "s-running"
        val vm = fx.buildVm()

        vm.autoResumeSessionId.test {
            fx.sessionsFlow.value = listOf(
                session("s-exited", state = "exited"),
                session("s-running", state = "running"),
            )
            advanceUntilIdle()

            assertEquals("s-running", awaitItem())
            cancelAndIgnoreRemainingEvents()
        }
        coVerify(exactly = 0) { fx.prefs.setLastUsedSessionId(null) }
    }

    @Test
    fun maybeAutoResume_isSkipped_forTheAgentASwitchOpenedAScreenOn_andOnlyForIt() = runTest {
        for ((claimedAgent, resumes) in listOf("other-agent" to true, CONNECTED_AGENT to false)) {
            val fx = newFixture()
            coEvery { fx.prefs.getLastUsedSessionId() } returns "s-running"
            val vm = fx.buildVm(autoResumeClaim = AutoResumeClaim().apply { claim(claimedAgent) })

            vm.autoResumeSessionId.test {
                fx.sessionsFlow.value = listOf(session("s-running"))
                advanceUntilIdle()

                // A session or the wizard opened over this list by a switch:
                // Back to the list must stay on it.
                if (resumes) assertEquals(claimedAgent, "s-running", awaitItem()) else expectNoEvents()
                cancelAndIgnoreRemainingEvents()
            }
        }
    }

    @Test
    fun maybeAutoResume_clearsStoredId_whenSessionExists_butStateIsDead() = runTest {
        val fx = newFixture()
        coEvery { fx.prefs.getLastUsedSessionId() } returns "s-exited"
        val vm = fx.buildVm()

        // Collector attached before the sessions emission so we can prove
        // nothing is emitted on this path.
        vm.autoResumeSessionId.test {
            fx.sessionsFlow.value = listOf(session("s-exited", state = "exited"))
            advanceUntilIdle()

            // No emission because the session is not running/starting.
            expectNoEvents()
            cancelAndIgnoreRemainingEvents()
        }
        coVerify(exactly = 1) { fx.prefs.setLastUsedSessionId(null) }
    }

    @Test
    fun maybeAutoResume_noOp_whenLastSessionIdNotInCurrentList() = runTest {
        val fx = newFixture()
        coEvery { fx.prefs.getLastUsedSessionId() } returns "ghost"
        val vm = fx.buildVm()

        vm.autoResumeSessionId.test {
            fx.sessionsFlow.value = listOf(session("s1", state = "running"))
            advanceUntilIdle()

            expectNoEvents()
            cancelAndIgnoreRemainingEvents()
        }
        // No clear is called when the session isn't found at all — only when
        // it's found but in a non-resumable state.
        coVerify(exactly = 0) { fx.prefs.setLastUsedSessionId(null) }
    }

    @Test
    fun maybeAutoResume_runsAtMostOnce_acrossSubsequentEmissions() = runTest {
        val fx = newFixture()
        coEvery { fx.prefs.getLastUsedSessionId() } returns "s1"
        val vm = fx.buildVm()

        vm.autoResumeSessionId.test {
            fx.sessionsFlow.value = listOf(session("s1", state = "running"))
            advanceUntilIdle()
            assertEquals("s1", awaitItem())

            // Second list emission must NOT re-trigger auto-resume, even if
            // another matching session arrives.
            fx.sessionsFlow.value = listOf(
                session("s1", state = "running"),
                session("s2", state = "running"),
            )
            advanceUntilIdle()

            expectNoEvents()
            cancelAndIgnoreRemainingEvents()
        }
        // getLastUsedSessionId should have been consulted exactly once.
        coVerify(exactly = 1) { fx.prefs.getLastUsedSessionId() }
    }

    @Test
    fun maybeAutoResume_noOp_whenTheListIsNotAgentAuthoritative() = runTest {
        val fx = newFixture(initialSynced = false)
        coEvery { fx.prefs.getLastUsedSessionId() } returns "s1"
        val vm = fx.buildVm()

        vm.autoResumeSessionId.test {
            // A list left over from a dropped tunnel: the agent may have
            // restarted and lost s1, so "running" here proves nothing and
            // resuming into it is what opened a terminal on a dead id.
            fx.sessionsFlow.value = listOf(session("s1", state = "running"))
            advanceUntilIdle()

            expectNoEvents()
            cancelAndIgnoreRemainingEvents()
        }
        coVerify(exactly = 0) { fx.prefs.getLastUsedSessionId() }
    }

    @Test
    fun maybeAutoResume_isNotBurned_byAnUnsyncedList() = runTest {
        val fx = newFixture(initialSynced = false)
        coEvery { fx.prefs.getLastUsedSessionId() } returns "s1"
        val vm = fx.buildVm()

        vm.autoResumeSessionId.test {
            fx.sessionsFlow.value = listOf(session("s1", state = "running"))
            advanceUntilIdle()
            expectNoEvents()

            // The snapshot lands: this is the first list worth deciding on, so
            // the one auto-resume attempt must still be available.
            fx.syncedFlow.value = true
            advanceUntilIdle()

            assertEquals("s1", awaitItem())
            cancelAndIgnoreRemainingEvents()
        }
    }

    @Test
    fun endedSessionNotice_surfacesAsUiStateNotice() = runTest {
        val fx = newFixture()
        val vm = fx.buildVm()
        advanceUntilIdle()
        assertNull(vm.uiState.value.notice)

        fx.endedNotices.emit("s-gone")
        advanceUntilIdle()

        assertEquals("That session has ended.", vm.uiState.value.notice)
    }

    // ---- isReconnecting driven by AgentEventBus.connection ----------------

    @Test
    fun isReconnecting_isTrue_whenConnectionStateIsConnecting() = runTest {
        val fx = newFixture(initialConnection = AgentEventBus.ConnState.Disconnected)
        val vm = fx.buildVm()
        advanceUntilIdle()
        assertFalse(vm.uiState.value.isReconnecting)

        fx.connectionFlow.value = AgentEventBus.ConnState.Connecting
        advanceUntilIdle()

        assertTrue(vm.uiState.value.isReconnecting)

        fx.connectionFlow.value = AgentEventBus.ConnState.Connected
        advanceUntilIdle()

        assertFalse(vm.uiState.value.isReconnecting)
    }

    // ---- refresh() ----------------------------------------------------------

    @Test
    fun refresh_forcesBusReconnect_andRefreshesAutoScanList() = runTest {
        val fx = newFixture()
        val vm = fx.buildVm()
        advanceUntilIdle()
        // Initial refresh from init() consumed one call — reset expectations.
        coEvery { fx.autoScanRepo.refresh() } returns AutoScanListResponse(
            scans = emptyList(),
            capacity = 0,
            max_scans = 5,
            available_workspaces = emptyList(),
        )

        vm.refresh()
        advanceUntilIdle()

        verify(exactly = 1) { fx.bus.forceReconnect() }
        coVerify(atLeast = 2) { fx.autoScanRepo.refresh() }
    }

    // ---- deleteSession error path ------------------------------------------

    @Test
    fun deleteSession_onException_setsErrorWithMessage() = runTest {
        val fx = newFixture()
        val vm = fx.buildVm()
        advanceUntilIdle()
        coEvery { fx.sessionRepo.deleteSession("s1") } throws RuntimeException("boom")

        vm.deleteSession("s1")
        advanceUntilIdle()

        val err = vm.uiState.value.error
        assertNotNull(err)
        assertEquals("Failed to stop session: boom", err)
    }

    @Test
    fun deleteSession_404_isAlreadyStopped_noErrorAndTheReviewOutingStaysGood() = runTest {
        // Another client got there first: the session is gone, which is the
        // outcome the user asked for.
        val fx = newFixture()
        val review = ReviewOuting(fx.prefs)
        val vm = fx.buildVm(review.coordinator)
        advanceUntilIdle()
        coEvery { fx.sessionRepo.deleteSession("s1") } throws
            ApiException(404, """{"detail":"Session not found"}""")

        vm.deleteSession("s1")
        advanceUntilIdle()
        vm.onScreenResumed()
        advanceUntilIdle()

        assertNull(vm.uiState.value.error)
        assertEquals(1, review.goodSessions)
    }

    @Test
    fun deleteSession_otherHttpFailure_setsErrorAndSpoilsTheReviewOuting() = runTest {
        val fx = newFixture()
        val review = ReviewOuting(fx.prefs)
        val vm = fx.buildVm(review.coordinator)
        advanceUntilIdle()
        coEvery { fx.sessionRepo.deleteSession("s1") } throws
            ApiException(500, "internal server error")

        vm.deleteSession("s1")
        advanceUntilIdle()
        vm.onScreenResumed()
        advanceUntilIdle()

        assertEquals(
            "Failed to stop session: HTTP 500: internal server error",
            vm.uiState.value.error,
        )
        assertEquals(0, review.goodSessions)
    }

    @Test
    fun deleteSession_forceStop_reachesTheRepositoryAsForce() = runTest {
        val fx = newFixture()
        val vm = fx.buildVm()
        advanceUntilIdle()

        vm.deleteSession("s1", force = true)
        advanceUntilIdle()

        coVerify(exactly = 1) { fx.sessionRepo.deleteSession("s1", true) }
        coVerify(exactly = 0) { fx.sessionRepo.deleteSession("s1", false) }
    }

    // ---- stopAutoScan error path -------------------------------------------

    @Test
    fun stopAutoScan_onException_setsErrorWithMessage() = runTest {
        val fx = newFixture()
        val vm = fx.buildVm()
        advanceUntilIdle()
        coEvery { fx.autoScanRepo.stopScan("p1") } throws RuntimeException("network")

        vm.stopAutoScan("p1")
        advanceUntilIdle()

        assertEquals("Failed to stop scan: network", vm.uiState.value.error)
    }

    @Test
    fun stopAutoScan_404_saysTheScanIsNoLongerRunning() = runTest {
        val fx = newFixture()
        val vm = fx.buildVm()
        advanceUntilIdle()
        coEvery { fx.autoScanRepo.stopScan("p1") } throws
            ApiException(404, """{"detail":"No auto scan running for p1"}""")

        vm.stopAutoScan("p1")
        advanceUntilIdle()

        assertEquals(autoScanNotRunningMessage("stop"), vm.uiState.value.error)
    }

    @Test
    fun stopAutoScan_otherHttpFailure_keepsTheFailedToStopPrefix() = runTest {
        val fx = newFixture()
        val vm = fx.buildVm()
        advanceUntilIdle()
        coEvery { fx.autoScanRepo.stopScan("p1") } throws
            ApiException(500, "internal server error")

        vm.stopAutoScan("p1")
        advanceUntilIdle()

        assertEquals(
            "Failed to stop scan: HTTP 500: internal server error",
            vm.uiState.value.error,
        )
    }

    @Test
    fun forceUpdateNow_signatureFailed_spoilsTheReviewOuting() = runTest {
        val fx = newFixture()
        val review = ReviewOuting(fx.prefs)
        val vm = fx.buildVm(review.coordinator)
        advanceUntilIdle()
        coEvery { fx.updateRepo.forceUpdateNow() } returns
            Result.success(ForceUpdateResponse(outcome = "signature_failed"))

        vm.forceUpdateNow()
        advanceUntilIdle()
        vm.onScreenResumed()
        advanceUntilIdle()

        assertEquals("Update rejected: signature verification failed.", vm.uiState.value.error)
        assertEquals(0, review.goodSessions)
    }

    @Test
    fun forceUpdateNow_staged_isNotAnError_forTheReviewOuting() = runTest {
        // `error` also carries this success text, which is why the VM, not
        // the screen's error effect, decides what spoils the outing.
        val fx = newFixture()
        val review = ReviewOuting(fx.prefs)
        val vm = fx.buildVm(review.coordinator)
        advanceUntilIdle()
        coEvery { fx.updateRepo.forceUpdateNow() } returns
            Result.success(ForceUpdateResponse(outcome = "staged"))

        vm.forceUpdateNow()
        advanceUntilIdle()
        vm.onScreenResumed()
        advanceUntilIdle()

        assertEquals("Update staged — agent restarting…", vm.uiState.value.error)
        assertEquals(1, review.goodSessions)
    }

    // ---- customTypeNames map (kind-label fallback) --------------------------

    @Test
    fun customTypeNames_keysFullWireKindToName_andTracksRepositoryFlow() = runTest {
        // The map is the live-registry fallback for custom sessions whose wire
        // kind_label snapshot is absent — keyed by the FULL wire kind
        // ("custom_<id>"), not the bare id.
        val fx = newFixture()
        val vm = fx.buildVm()
        advanceUntilIdle()

        assertEquals(emptyMap<String, String>(), vm.uiState.value.customTypeNames)

        fx.customTypesFlow.value = listOf(
            CustomAgentTypeDto(
                id = "ab12cd34ef56",
                name = "Aider",
                command = "aider",
                created_at = "2026-07-28T12:00:00Z",
                updated_at = "2026-07-28T12:00:00Z",
            ),
        )
        advanceUntilIdle()

        assertEquals(
            mapOf("custom_ab12cd34ef56" to "Aider"),
            vm.uiState.value.customTypeNames,
        )

        fx.customTypesFlow.value = emptyList()
        advanceUntilIdle()

        assertEquals(emptyMap<String, String>(), vm.uiState.value.customTypeNames)
    }


    // ---- Workspace order (the tree on the Sessions screen) -----------------

    private fun inWorkspace(id: String, workspace: String) = SessionResponse(
        session_id = id,
        state = "running",
        created_at = "2026-04-11T00:00:00Z",
        workspace_name = workspace,
    )

    private fun workspaces(vararg names: String) =
        names.mapIndexed { index, name -> WorkspaceInfo(name = name, path = "/w/$name", order = index) }

    private fun SessionListViewModel.shownWorkspaces() = uiState.value.groups.mapNotNull { it.workspace }

    @Test
    fun reorderWorkspaces_savesTheWholeList_withTheIdleWorkspacesInTheirPlaces() = runTest {
        // b, c and d hold sessions; a and e sit under "Other workspaces".
        val fx = newFixture(
            initialSessions = listOf(inWorkspace("s1", "b"), inWorkspace("s2", "c"), inWorkspace("s3", "d")),
        )
        fx.workspacesFlow.value = workspaces("a", "b", "c", "d", "e")
        val gate = CompletableDeferred<Unit>()
        val sent = mutableListOf<List<String>>()
        coEvery { fx.workspacesRepo.reorderWorkspaces(any()) } coAnswers {
            val names = firstArg<List<String>>()
            sent += names
            gate.await()
            // The repository writes the agent's answer into its list.
            workspaces(*names.toTypedArray()).also { fx.workspacesFlow.value = it }
        }
        val vm = fx.buildVm()
        advanceUntilIdle()
        assertEquals(listOf("b", "c", "d"), vm.uiState.value.reorderSection?.entries?.map { it.key })

        vm.reorderWorkspaces(listOf("d", "b", "c"))
        advanceUntilIdle()

        assertEquals(listOf(listOf("a", "d", "b", "c", "e")), sent)
        // Shown at once, while the agent has not answered.
        assertEquals(listOf("a", "d", "b", "c", "e"), vm.shownWorkspaces())

        gate.complete(Unit)
        advanceUntilIdle()
        assertEquals(listOf("a", "d", "b", "c", "e"), vm.shownWorkspaces())
        assertNull(vm.uiState.value.error)
    }

    @Test
    fun reorderWorkspaces_failure_putsTheRowsBack_andSaysSo() = runTest {
        val fx = newFixture(initialSessions = listOf(inWorkspace("s1", "a"), inWorkspace("s2", "b")))
        fx.workspacesFlow.value = workspaces("a", "b", "c")
        coEvery { fx.workspacesRepo.reorderWorkspaces(any()) } throws ApiException(503, "agent offline")
        val vm = fx.buildVm()
        advanceUntilIdle()

        vm.reorderWorkspaces(listOf("b", "a"))
        advanceUntilIdle()

        coVerify(exactly = 1) { fx.workspacesRepo.reorderWorkspaces(listOf("b", "a", "c")) }
        assertEquals(REORDER_FAILED, vm.uiState.value.error)
        assertEquals(listOf("a", "b", "c"), vm.shownWorkspaces())
    }

    private companion object {
        const val CONNECTED_AGENT = "agent-1"
    }
}
