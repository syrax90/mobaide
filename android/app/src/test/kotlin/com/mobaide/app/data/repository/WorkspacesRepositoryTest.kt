package com.mobaide.app.data.repository

import app.cash.turbine.test
import com.mobaide.app.data.auth.SessionManager
import com.mobaide.app.data.events.AgentEvent
import com.mobaide.app.data.events.AgentEventBus
import com.mobaide.app.data.network.ApiException
import com.mobaide.app.data.network.RestApi
import com.mobaide.app.data.network.dto.WorkspaceInfo
import com.mobaide.app.data.network.dto.WorkspaceOrderRequest
import com.mobaide.app.data.network.dto.WorkspaceUpdate
import com.mobaide.app.data.network.dto.WorkspaceWrite
import com.mobaide.app.testing.awaitSubscribers
import io.mockk.coEvery
import io.mockk.every
import io.mockk.mockk
import io.mockk.slot
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.async
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [WorkspacesRepository] — one-shot REST fetch, initial empty
 * state, and event-bus-driven refresh on [AgentEvent.WorkspacesChanged].
 *
 * Collaborators are mocked. [AgentEventBus.events] is stubbed to a real
 * [MutableSharedFlow] so that `eventBus.stream<T>()` (an inline function that
 * expands to `events.filterIsInstance()`) works without needing a real bus.
 * The repository launches its event collector on `Dispatchers.Default` via an
 * internal [kotlinx.coroutines.CoroutineScope], so the fixture waits for its
 * subscription before a test emits (a replay-0 emit would otherwise be lost).
 */
@OptIn(ExperimentalCoroutinesApi::class)
class WorkspacesRepositoryTest {

    private fun workspace(name: String, path: String = "/projects/$name"): WorkspaceInfo =
        WorkspaceInfo(name = name, path = path)

    private fun newRepo(): Fixture {
        val restApi = mockk<RestApi>(relaxed = true)
        val eventFlow = MutableSharedFlow<AgentEvent>(replay = 0, extraBufferCapacity = 64)
        val bus = mockk<AgentEventBus>()
        every { bus.events } returns eventFlow
        val authState = MutableStateFlow<SessionManager.AuthState>(SessionManager.AuthState.FullyConnected)
        val sessionManager = mockk<SessionManager>()
        every { sessionManager.authState } returns authState
        val repo = WorkspacesRepository(restApi, bus, sessionManager)
        eventFlow.awaitSubscribers()
        authState.awaitSubscribers()
        return Fixture(repo, restApi, bus, eventFlow, authState)
    }

    private data class Fixture(
        val repo: WorkspacesRepository,
        val restApi: RestApi,
        val bus: AgentEventBus,
        val eventFlow: MutableSharedFlow<AgentEvent>,
        val authState: MutableStateFlow<SessionManager.AuthState>,
    )

    // ---- one-shot REST fetch ------------------------------------------------

    @Test
    fun listWorkspaces_doesNotMutateObserveWorkspacesState() = runTest {
        // One-shot fetch is a fallback seed — it does NOT push into the
        // internal MutableStateFlow. Only WorkspacesChanged events do that.
        val (repo, restApi) = newRepo()
        coEvery { restApi.getWorkspaces() } returns listOf(workspace("alpha"))

        repo.listWorkspaces()

        assertTrue(
            "listWorkspaces must not update the observeWorkspaces() state",
            repo.observeWorkspaces().value.isEmpty(),
        )
    }

    // ---- event-bus-driven refresh -------------------------------------------

    @Test
    fun workspacesChangedEvent_replacesInternalList() = runTest {
        val (repo, _, _, eventFlow) = newRepo()

        repo.observeWorkspaces().test {
            // Drop initial empty state.
            assertEquals(emptyList<WorkspaceInfo>(), awaitItem())

            val pushed = listOf(workspace("alpha"), workspace("beta"))
            eventFlow.emit(AgentEvent.WorkspacesChanged(pushed))

            assertEquals(pushed, awaitItem())
            cancelAndIgnoreRemainingEvents()
        }
    }

