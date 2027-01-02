package com.mobaide.app.ui.sessions.panel

import app.cash.turbine.test
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.events.AgentChannelHold
import com.mobaide.app.data.events.AgentEventBus
import com.mobaide.app.data.events.OtherAgentChannels
import com.mobaide.app.data.events.OtherAgentState
import com.mobaide.app.data.local.SessionsPanelFolds
import com.mobaide.app.data.network.ApiException
import com.mobaide.app.data.network.dto.AgentSummaryResponse
import com.mobaide.app.data.network.dto.CustomAgentTypeDto
import com.mobaide.app.data.network.dto.SessionResponse
import com.mobaide.app.data.network.dto.WorkspaceInfo
import com.mobaide.app.data.repository.AgentRepository
import com.mobaide.app.data.repository.AgentSwitchCoordinator
import com.mobaide.app.data.repository.CustomAgentTypesRepository
import com.mobaide.app.data.repository.SessionRepository
import com.mobaide.app.data.repository.SwitchDestination
import com.mobaide.app.data.repository.WorkspacesRepository
import com.mobaide.app.data.securechannel.SecureChannelManager
import com.mobaide.app.data.securechannel.SecureChannelSnapshot
import com.mobaide.app.testing.MainDispatcherRule
import com.mobaide.app.ui.securechannel.SecureChannelCopy
import io.mockk.Runs
import io.mockk.coEvery
import io.mockk.coVerify
import io.mockk.every
import io.mockk.just
import io.mockk.mockk
import io.mockk.verify
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test

