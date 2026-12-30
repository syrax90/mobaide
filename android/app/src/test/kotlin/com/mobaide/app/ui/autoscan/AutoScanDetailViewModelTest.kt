package com.mobaide.app.ui.autoscan

import androidx.lifecycle.SavedStateHandle
import com.mobaide.app.data.events.ScanProgressPayload
import com.mobaide.app.data.network.ApiException
import com.mobaide.app.data.network.AutoScanWsClient
import com.mobaide.app.data.network.dto.AutoScanInstanceDto
import com.mobaide.app.data.network.dto.RunNowResponse
import com.mobaide.app.data.repository.AutoScanRepository
import com.mobaide.app.notifications.AppForegroundTracker
import com.mobaide.app.data.repository.AutoScanUiEvent
import com.mobaide.app.testing.MainDispatcherRule
import io.mockk.coEvery
import io.mockk.coVerify
import io.mockk.every
import io.mockk.slot
import io.mockk.mockk
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.receiveAsFlow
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
 * Unit tests for [AutoScanDetailViewModel] — exercises the frame reducer
 * (Connected / Snapshot / CaughtUp / Event / Disconnected), phase-state
 * transitions around `scan_started` / `scan_completed`, the issue circular
 * buffer (max 50), the log-ring overflow at [LOG_RING_MAX] (2000), `lastSeq`
 * tracking, the autoscroll-pause flag, and the `runNow()` / `stop()` dispatch
 * to the repository.
 *
 * The repository is mocked with MockK; `observeDetailFrames` is wired to a
 * real [MutableSharedFlow] so the test body can push synthetic frames and
 * observe the reducer's effect on `uiState` deterministically under
 * [MainDispatcherRule]'s StandardTestDispatcher.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class AutoScanDetailViewModelTest {

    @get:Rule
    val mainDispatcherRule = MainDispatcherRule()

    // ---- Helpers ------------------------------------------------------------

    private fun instance(
        name: String = WORKSPACE,
        cycle: Int = 3,
        startedAt: Double = 1.0,
    ): AutoScanInstanceDto =
        AutoScanInstanceDto(
            workspace_name = name,
            status = "running",
            started_at = startedAt,
            last_activity_at = 1.0,
            next_scan_at = "2026-04-11T01:00:00Z",
            cycle_number = cycle,
        )

    private fun parsedEvent(
        seq: Long,
        payload: ScanProgressPayload,
        workspace: String = WORKSPACE,
        type: String = "phase",
    ): AutoScanWsClient.ParsedEvent = AutoScanWsClient.ParsedEvent(
        workspaceName = workspace,
        seq = seq,
        ts = "2026-04-11T00:00:00Z",
        type = type,
        payload = payload,
    )

    private fun phase(
        name: String,
        cycle: Int = 3,
        next: String? = null,
        issuesProcessed: Int = 0,
    ) = ScanProgressPayload.Phase(
        phase = name,
        cycleNumber = cycle,
        nextScanAt = next,
        issuesProcessed = issuesProcessed,
    )

    private fun issue(
        id: String,
        step: String = "state_update",
        status: String = "started",
        error: String? = null,
    ) = ScanProgressPayload.Issue(
        identifier = id,
        title = "title-$id",
        step = step,
        status = status,
        error = error,
    )

    private class Fixture(
        val repository: AutoScanRepository,
        val frames: MutableSharedFlow<AutoScanWsClient.Frame>,
        val events: MutableSharedFlow<AutoScanUiEvent>,
        val scans: MutableStateFlow<List<AutoScanInstanceDto>>,
        val resumes: MutableList<Map<String, Long>>,
    )

    private fun newFixture(): Fixture {
        val repository = mockk<AutoScanRepository>(relaxed = true)
        // extraBufferCapacity=128 so the test can emit a batch (including the
        // 2001-frame log-overflow test) without suspending before the VM's
        // collector attaches.
        val frames = MutableSharedFlow<AutoScanWsClient.Frame>(
            replay = 0,
            extraBufferCapacity = 4096,
        )
        val events = MutableSharedFlow<AutoScanUiEvent>(replay = 0, extraBufferCapacity = 4)
        val scans = MutableStateFlow<List<AutoScanInstanceDto>>(emptyList())
        val resumes = mutableListOf<Map<String, Long>>()
        val resume = slot<Map<String, Long>>()
        every { repository.events } returns events
        every { repository.observeScans() } returns scans
        every { repository.observeDetailFrames(WORKSPACE, capture(resume)) } answers {
            resumes += resume.captured
            frames
        }
        return Fixture(repository, frames, events, scans, resumes)
    }

    private fun Fixture.buildVm(): AutoScanDetailViewModel {
        val handle = SavedStateHandle(mapOf("workspaceName" to WORKSPACE))
        return AutoScanDetailViewModel(handle, repository, AppForegroundTracker())
    }

    // ---- Frame reducer ------------------------------------------------------

    @Test
    fun snapshotFrame_seedsInstance_andReducesBufferedEvents() = runTest {
        val fx = newFixture()
        val vm = fx.buildVm()
        advanceUntilIdle()

        val bufferedStarted = parsedEvent(seq = 10, payload = phase("scan_started", cycle = 5))
        fx.frames.tryEmit(
            AutoScanWsClient.Frame.Snapshot(
                scans = listOf(instance(cycle = 5)),
                events = mapOf(WORKSPACE to listOf(bufferedStarted)),
            ),
        )
        advanceUntilIdle()

        val s = vm.uiState.value
        assertNotNull(s.instance)
        assertEquals(WORKSPACE, s.instance!!.workspace_name)
        assertEquals(5, s.cycleNumber)
        assertEquals(
            AutoScanDetailViewModel.ConnectionState.Replaying,
            s.connection,
        )
        // The buffered scan_started event must have run through reduceEvent.
        assertEquals("scan", s.activePhase)
        assertEquals(10L, s.lastSeq)
    }

    @Test
    fun eventFrame_forDifferentWorkspace_isIgnored() = runTest {
        val fx = newFixture()
        val vm = fx.buildVm()
        advanceUntilIdle()

        fx.frames.tryEmit(
            AutoScanWsClient.Frame.Event(
                event = parsedEvent(seq = 7, payload = phase("scan_started"), workspace = "other"),
            ),
        )
        advanceUntilIdle()

        // lastSeq is not advanced because the foreign-workspace event is skipped.
        assertEquals(0L, vm.uiState.value.lastSeq)
        assertNull(vm.uiState.value.activePhase)
    }

    @Test
    fun snapshotFrame_notListingTheScan_showsItStopped() = runTest {
        val fx = newFixture()
        val vm = fx.buildVm()
        advanceUntilIdle()

        // The PC no longer runs the scan: no event will come to hide the controls.
        fx.frames.tryEmit(AutoScanWsClient.Frame.Snapshot(scans = emptyList(), events = emptyMap()))
        advanceUntilIdle()

        assertTrue(vm.uiState.value.stopped)
        assertNull(vm.uiState.value.nextScanAt)
    }

    // ---- Phase transitions --------------------------------------------------

    @Test
    fun phase_scanFailed_takesTheNextScanAt_andFailsTheActivePhase() = runTest {
        val fx = newFixture()
        val vm = fx.buildVm()
        advanceUntilIdle()

        fx.frames.tryEmit(
            AutoScanWsClient.Frame.Event(event = parsedEvent(seq = 1, payload = phase("scan_started"))),
        )
        fx.frames.tryEmit(
            AutoScanWsClient.Frame.Event(
                event = parsedEvent(seq = 2, payload = phase("scan_failed", next = "2026-04-11T02:00:00Z")),
            ),
        )
        advanceUntilIdle()

        val s = vm.uiState.value
        assertEquals("2026-04-11T02:00:00Z", s.nextScanAt)
        assertNull(s.activePhase)
        assertEquals("failed", s.phases["scan"]?.status)
        assertEquals("pending", s.phases["state"]?.status)
        assertFalse(s.stopped)
    }

    @Test
    fun phase_scanStopped_showsStopped() = runTest {
        val fx = newFixture()
        val vm = fx.buildVm()
        advanceUntilIdle()
        fx.frames.tryEmit(AutoScanWsClient.Frame.Snapshot(scans = listOf(instance()), events = emptyMap()))
        advanceUntilIdle()

        // Stopped from another device: this screen sent no Stop.
        fx.frames.tryEmit(
            AutoScanWsClient.Frame.Event(event = parsedEvent(seq = 1, payload = phase("scan_stopped"))),
        )
        advanceUntilIdle()

        assertTrue(vm.uiState.value.stopped)
        assertNull(vm.uiState.value.nextScanAt)
    }

    @Test
    fun phase_scanStarted_then_scanCompleted_transitionsActiveToOk_idleMarksPendingSkipped() = runTest {
        val fx = newFixture()
        val vm = fx.buildVm()
        advanceUntilIdle()

        fx.frames.tryEmit(
            AutoScanWsClient.Frame.Event(
                event = parsedEvent(seq = 1, payload = phase("scan_started", cycle = 3)),
            ),
        )
        advanceUntilIdle()
        assertEquals("scan", vm.uiState.value.activePhase)
        assertEquals("active", vm.uiState.value.phases["scan"]?.status)

        fx.frames.tryEmit(
            AutoScanWsClient.Frame.Event(
                event = parsedEvent(
                    seq = 2,
                    payload = phase(
                        "scan_completed",
                        cycle = 3,
                        next = "2026-04-11T02:00:00Z",
                        issuesProcessed = 0, // idle
                    ),
                ),
            ),
        )
        advanceUntilIdle()

        val s = vm.uiState.value
        assertNull(s.activePhase)
        // The previously "active" scan phase flips to "ok".
        assertEquals("ok", s.phases["scan"]?.status)
        // The remaining "pending" phases flip to "skipped" because of the
        // idle path (issuesProcessed == 0).
        assertEquals("skipped", s.phases["state"]?.status)
        assertEquals("skipped", s.phases["label"]?.status)
        assertEquals("2026-04-11T02:00:00Z", s.nextScanAt)
        assertEquals(2L, s.lastSeq)
    }

    @Test
    fun phase_scanCompleted_nonIdle_leavesPendingPhasesUnchanged() = runTest {
        val fx = newFixture()
        val vm = fx.buildVm()
        advanceUntilIdle()

        fx.frames.tryEmit(
            AutoScanWsClient.Frame.Event(
                event = parsedEvent(seq = 1, payload = phase("scan_started", cycle = 4)),
            ),
        )
        fx.frames.tryEmit(
            AutoScanWsClient.Frame.Event(
                event = parsedEvent(
                    seq = 2,
                    payload = phase("scan_completed", cycle = 4, issuesProcessed = 3),
                ),
            ),
        )
        advanceUntilIdle()

        val s = vm.uiState.value
        assertEquals("ok", s.phases["scan"]?.status)
        // Non-idle => pending phases stay pending.
        assertEquals("pending", s.phases["state"]?.status)
    }

    // ---- Issue circular buffer (max 50) -------------------------------------

    @Test
    fun issueEvents_beyondFifty_dropsOldest_keepingMaxSize() = runTest {
        val fx = newFixture()
        val vm = fx.buildVm()
        advanceUntilIdle()

        repeat(55) { i ->
            fx.frames.tryEmit(
                AutoScanWsClient.Frame.Event(
                    event = parsedEvent(
                        seq = (i + 1).toLong(),
                        payload = issue(id = "ISSUE-$i"),
                        type = "issue",
                    ),
                ),
            )
        }
        advanceUntilIdle()

        val issues = vm.uiState.value.recentIssues
        assertEquals(50, issues.size)
        // The oldest five entries (ISSUE-0..ISSUE-4) were evicted from the
        // head, so the surviving head is ISSUE-5 and the tail is ISSUE-54.
        assertEquals("ISSUE-5", issues.first().identifier)
        assertEquals("ISSUE-54", issues.last().identifier)
        assertEquals(55L, vm.uiState.value.lastSeq)
    }

    // ---- Log ring overflow (LOG_RING_MAX = 2000) ----------------------------

    @Test
    fun logRing_overflowsAtMax_keepingExactly2000Lines() = runTest {
        val fx = newFixture()
        val vm = fx.buildVm()
        advanceUntilIdle()

        val total = LOG_RING_MAX + 1 // 2001 entries, one over the cap
        repeat(total) { i ->
            fx.frames.tryEmit(
                AutoScanWsClient.Frame.Event(
                    event = parsedEvent(
                        seq = (i + 1).toLong(),
                        payload = ScanProgressPayload.Log(
                            line = "log-$i",
                            level = "info",
                            ansi = false,
                        ),
                        type = "log",
                    ),
                ),
            )
        }
        advanceUntilIdle()

        val s = vm.uiState.value
        assertEquals(LOG_RING_MAX, s.logLines.size)
        // First surviving entry is the second emission (index 1), last is 2000.
        assertEquals("log-1", s.logLines.first().text.text)
        assertEquals("log-$total".let { "log-${total - 1}" }, s.logLines.last().text.text)
        // Log line ids are monotonically increasing and never recycled.
        assertTrue(s.logLines.last().id > s.logLines.first().id)
        assertEquals(total.toLong(), s.lastSeq)
    }

    // ---- lastSeq tracking ---------------------------------------------------

    @Test
    fun lastSeq_isMonotonicCoerceAtLeast_soOutOfOrderEventsDoNotRegress() = runTest {
        val fx = newFixture()
        val vm = fx.buildVm()
        advanceUntilIdle()

        fx.frames.tryEmit(
            AutoScanWsClient.Frame.Event(
                event = parsedEvent(seq = 10, payload = phase("scan_started")),
            ),
        )
        advanceUntilIdle()
        assertEquals(10L, vm.uiState.value.lastSeq)

        // Out-of-order late event with smaller seq — must not roll back.
        fx.frames.tryEmit(
            AutoScanWsClient.Frame.Event(
                event = parsedEvent(seq = 5, payload = phase("scan_stopped")),
            ),
        )
        advanceUntilIdle()
        assertEquals(10L, vm.uiState.value.lastSeq)
    }

    // ---- Autoscroll-pause flag ---------------------------------------------

    @Test
    fun setPaused_true_causesNewLineCountToAccumulate_andResumeResetsIt() = runTest {
        val fx = newFixture()
        val vm = fx.buildVm()
        advanceUntilIdle()

        vm.setPaused(true)
        assertTrue(vm.uiState.value.isPausedAutoscroll)

        // Three log lines while paused.
        repeat(3) { i ->
            fx.frames.tryEmit(
                AutoScanWsClient.Frame.Event(
                    event = parsedEvent(
                        seq = (i + 1).toLong(),
                        payload = ScanProgressPayload.Log("l$i", "info", false),
                        type = "log",
                    ),
                ),
            )
        }
        advanceUntilIdle()

        assertEquals(3, vm.uiState.value.newLineCount)
        assertTrue(vm.uiState.value.isPausedAutoscroll)

        vm.resumeAutoscroll()
        val s = vm.uiState.value
        assertFalse(s.isPausedAutoscroll)
        assertEquals(0, s.newLineCount)
    }

    // ---- runNow() / stop() dispatch -----------------------------------------

    @Test
    fun runNow_invokesRepository_andAppliesNextScanAtFromResponse() = runTest {
        val fx = newFixture()
        coEvery { fx.repository.runNow(WORKSPACE) } returns RunNowResponse(
            ok = true,
            workspace_name = WORKSPACE,
            next_scan_at = "2026-04-11T03:00:00Z",
        )
        val vm = fx.buildVm()
        advanceUntilIdle()

        vm.runNow()
        advanceUntilIdle()

        coVerify(exactly = 1) { fx.repository.runNow(WORKSPACE) }
        assertEquals("2026-04-11T03:00:00Z", vm.uiState.value.nextScanAt)
    }

    @Test
    fun stop_success_showsStopped_untilASnapshotListsTheScanAgain() = runTest {
        val fx = newFixture()
        val vm = fx.buildVm()
        advanceUntilIdle()
        fx.frames.tryEmit(AutoScanWsClient.Frame.Snapshot(scans = listOf(instance()), events = emptyMap()))
        advanceUntilIdle()

        vm.stop()
        advanceUntilIdle()

        // The agent no longer lists the scan, so no event would update the header.
        assertTrue(vm.uiState.value.stopped)
        assertNull(vm.uiState.value.nextScanAt)

        // A reconnect while the scan is still gone keeps it stopped.
        fx.frames.tryEmit(AutoScanWsClient.Frame.Snapshot(scans = emptyList(), events = emptyMap()))
        advanceUntilIdle()
        assertTrue(vm.uiState.value.stopped)

        // The scan was started again elsewhere.
        fx.frames.tryEmit(AutoScanWsClient.Frame.Snapshot(scans = listOf(instance()), events = emptyMap()))
        advanceUntilIdle()
        assertFalse(vm.uiState.value.stopped)
    }

    @Test
    fun stop_failure_keepsTheScanControls() = runTest {
        val fx = newFixture()
        coEvery { fx.repository.stopScan(WORKSPACE) } throws RuntimeException("offline")
        val vm = fx.buildVm()
        advanceUntilIdle()
        fx.frames.tryEmit(AutoScanWsClient.Frame.Snapshot(scans = listOf(instance()), events = emptyMap()))
        advanceUntilIdle()

        vm.stop()
        advanceUntilIdle()

        assertFalse(vm.uiState.value.stopped)
        assertEquals("2026-04-11T01:00:00Z", vm.uiState.value.nextScanAt)
    }

    @Test
    fun stopAndRunNow_refusedWith404_showStopped() = runTest {
        val fx = newFixture()
        coEvery { fx.repository.stopScan(WORKSPACE) } throws ApiException(404, "{}")
        coEvery { fx.repository.runNow(WORKSPACE) } throws ApiException(404, "{}")

        for (action in listOf<(AutoScanDetailViewModel) -> Unit>({ it.stop() }, { it.runNow() })) {
            val vm = fx.buildVm()
            advanceUntilIdle()
            fx.frames.tryEmit(AutoScanWsClient.Frame.Snapshot(scans = listOf(instance()), events = emptyMap()))
            advanceUntilIdle()

            action(vm)
            advanceUntilIdle()

            // The PC no longer runs the scan, so Run now and Stop must go.
            assertTrue(vm.uiState.value.stopped)
            assertNull(vm.uiState.value.nextScanAt)
        }
    }

    private fun logEvent(seq: Long, line: String) = AutoScanWsClient.Frame.Event(
        event = parsedEvent(seq = seq, payload = ScanProgressPayload.Log(line, "info", false), type = "log"),
    )

    @Test
    fun stoppedElsewhere_thenListedWithANewRun_restartsTheStreamFromAFreshState() = runTest {
        val fx = newFixture()
        fx.scans.value = listOf(instance(startedAt = 1.0))
        val vm = fx.buildVm()
        advanceUntilIdle()
        fx.frames.tryEmit(
            AutoScanWsClient.Frame.Snapshot(scans = listOf(instance(startedAt = 1.0)), events = emptyMap()),
        )
        fx.frames.tryEmit(logEvent(seq = 5, line = "old run"))
        vm.setPaused(true)
        fx.frames.tryEmit(
            AutoScanWsClient.Frame.Event(event = parsedEvent(seq = 6, payload = phase("scan_stopped"))),
        )
        advanceUntilIdle()
        assertTrue(vm.uiState.value.stopped)

        // The list still shows the stopped run: nothing to follow.
        fx.scans.value = listOf(instance(startedAt = 1.0, cycle = 4))
        advanceUntilIdle()
        assertTrue(vm.uiState.value.stopped)
        assertEquals(1, fx.resumes.size)

        // Started again elsewhere: a new run's seq starts at 1, so the cursor must not carry over.
        fx.scans.value = listOf(instance(startedAt = 2.0))
        advanceUntilIdle()

        val s = vm.uiState.value
        assertFalse(s.stopped)
        assertEquals(0L, s.lastSeq)
        assertTrue(s.logLines.isEmpty())
        assertNull(s.instance)
        assertTrue(s.phases.values.all { it.status == "pending" })
        assertTrue(s.isPausedAutoscroll)
        assertEquals(listOf(emptyMap<String, Long>(), emptyMap()), fx.resumes)

        // The reopened stream feeds the fresh state.
        fx.frames.tryEmit(logEvent(seq = 1, line = "new run"))
        advanceUntilIdle()
        assertEquals(listOf("new run"), vm.uiState.value.logLines.map { it.text.text })
        assertEquals(1L, vm.uiState.value.lastSeq)
    }

    @Test
    fun stopOnTheScreen_doesNotRestartTheStream() = runTest {
        val fx = newFixture()
        fx.scans.value = listOf(instance(startedAt = 1.0))
        coEvery { fx.repository.stopScan(WORKSPACE) } coAnswers { fx.scans.value = emptyList() }
        val vm = fx.buildVm()
        advanceUntilIdle()
        fx.frames.tryEmit(
            AutoScanWsClient.Frame.Snapshot(scans = listOf(instance(startedAt = 1.0)), events = emptyMap()),
        )
        fx.frames.tryEmit(logEvent(seq = 5, line = "old run"))
        advanceUntilIdle()

        vm.stop()
        advanceUntilIdle()
        // A late list push that still names the stopped run is not a new run either.
        fx.scans.value = listOf(instance(startedAt = 1.0))
        advanceUntilIdle()

        val s = vm.uiState.value
        assertTrue(s.stopped)
        assertEquals(listOf("old run"), s.logLines.map { it.text.text })
        assertEquals(5L, s.lastSeq)
        assertEquals(1, fx.resumes.size)
    }

    @Test
    fun reconnectSnapshot_namingANewRun_restartsTheDetailWithoutACursor() = runTest {
        val fx = newFixture()
        val vm = fx.buildVm()
        advanceUntilIdle()
        fx.frames.tryEmit(
            AutoScanWsClient.Frame.Snapshot(
                scans = listOf(instance(startedAt = 1.0)),
                events = mapOf(
                    WORKSPACE to listOf(
                        parsedEvent(seq = 1, payload = phase("scan_started")),
                        parsedEvent(seq = 2, payload = issue(id = "ISS-1"), type = "issue"),
                    ),
                ),
            ),
        )
        fx.frames.tryEmit(logEvent(seq = 3, line = "old run"))
        advanceUntilIdle()
        assertEquals(3L, vm.uiState.value.lastSeq)

        // The socket reconnected by itself and the PC now runs a new run, whose seq restarts at 1.
        fx.frames.tryEmit(AutoScanWsClient.Frame.Connected)
        fx.frames.tryEmit(
            AutoScanWsClient.Frame.Snapshot(
                scans = listOf(instance(startedAt = 2.0)),
                events = mapOf(WORKSPACE to listOf(parsedEvent(seq = 1, payload = phase("scan_started")))),
            ),
        )
        advanceUntilIdle()

        val s = vm.uiState.value
        assertEquals(0L, s.lastSeq)
        assertTrue(s.logLines.isEmpty())
        assertTrue(s.recentIssues.isEmpty())
        assertNull(s.instance)
        assertEquals(listOf(emptyMap<String, Long>(), emptyMap()), fx.resumes)

        // The reopened stream's own snapshot fills the detail and does not restart it again.
        fx.frames.tryEmit(
            AutoScanWsClient.Frame.Snapshot(
                scans = listOf(instance(startedAt = 2.0)),
                events = mapOf(WORKSPACE to listOf(logEvent(seq = 1, line = "new run").event)),
            ),
        )
        advanceUntilIdle()
        assertEquals(listOf("new run"), vm.uiState.value.logLines.map { it.text.text })
        assertEquals(1L, vm.uiState.value.lastSeq)
        assertEquals(2.0, vm.uiState.value.instance!!.started_at, 0.0)
        assertEquals(2, fx.resumes.size)
    }

    @Test
    fun newRunRestart_doesNotReduceAFrameTheOldStreamHadAlreadyBuffered() = runTest {
        val fx = newFixture()
        // Like the real socket flow (a channel), a cancelled stream still hands over buffered frames.
        val streams = mutableListOf<Channel<AutoScanWsClient.Frame>>()
        every { fx.repository.observeDetailFrames(WORKSPACE, any()) } answers {
            fx.resumes += secondArg<Map<String, Long>>()
            Channel<AutoScanWsClient.Frame>(Channel.UNLIMITED).also { streams += it }.receiveAsFlow()
        }
        val vm = fx.buildVm()
        advanceUntilIdle()
        streams[0].trySend(
            AutoScanWsClient.Frame.Snapshot(scans = listOf(instance(startedAt = 1.0)), events = emptyMap()),
        )
        streams[0].trySend(logEvent(seq = 3, line = "old run"))
        advanceUntilIdle()

        // The new run's snapshot and its first live event arrive together on the old stream.
        streams[0].trySend(
            AutoScanWsClient.Frame.Snapshot(scans = listOf(instance(startedAt = 2.0)), events = emptyMap()),
        )
        streams[0].trySend(logEvent(seq = 1, line = "queued on the old stream"))
        advanceUntilIdle()

        assertTrue(vm.uiState.value.logLines.isEmpty())
        assertEquals(0L, vm.uiState.value.lastSeq)
        assertEquals(2, streams.size)
        assertEquals(listOf(emptyMap<String, Long>(), emptyMap()), fx.resumes)

        // The fresh stream replays the event once.
        streams[1].trySend(
            AutoScanWsClient.Frame.Snapshot(
                scans = listOf(instance(startedAt = 2.0)),
                events = mapOf(WORKSPACE to listOf(logEvent(seq = 1, line = "new run").event)),
            ),
        )
        advanceUntilIdle()
        assertEquals(listOf("new run"), vm.uiState.value.logLines.map { it.text.text })
    }

    @Test
    fun reconnectSnapshot_forTheSameRun_keepsTheDetailAndTheStream() = runTest {
        val fx = newFixture()
        val vm = fx.buildVm()
        advanceUntilIdle()
        fx.frames.tryEmit(
            AutoScanWsClient.Frame.Snapshot(scans = listOf(instance(startedAt = 1.0)), events = emptyMap()),
        )
        fx.frames.tryEmit(logEvent(seq = 4, line = "seen"))
        advanceUntilIdle()

        // The client dropped the replayed events, so the snapshot carries only new ones.
        fx.frames.tryEmit(AutoScanWsClient.Frame.Connected)
        fx.frames.tryEmit(
            AutoScanWsClient.Frame.Snapshot(
                scans = listOf(instance(startedAt = 1.0)),
                events = mapOf(WORKSPACE to listOf(logEvent(seq = 5, line = "next").event)),
            ),
        )
        advanceUntilIdle()

        assertEquals(listOf("seen", "next"), vm.uiState.value.logLines.map { it.text.text })
        assertEquals(5L, vm.uiState.value.lastSeq)
        assertEquals(1, fx.resumes.size)
    }

    companion object {
        private const val WORKSPACE = "alpha"
    }
}