    @Test
    fun leavingTheConnectedAgent_clearsItsWorkspaces() = runTest {
        val (repo, _, _, eventFlow, authState) = newRepo()

        repo.observeWorkspaces().test {
            assertEquals(emptyList<WorkspaceInfo>(), awaitItem())
            eventFlow.emit(AgentEvent.WorkspacesChanged(listOf(workspace("alpha"))))
            assertEquals(listOf(workspace("alpha")), awaitItem())

            // A switch to another computer. One that the secure channel blocks
            // never sends a snapshot that would replace this list.
            authState.value = SessionManager.AuthState.UserOnly

            assertEquals(emptyList<WorkspaceInfo>(), awaitItem())
            cancelAndIgnoreRemainingEvents()
        }
    }

    @Test
    fun seedIfEmpty_fillsAListTheBusMissed_butNeverReplacesASnapshot() = runTest {
        val (repo, restApi, _, eventFlow) = newRepo()
        coEvery { restApi.getWorkspaces() } returns listOf(workspace("alpha"))

        // Built after the connect snapshot went by: the REST list fills it.
        repo.seedIfEmpty()
        assertEquals(listOf(workspace("alpha")), repo.observeWorkspaces().value)

        repo.observeWorkspaces().test {
            awaitItem()
            eventFlow.emit(AgentEvent.WorkspacesChanged(listOf(workspace("beta"))))
            assertEquals(listOf(workspace("beta")), awaitItem())
            cancelAndIgnoreRemainingEvents()
        }
        // The snapshot is the source of truth: a later seed keeps it.
        repo.seedIfEmpty()
        assertEquals(listOf(workspace("beta")), repo.observeWorkspaces().value)
    }

    // ---- mutations: conflict mapping ---------------------------------------

    @Test
    fun createWorkspace_409_mapsToWorkspaceConflictException() = runTest {
        val (repo, restApi) = newRepo()
        val body = WorkspaceWrite(name = "alpha", path = "/p/alpha")
        coEvery { restApi.createWorkspace(body) } throws ApiException(
            code = 409,
            errorBody = "{\"detail\":\"Workspace 'alpha' already exists\"}",
        )

        try {
            repo.createWorkspace(body)
            org.junit.Assert.fail("expected WorkspaceConflictException")
        } catch (e: WorkspaceConflictException) {
            assertEquals("Workspace 'alpha' already exists", e.detail)
        }
    }

    @Test
    fun updateWorkspace_nonConflict_errorPassesThrough() = runTest {
        val (repo, restApi) = newRepo()
        val body = WorkspaceUpdate(path = "/new/path")
        coEvery { restApi.updateWorkspace("alpha", body) } throws ApiException(
            code = 404,
            errorBody = "{\"detail\":\"Workspace 'alpha' not found\"}",
        )

        try {
            repo.updateWorkspace("alpha", body)
            org.junit.Assert.fail("expected ApiException")
        } catch (e: ApiException) {
            assertEquals(404, e.code)
        }
    }

    @Test
    fun reorderWorkspaces_forwardsNamesAsRequest() = runTest {
        val (repo, restApi) = newRepo()
        val captured = slot<WorkspaceOrderRequest>()
        coEvery { restApi.reorderWorkspaces(capture(captured)) } returns emptyList()

        repo.reorderWorkspaces(listOf("beta", "alpha"))
        assertEquals(listOf("beta", "alpha"), captured.captured.names)
    }

    @Test
    fun parseDetail_invalidJson_fallsBackToRawBody() = runTest {
        val (repo, restApi) = newRepo()
        coEvery { restApi.createWorkspace(any()) } throws ApiException(
            code = 409,
            errorBody = "plain text body",
        )
        try {
            repo.createWorkspace(WorkspaceWrite(name = "a", path = "/p"))
            org.junit.Assert.fail("expected WorkspaceConflictException")
        } catch (e: WorkspaceConflictException) {
            assertEquals("plain text body", e.detail)
        }
    }