/**
 * Dependencies exposing flows are stubbed with real [MutableStateFlow]
 * instances; [MainDispatcherRule] makes the `init` refresh deterministic under
 * `runTest { advanceUntilIdle() }`.
 * `uiState` is a `stateIn(WhileSubscribed)` of the combine, so each test
 * subscribes first and reads the latest value after the scheduler drains.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class SessionsPanelViewModelTest {

    @get:Rule
    val mainDispatcherRule = MainDispatcherRule()

    private fun session(id: String, state: String = "running", cwd: String? = null): SessionResponse =
        SessionResponse(session_id = id, state = state, created_at = "2026-04-11T00:00:00Z", cwd = cwd)

    private fun agent(id: String, online: Boolean = true): AgentSummaryResponse =
        AgentSummaryResponse(agent_id = id, name = "agent-$id", online = online, created_at = "t")

    private fun pinned(vararg agentIds: String) =
        SecureChannelSnapshot(ready = true, pins = agentIds.associateWith { "aaaa bbbb" })

    private class Fixture(
        val sessionRepo: SessionRepository,
        val agentRepository: AgentRepository,
        val sessionsFlow: MutableStateFlow<List<SessionResponse>>,
        val syncedFlow: MutableStateFlow<Boolean>,
        val connectionFlow: MutableStateFlow<AgentEventBus.ConnState>,
        val workspacesFlow: MutableStateFlow<List<WorkspaceInfo>>,
        val agentsFlow: MutableStateFlow<List<AgentSummaryResponse>>,
        val otherStates: MutableStateFlow<Map<String, OtherAgentState>>,
        val channels: OtherAgentChannels,
        /** The other agents whose channel the panel holds right now. */
        val held: MutableSet<String>,
        val coordinator: AgentSwitchCoordinator,
        val vm: SessionsPanelViewModel,
        val workspacesRepo: WorkspacesRepository,
    )

    private fun build(
        connectedAgentId: String? = "a1",
        initialSynced: Boolean = true,
        initialConnection: AgentEventBus.ConnState = AgentEventBus.ConnState.Connected,
        refreshFails: Boolean = false,
        initialSessions: List<SessionResponse> = emptyList(),
        initialAgents: List<AgentSummaryResponse> = emptyList(),
        security: MutableStateFlow<SecureChannelSnapshot> = MutableStateFlow(SecureChannelSnapshot()),
    ): Fixture {
        val sessionRepo = mockk<SessionRepository>()
        val workspacesRepo = mockk<WorkspacesRepository>()
        val typesRepo = mockk<CustomAgentTypesRepository>()
        val agentRepository = mockk<AgentRepository>()
        val tokenStore = mockk<TokenStore>()
        val bus = mockk<AgentEventBus>()
        val coordinator = mockk<AgentSwitchCoordinator>()
        val channels = mockk<OtherAgentChannels>()
        val secureChannelManager = mockk<SecureChannelManager>()
        val folds = mockk<SessionsPanelFolds>()

        val sessionsFlow = MutableStateFlow(initialSessions)
        val syncedFlow = MutableStateFlow(initialSynced)
        val connectionFlow = MutableStateFlow(initialConnection)
        val workspacesFlow = MutableStateFlow<List<WorkspaceInfo>>(emptyList())
        val agentsFlow = MutableStateFlow(initialAgents)
        val otherStates = MutableStateFlow<Map<String, OtherAgentState>>(emptyMap())
        val held = mutableSetOf<String>()

        every { sessionRepo.observeSessionList() } returns sessionsFlow
        every { sessionRepo.observeSessionsSynced() } returns syncedFlow
        every { workspacesRepo.observeWorkspaces() } returns workspacesFlow
        coEvery { workspacesRepo.seedIfEmpty() } just Runs
        every { bus.connection } returns connectionFlow
        every { typesRepo.observeTypes() } returns MutableStateFlow<List<CustomAgentTypeDto>>(emptyList())
        every { agentRepository.observeAgents() } returns agentsFlow
        every { tokenStore.getAgentId() } returns connectedAgentId
        every { coordinator.switchingAgentId } returns MutableStateFlow<String?>(null)
        every { coordinator.switchAndOpen(any(), any(), any()) } just Runs
        every { channels.states } returns otherStates
        every { channels.acquire(any()) } answers {
            val agentId = firstArg<String>()
            check(held.add(agentId)) { "$agentId held twice" }
            AgentChannelHold { check(held.remove(agentId)) { "$agentId released twice" } }
        }
        every { secureChannelManager.snapshot } returns security
        every { folds.collapsed } returns MutableStateFlow(emptyList())
        if (refreshFails) {
            coEvery { agentRepository.refreshAgents() } throws RuntimeException("offline")
        } else {
            coEvery { agentRepository.refreshAgents() } just Runs
        }

        val vm = SessionsPanelViewModel(
            sessionRepo, workspacesRepo, typesRepo, agentRepository, tokenStore, bus, coordinator,
            channels, secureChannelManager, folds, WorkspaceOrderSaves(workspacesRepo, channels, tokenStore),
        )
        return Fixture(
            sessionRepo, agentRepository, sessionsFlow, syncedFlow, connectionFlow, workspacesFlow,
            agentsFlow, otherStates, channels, held, coordinator, vm, workspacesRepo,
        )
    }

    @Test
    fun init_refreshesAgents_andAFailureLeavesTheCachedListRendering() = runTest {
        val fx = build(refreshFails = true)
        fx.agentsFlow.value = listOf(agent("a1"), agent("a2"))
        advanceUntilIdle()

        coVerify(exactly = 1) { fx.agentRepository.refreshAgents() }
        fx.vm.uiState.test {
            advanceUntilIdle()
            assertEquals(listOf("a1", "a2"), expectMostRecentItem().agents.map { it.agentId })
            cancelAndIgnoreRemainingEvents()
        }
    }

    @Test
    fun uiState_isSeededFromTheCachesBeforeAnyCollection() {
        val fx = build(initialSessions = listOf(session("s1")), initialAgents = listOf(agent("a1")))

        // A terminal that opens with the drawer up (a stop hand-off) renders
        // this value on its first frame: no "Reconnecting…", no rows fading in.
        val state = fx.vm.uiState.value
        assertEquals(true, state.connectedAgent?.synced)
        assertEquals(listOf("s1"), state.sessions.map { it.session_id })
        assertEquals("a1", state.connectedAgent?.agentId)
    }

    @Test
    fun synced_requiresBothTheSnapshotAndALiveBus() = runTest {
        val fx = build(initialSynced = true, initialConnection = AgentEventBus.ConnState.Connected)
        advanceUntilIdle()

        fx.vm.uiState.test {
            advanceUntilIdle()
            assertTrue(expectMostRecentItem().connectedAgent!!.synced)

            // A dropped tunnel keeps the last snapshot in the cache; that list
            // is not agent-authoritative while the bus is down.
            fx.connectionFlow.value = AgentEventBus.ConnState.Connecting
            advanceUntilIdle()
            assertFalse(expectMostRecentItem().connectedAgent!!.synced)

            fx.connectionFlow.value = AgentEventBus.ConnState.Connected
            advanceUntilIdle()
            assertTrue(expectMostRecentItem().connectedAgent!!.synced)

            fx.syncedFlow.value = false
            advanceUntilIdle()
            assertFalse("a live bus with no snapshot yet is still reconnecting", expectMostRecentItem().connectedAgent!!.synced)
            cancelAndIgnoreRemainingEvents()
        }
    }

    @Test
    fun agents_followTheAccountOrder_withEachOthersListsFromItsChannelOnlyWhileOnline() = runTest {
        val fx = build(connectedAgentId = "a2")
        fx.agentsFlow.value = listOf(agent("a1"), agent("a2"), agent("a3", online = false))
        fx.sessionsFlow.value = listOf(session("mine"))
        // A channel state can outlive the agent going offline by a linger.
        fx.otherStates.value = mapOf(
            "a1" to OtherAgentState(connected = true, synced = true, sessions = listOf(session("theirs"))),
            "a3" to OtherAgentState(connected = true, synced = true, sessions = listOf(session("stale"))),
        )
        advanceUntilIdle()

        fx.vm.uiState.test {
            advanceUntilIdle()
            val agents = expectMostRecentItem().agents
            assertEquals(listOf("a1", "a2", "a3"), agents.map { it.agentId })
            assertEquals(listOf(false, true, false), agents.map { it.current })
            assertEquals(listOf(listOf("theirs"), listOf("mine"), emptyList()), agents.map { a -> a.sessions.map { it.session_id } })
            assertEquals(listOf(true, true, false), agents.map { it.synced })

            // The agent on screen leads the tree before the account's list has it.
            fx.agentsFlow.value = listOf(agent("a1"))
            advanceUntilIdle()
            assertEquals(listOf("a2", "a1"), expectMostRecentItem().agents.map { it.agentId })
            cancelAndIgnoreRemainingEvents()
        }
    }

    @Test
    fun channels_areHeldForOnlineOtherAgents_onlyWhileThePanelIsOpen() = runTest {
        val fx = build(connectedAgentId = "a1", security = MutableStateFlow(pinned("a1", "a2", "a3")))
        fx.agentsFlow.value = listOf(agent("a1"), agent("a2"), agent("a3", online = false))
        advanceUntilIdle()
        assertEquals("nothing is held while the panel is closed", emptySet<String>(), fx.held)

        fx.vm.setPanelOpen(true)
        advanceUntilIdle()
        // Never the connected agent (its bus serves it) nor an offline one.
        assertEquals(setOf("a2"), fx.held)

        fx.agentsFlow.value = listOf(agent("a1"), agent("a2", online = false), agent("a3"))
        advanceUntilIdle()
        assertEquals(setOf("a3"), fx.held)

        fx.vm.setPanelOpen(false)
        advanceUntilIdle()
        assertEquals(emptySet<String>(), fx.held)
    }

    @Test
    fun channel_ofAnAgentWithoutAPin_isHeldOnceThePinArrives_andThePanelSaysWhyUntilThen() = runTest {
        val security = MutableStateFlow(pinned("a1"))
        val fx = build(connectedAgentId = "a1", security = security)
        fx.agentsFlow.value = listOf(agent("a1"), agent("a2"))
        fx.vm.setPanelOpen(true)

        fx.vm.uiState.test {
            advanceUntilIdle()
            assertEquals(emptySet<String>(), fx.held)
            assertEquals(
                listOf(null, SecureChannelCopy.NOT_ENROLLED),
                expectMostRecentItem().agents.map { it.blockMessage },
            )

            security.value = pinned("a1", "a2")
            advanceUntilIdle()
            assertEquals(setOf("a2"), fx.held)
            assertEquals(listOf(null, null), expectMostRecentItem().agents.map { it.blockMessage })
            cancelAndIgnoreRemainingEvents()
        }
    }

    @Test
    fun openOnAgent_switchesOnlyToAnAgentTheFreshListShowsOnline() = runTest {
        for (onlineAfterRefresh in listOf(true, false)) {
            val fx = build(connectedAgentId = "a1", initialAgents = listOf(agent("a1"), agent("a2")))
            // The cached list said online; the refresh is what counts.
            coEvery { fx.agentRepository.refreshAgents() } answers {
                fx.agentsFlow.value = listOf(agent("a1"), agent("a2", online = onlineAfterRefresh))
            }
            advanceUntilIdle()

            fx.vm.events.test {
                fx.vm.openOnAgent("a2", SwitchDestination.CreateSession("web"))
                advanceUntilIdle()
                if (onlineAfterRefresh) {
                    verify(exactly = 1) {
                        fx.coordinator.switchAndOpen(agent("a2"), SwitchDestination.CreateSession("web"), null)
                    }
                    expectNoEvents()
                } else {
                    // A switch drops the current connection before it can fail.
                    verify(exactly = 0) { fx.coordinator.switchAndOpen(any(), any(), any()) }
                    assertTrue(awaitItem() is SessionsPanelEvent.SwitchFailed)
                }
            }
        }
    }

    @Test
    fun openOnAgent_dropsASessionIdThatWouldChangeTheRoute() = runTest {
        val fx = build(connectedAgentId = "a1", initialAgents = listOf(agent("a1"), agent("a2")))
        advanceUntilIdle()

        // Another agent's push supplies the id; "a/b" would match no route.
        fx.vm.openOnAgent("a2", SwitchDestination.Sessions, sessionId = "a/b")
        advanceUntilIdle()
        verify(exactly = 0) { fx.coordinator.switchAndOpen(any(), any(), any()) }

        fx.vm.openOnAgent("a2", SwitchDestination.Sessions, sessionId = "abc123def456")
        advanceUntilIdle()
        verify(exactly = 1) { fx.coordinator.switchAndOpen(agent("a2"), SwitchDestination.Sessions, "abc123def456") }
    }

    @Test
    fun stopSession_success_emitsStopped_andForwardsTheForceFlag() = runTest {
        val fx = build()
        coEvery { fx.sessionRepo.deleteSession(any(), any()) } just Runs
        advanceUntilIdle()

        fx.vm.events.test {
            fx.vm.stopSession("s2", force = true)
            advanceUntilIdle()
            assertEquals(SessionsPanelEvent.Stopped("s2", nextSessionId = null), awaitItem())
            expectNoEvents()
        }
        coVerify(exactly = 1) { fx.sessionRepo.deleteSession("s2", true) }
    }

    @Test
    fun stopSession_failure_emitsStopFailedWithTheListsText_andClearsTheStoppingFlag() = runTest {
        val fx = build()
        coEvery { fx.sessionRepo.deleteSession(any(), any()) } throws RuntimeException("agent offline")
        advanceUntilIdle()

        fx.vm.uiState.test {
            advanceUntilIdle()
            fx.vm.events.test {
                fx.vm.stopSession("s1", force = false)
                advanceUntilIdle()
                assertEquals(
                    SessionsPanelEvent.StopFailed("Failed to stop session: agent offline"),
                    awaitItem(),
                )
            }
            assertNull("a failed stop must re-enable the row", expectMostRecentItem().stoppingSessionId)
            cancelAndIgnoreRemainingEvents()
        }
    }

    @Test
    fun stopSession_alreadyGone404_emitsStopped() = runTest {
        val fx = build()
        coEvery { fx.sessionRepo.deleteSession(any(), any()) } throws ApiException(404, "not found")
        advanceUntilIdle()

        fx.vm.events.test {
            fx.vm.stopSession("s1", force = false)
            advanceUntilIdle()
            assertEquals(SessionsPanelEvent.Stopped("s1", nextSessionId = null), awaitItem())
            expectNoEvents()
        }
    }

    @Test
    fun stopSession_otherHttpError_emitsStopFailed() = runTest {
        val fx = build()
        coEvery { fx.sessionRepo.deleteSession(any(), any()) } throws ApiException(503, "agent offline")
        advanceUntilIdle()

        fx.vm.events.test {
            fx.vm.stopSession("s1", force = false)
            advanceUntilIdle()
            assertEquals(
                SessionsPanelEvent.StopFailed("Failed to stop session: HTTP 503: agent offline"),
                awaitItem(),
            )
            expectNoEvents()
        }
    }

    @Test
    fun stopSession_marksTheRowWhileInFlight_andIgnoresASecondStopUntilItSettles() = runTest {
        val fx = build()
        val gate = CompletableDeferred<Unit>()
        coEvery { fx.sessionRepo.deleteSession(any(), any()) } coAnswers { gate.await() }
        advanceUntilIdle()

        fx.vm.uiState.test {
            advanceUntilIdle()
            fx.vm.stopSession("s1", force = false)
            advanceUntilIdle()
            assertEquals("s1", expectMostRecentItem().stoppingSessionId)

            fx.vm.stopSession("s2", force = true)
            advanceUntilIdle()
            expectNoEvents()
            coVerify(exactly = 0) { fx.sessionRepo.deleteSession("s2", any()) }

            gate.complete(Unit)
            advanceUntilIdle()
            assertNull(expectMostRecentItem().stoppingSessionId)
            cancelAndIgnoreRemainingEvents()
        }
        coVerify(exactly = 1) { fx.sessionRepo.deleteSession(any(), any()) }
        fx.vm.events.test {
            assertEquals(SessionsPanelEvent.Stopped("s1", nextSessionId = null), awaitItem())
            expectNoEvents()
        }
    }

    @Test
    fun stopSession_success_namesTheNearestOpenSessionBelow() = runTest {
        val fx = build()
        fx.sessionsFlow.value = listOf(session("s1"), session("s2"), session("s3"))
        coEvery { fx.sessionRepo.deleteSession(any(), any()) } just Runs
        advanceUntilIdle()

        fx.vm.events.test {
            fx.vm.stopSession("s2", force = false)
            advanceUntilIdle()
            assertEquals(SessionsPanelEvent.Stopped("s2", nextSessionId = "s3"), awaitItem())
            expectNoEvents()
        }
    }

    @Test
    fun stopSession_alreadyGone404_stillNamesTheNearestOpenSession() = runTest {
        val fx = build()
        fx.sessionsFlow.value = listOf(session("s1"), session("s2"))
        coEvery { fx.sessionRepo.deleteSession(any(), any()) } throws ApiException(404, "not found")
        advanceUntilIdle()

        fx.vm.events.test {
            fx.vm.stopSession("s2", force = false)
            advanceUntilIdle()
            assertEquals(SessionsPanelEvent.Stopped("s2", nextSessionId = "s1"), awaitItem())
            expectNoEvents()
        }
    }

    @Test
    fun stopSession_usesPositionsFromBeforeTheRequest_andTheListAfterIt() = runTest {
        val fx = build()
        fx.sessionsFlow.value = listOf(session("s1"), session("s2"), session("s3"), session("s4"))
        val gate = CompletableDeferred<Unit>()
        coEvery { fx.sessionRepo.deleteSession(any(), any()) } coAnswers { gate.await() }
        advanceUntilIdle()

        fx.vm.events.test {
            fx.vm.stopSession("s2", force = false)
            advanceUntilIdle()
            // The agent's push lands before the stop resolves: the stopped row
            // is gone and its old neighbour below has ended.
            fx.sessionsFlow.value = listOf(session("s1"), session("s3", state = "stopped"), session("s4"))
            gate.complete(Unit)
            advanceUntilIdle()
            assertEquals(SessionsPanelEvent.Stopped("s2", nextSessionId = "s1"), awaitItem())
            expectNoEvents()
        }
    }

    @Test
    fun stopSession_namesTheNearestOpenSessionInTheTreesOrder_notTheAgentsListOrder() = runTest {
        val fx = build()
        fx.workspacesFlow.value = listOf(
            WorkspaceInfo(name = "web", path = "/p/web", order = 1),
            WorkspaceInfo(name = "api", path = "/p/api", order = 0),
        )
        // Tree: api [s2], web [s1, s3]. Below s1 in the agent's list is s2,
        // but in the panel it is s3.
        fx.sessionsFlow.value = listOf(
            session("s1", cwd = "/p/web"),
            session("s2", cwd = "/p/api"),
            session("s3", cwd = "/p/web"),
        )
        coEvery { fx.sessionRepo.deleteSession(any(), any(), any()) } just Runs
        advanceUntilIdle()

        fx.vm.events.test {
            fx.vm.stopSession("s1", force = false)
            advanceUntilIdle()
            assertEquals(SessionsPanelEvent.Stopped("s1", nextSessionId = "s3"), awaitItem())
            expectNoEvents()
        }
    }

    @Test
    fun stopSession_onAnotherAgent_goesThroughItsChannel_neverTheConnectedAgentsApi() = runTest {
        val fx = build(connectedAgentId = "a1")
        coEvery { fx.channels.stopSession(any(), any(), any(), any()) } just Runs
        advanceUntilIdle()

        fx.vm.events.test {
            fx.vm.stopSession("s9", force = true, removeWorktree = true, agentId = "a2")
            advanceUntilIdle()
            // Not the session on screen, so there is nothing to hand off to.
            assertEquals(SessionsPanelEvent.Stopped("s9", nextSessionId = null), awaitItem())
            expectNoEvents()
        }
        coVerify(exactly = 1) { fx.channels.stopSession("a2", "s9", true, true) }
        coVerify(exactly = 0) { fx.sessionRepo.deleteSession(any(), any(), any()) }
    }

    // ---- Order: online first, the reorder view, saves -----------------------

    private fun inWorkspace(id: String, workspace: String) =
        SessionResponse(session_id = id, state = "running", created_at = "2026-04-11T00:00:00Z", workspace_name = workspace)

    private fun workspaces(vararg names: String) =
        names.mapIndexed { index, name -> WorkspaceInfo(name = name, path = "/w/$name", order = index) }

    @Test
    fun agents_listOnlineFirst_keepingTheAccountsOrderInsideEachPart() = runTest {
        val fx = build(connectedAgentId = "a4")
        fx.agentsFlow.value = listOf(agent("a1", online = false), agent("a2"), agent("a3", online = false), agent("a4"))
        advanceUntilIdle()

        fx.vm.uiState.test {
            advanceUntilIdle()
            assertEquals(listOf("a2", "a4", "a1", "a3"), expectMostRecentItem().agents.map { it.agentId })
            cancelAndIgnoreRemainingEvents()
        }
    }

    @Test
    fun reorderAgents_savesTheAccountsWholeOrder_onlineThenOffline_withoutTheStandIn() = runTest {
        // `a9` is on screen but not in the account's list yet: its stand-in node has no place to save.
        val fx = build(connectedAgentId = "a9")
        fx.agentsFlow.value = listOf(agent("o1", online = false), agent("a1"), agent("o2", online = false), agent("a2"))
        val saved = mutableListOf<List<String>>()
        coEvery { fx.agentRepository.reorderAgents(any()) } answers { saved += firstArg<List<String>>() }
        advanceUntilIdle()

        fx.vm.uiState.test {
            advanceUntilIdle()
            val sections = expectMostRecentItem().reorderSections
            assertEquals(listOf(ONLINE_AGENTS_SECTION, OFFLINE_AGENTS_SECTION), sections.map { it.key })
            assertEquals(listOf("a1", "a2"), sections[0].entries.map { it.key })

            fx.vm.reorder(ONLINE_AGENTS_SECTION, listOf("a2", "a1"))
            advanceUntilIdle()
            fx.vm.reorder(OFFLINE_AGENTS_SECTION, listOf("o2", "o1"))
            advanceUntilIdle()
            // A drop that changes nothing saves nothing.
            fx.vm.reorder(ONLINE_AGENTS_SECTION, listOf("a1", "a2"))
            advanceUntilIdle()
            cancelAndIgnoreRemainingEvents()
        }
        assertEquals(listOf(listOf("a2", "a1", "o1", "o2"), listOf("a1", "a2", "o2", "o1")), saved)
    }

    @Test
    fun reorderAgents_failure_showsInTheReorderView_andClosingTheDrawerLeavesIt() = runTest {
        val fx = build(connectedAgentId = "a1", initialAgents = listOf(agent("a1"), agent("a2")))
        coEvery { fx.agentRepository.reorderAgents(any()) } throws RuntimeException("relay down")
        advanceUntilIdle()

        fx.vm.uiState.test {
            advanceUntilIdle()
            fx.vm.setReordering(true)
            fx.vm.reorder(ONLINE_AGENTS_SECTION, listOf("a2", "a1"))
            advanceUntilIdle()
            val failed = expectMostRecentItem()
            assertTrue(failed.showReorder)
            assertEquals(REORDER_FAILED, failed.reorderError)

            fx.vm.setPanelOpen(false)
            advanceUntilIdle()
            val closed = expectMostRecentItem()
            assertFalse(closed.reordering)
            assertNull(closed.reorderError)
            cancelAndIgnoreRemainingEvents()
        }
    }

    @Test
    fun reorderWorkspaces_sendsEachAgentItsWholeList_withTheIdleWorkspacesInTheirPlaces() = runTest {
        val fx = build(connectedAgentId = "a1", initialAgents = listOf(agent("a1"), agent("a2")))
        // On a1, b, c and d hold sessions; a and e sit under "Other workspaces".
        fx.workspacesFlow.value = workspaces("a", "b", "c", "d", "e")
        fx.sessionsFlow.value = listOf(inWorkspace("s1", "b"), inWorkspace("s2", "c"), inWorkspace("s3", "d"))
        fx.otherStates.value = mapOf(
            "a2" to OtherAgentState(
                connected = true,
                synced = true,
                sessions = listOf(inWorkspace("t1", "y"), inWorkspace("t2", "z")),
                workspaces = workspaces("x", "y", "z"),
            ),
        )
        val gate = CompletableDeferred<Unit>()
        val local = mutableListOf<List<String>>()
        coEvery { fx.workspacesRepo.reorderWorkspaces(any()) } coAnswers {
            local += firstArg<List<String>>()
            gate.await()
            emptyList()
        }
        coEvery { fx.channels.reorderWorkspaces(any(), any()) } returns emptyList()
        advanceUntilIdle()

        fx.vm.uiState.test {
            advanceUntilIdle()
            val sections = expectMostRecentItem().reorderSections
            assertEquals(
                listOf(ONLINE_AGENTS_SECTION, workspacesSectionKey("a1"), workspacesSectionKey("a2")),
                sections.map { it.key },
            )
            assertEquals(listOf("b", "c", "d"), sections[1].entries.map { it.key })
            assertEquals(listOf("y", "z"), sections[2].entries.map { it.key })

            fx.vm.reorder(workspacesSectionKey("a1"), listOf("d", "b", "c"))
            advanceUntilIdle()
            // Shown at once, while the agent has not answered.
            assertEquals(
                listOf("a", "d", "b", "c", "e"),
                expectMostRecentItem().connectedAgent!!.groups.mapNotNull { it.workspace },
            )

            fx.vm.reorder(workspacesSectionKey("a2"), listOf("z", "y"))
            advanceUntilIdle()
            gate.complete(Unit)
            advanceUntilIdle()
            cancelAndIgnoreRemainingEvents()
        }
        assertEquals(listOf(listOf("a", "d", "b", "c", "e")), local)
        coVerify(exactly = 1) { fx.channels.reorderWorkspaces("a2", listOf("x", "z", "y")) }
    }
}