    // ---- reorder writes its answer ------------------------------------------

    @Test
    fun reorderWorkspaces_writesTheAgentsAnswerIntoTheList_withoutWaitingForTheEcho() = runTest {
        val (repo, restApi) = newRepo()
        val answer = listOf(workspace("beta"), workspace("alpha"))
        coEvery { restApi.reorderWorkspaces(WorkspaceOrderRequest(listOf("beta", "alpha"))) } returns answer

        assertEquals(answer, repo.reorderWorkspaces(listOf("beta", "alpha")))
        assertEquals(answer, repo.observeWorkspaces().value)
    }

    @Test
    fun reorderWorkspaces_answerOfAComputerTheUserLeft_isNotWritten() = runTest {
        val (repo, restApi, _, eventFlow, authState) = newRepo()
        val gate = CompletableDeferred<Unit>()
        coEvery { restApi.reorderWorkspaces(any()) } coAnswers {
            gate.await()
            listOf(workspace("old-b"), workspace("old-a"))
        }
        eventFlow.emit(AgentEvent.WorkspacesChanged(listOf(workspace("old-a"), workspace("old-b"))))
        awaitValue(repo) { it.size == 2 }

        val save = async { repo.reorderWorkspaces(listOf("old-b", "old-a")) }
        runCurrent()
        // The user switches computers while the save is out.
        authState.value = SessionManager.AuthState.UserOnly
        awaitValue(repo) { it.isEmpty() }
        gate.complete(Unit)
        save.await()

        assertEquals(emptyList<WorkspaceInfo>(), repo.observeWorkspaces().value)
    }

    /**
     * Saves `b, a` over `a, b`, lands [snapshots] while the PATCH is out, then
     * lets the answer back; returns the list the repository holds after it.
     */
    private suspend fun TestScope.listAfterALateReorderAnswer(vararg snapshots: List<String>): List<String> {
        val (repo, restApi, _, eventFlow) = newRepo()
        val gate = CompletableDeferred<Unit>()
        coEvery { restApi.reorderWorkspaces(any()) } coAnswers {
            gate.await()
            listOf(workspace("b"), workspace("a"))
        }
        eventFlow.emit(AgentEvent.WorkspacesChanged(listOf(workspace("a"), workspace("b"))))
        awaitValue(repo) { it.size == 2 }

        val save = async { repo.reorderWorkspaces(listOf("b", "a")) }
        runCurrent()
        for (names in snapshots) {
            eventFlow.emit(AgentEvent.WorkspacesChanged(names.map { workspace(it) }))
            awaitValue(repo) { list -> list.map { it.name } == names }
        }
        gate.complete(Unit)
        save.await()
        return repo.observeWorkspaces().value.map { it.name }
    }

    @Test
    fun reorderWorkspaces_lateAnswer_doesNotOverwriteASnapshotThatLandedWhileItWasOut() = runTest {
        // The save's echo, then `c` created on another device: both are newer
        // than the answer still on its way back.
        val shown = listAfterALateReorderAnswer(listOf("b", "a"), listOf("b", "a", "c"))
        assertEquals(listOf("b", "a", "c"), shown)
    }

    @Test
    fun reorderWorkspaces_lateAnswer_doesNotUndoANewerSnapshotThatMatchesTheListBeforeTheSave() = runTest {
        // The save's echo, then a move back to `a, b` (a later drop, or another
        // device): the agent holds `a, b` now, so the answer `b, a` is stale.
        val shown = listAfterALateReorderAnswer(listOf("b", "a"), listOf("a", "b"))
        assertEquals(listOf("a", "b"), shown)
    }

    /** The repository's collectors run on `Dispatchers.Default`: wait on wall time. */
    private fun awaitValue(repo: WorkspacesRepository, done: (List<WorkspaceInfo>) -> Boolean) = runBlocking {
        withTimeout(2_000) {
            while (!done(repo.observeWorkspaces().value)) delay(10)
        }
    }
}
