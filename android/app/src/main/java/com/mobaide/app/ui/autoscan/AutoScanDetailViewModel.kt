package com.mobaide.app.ui.autoscan

import androidx.compose.ui.text.AnnotatedString
import androidx.lifecycle.SavedStateHandle
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.mobaide.app.data.events.ScanProgressPayload
import com.mobaide.app.data.network.ApiException
import com.mobaide.app.data.network.AutoScanWsClient
import com.mobaide.app.data.network.dto.AutoScanInstanceDto
import com.mobaide.app.data.repository.AutoScanRepository
import com.mobaide.app.data.repository.AutoScanUiEvent
import com.mobaide.app.notifications.AppForegroundTracker
import dagger.hilt.android.lifecycle.HiltViewModel
import kotlinx.coroutines.Job
import kotlinx.coroutines.isActive
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.filterIsInstance
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import javax.inject.Inject

const val LOG_RING_MAX = 2000
val PHASE_ORDER = listOf("scan", "state", "label", "worktree", "spawn")

private fun stepToPhase(step: String): String = when (step) {
    "state_update" -> "state"
    "label_removal" -> "label"
    "worktree_create" -> "worktree"
    "session_spawn" -> "spawn"
    else -> step
}

@HiltViewModel
class AutoScanDetailViewModel @Inject constructor(
    savedStateHandle: SavedStateHandle,
    private val repository: AutoScanRepository,
    private val appForegroundTracker: AppForegroundTracker,
) : ViewModel() {
    val workspaceName: String = checkNotNull(savedStateHandle["workspaceName"])

    enum class ConnectionState { Connecting, Connected, Replaying, Disconnected }

    data class IssueRow(
        val identifier: String,
        val title: String,
        val step: String,
        val status: String,
        val error: String?,
    )

    data class PhaseState(
        val status: String = "pending",   // pending | active | ok | failed | skipped
        val lines: List<AnnotatedString> = emptyList(),
    )

    /**
     * One line in the scrollable log pane.
     *
     * @param id Monotonically increasing id assigned at append time. Never
     *           recycled, so it stays unique even after the ring buffer
     *           evicts the oldest entry. Used as the LazyColumn key so
     *           duplicate-text lines (common when idle scans repeat the
     *           same "no matching issues" message) do not collide
     *           and crash the list.
     */
    data class LogLine(val id: Long, val text: AnnotatedString)

    data class UiState(
        val instance: AutoScanInstanceDto? = null,
        val nextScanAt: String? = null,
        val cycleNumber: Int = 0,
        val activePhase: String? = null,
        val phases: Map<String, PhaseState> = PHASE_ORDER.associateWith { PhaseState() },
        val recentIssues: List<IssueRow> = emptyList(),
        val logLines: List<LogLine> = emptyList(),
        val newLineCount: Int = 0,
        val isPausedAutoscroll: Boolean = false,
        val connection: ConnectionState = ConnectionState.Connecting,
        val lastSeq: Long = 0L,
        // Stop succeeded: the agent no longer lists the scan, so no event updates the header.
        val stopped: Boolean = false,
    )

    private val _ui = MutableStateFlow(UiState())
    val uiState: StateFlow<UiState> = _ui.asStateFlow()

    /** One-shot error messages from the repository for Snackbar consumption. */
    val errors: Flow<String> =
        repository.events.filterIsInstance<AutoScanUiEvent.Error>().map { it.message }

    private val logRing: ArrayDeque<LogLine> = ArrayDeque(LOG_RING_MAX)
    private var nextLogId: Long = 0L
    private var streamJob: Job? = null

    // `started_at` of the last run this screen knew as running. A listed run
    // that differs from it while the screen is stopped was started elsewhere.
    private var knownRun: Double? = null
    private var wasStopped = false

    init {
        // The stream is started by the foreground collector below rather than
        // here: `isForeground` is a StateFlow, so it replays its current value
        // on collect and opens the socket on the first pass. Starting here as
        // well would cancel that job and immediately rebuild it.
        //
        // Nobody reads a log pane from a backgrounded app, and a scan in its
        // active phase streams every line it produces. Unlike the terminal this
        // needs no byte budget to be worth doing: there is no ring replay to
        // amortise, because `lastSeq` survives a stop and the next subscribe
        // frame resumes from it.
        viewModelScope.launch {
            appForegroundTracker.isForeground.collect { foreground ->
                if (foreground) startStream() else stopStream()
            }
        }
        // `ws/autoscan` follows only the scans that ran when it connected, so a
        // scan started again elsewhere is noticed on the Sessions list instead.
        viewModelScope.launch {
            combine(
                repository.observeScans(),
                _ui.map { it.stopped }.distinctUntilChanged(),
            ) { scans, stopped ->
                scans.firstOrNull { it.workspace_name == workspaceName }?.started_at to stopped
            }.distinctUntilChanged().collect { (listedRun, stopped) ->
                followRestart(listedRun, stopped)
            }
        }
    }

    private fun followRestart(listedRun: Double?, stopped: Boolean) {
        val justStopped = stopped && !wasStopped
        wasStopped = stopped
        if (!stopped) {
            // The snapshot names the running run; the list only fills in before it.
            if (knownRun == null) knownRun = listedRun
            return
        }
        // Stopped before any run was known: a row listed now is the stopped run.
        if (justStopped && knownRun == null) knownRun = listedRun
        if (listedRun == null || listedRun == knownRun) return
        knownRun = listedRun
        restartDetail()
    }

    /** A new run's `seq` starts at 1, so the old cursor and log must go. */
    private fun restartDetail() {
        logRing.clear()
        _ui.update {
            UiState(
                connection = ConnectionState.Connecting,
                isPausedAutoscroll = it.isPausedAutoscroll,
            )
        }
        if (streamJob != null) startStream()
    }

    fun startStream() {
        streamJob?.cancel()
        val resume = if (_ui.value.lastSeq > 0L) mapOf(workspaceName to _ui.value.lastSeq)
                     else emptyMap()
        streamJob = viewModelScope.launch {
            repository.observeDetailFrames(workspaceName, resume).collect { frame ->
                // A cancelled stream still hands over frames already buffered.
                if (isActive) handleFrame(frame)
            }
        }
    }

    fun stopStream() {
        streamJob?.cancel()
        streamJob = null
    }

    private fun handleFrame(frame: AutoScanWsClient.Frame) {
        when (frame) {
            is AutoScanWsClient.Frame.Connected -> {
                _ui.update { it.copy(connection = ConnectionState.Connecting) }
            }
            is AutoScanWsClient.Frame.Snapshot -> {
                val instance = frame.scans.firstOrNull { it.workspace_name == workspaceName }
                // A new run's `seq` restarts at 1, so the stream's cursor from the old
                // run would drop its events: start the detail over with no cursor.
                val previousRun = knownRun
                if (instance != null && previousRun != null && instance.started_at != previousRun &&
                    _ui.value.lastSeq > 0L
                ) {
                    knownRun = instance.started_at
                    restartDetail()
                    return
                }
                if (instance != null) knownRun = instance.started_at
                _ui.update {
                    it.copy(
                        instance = instance,
                        nextScanAt = instance?.next_scan_at,
                        cycleNumber = instance?.cycle_number ?: it.cycleNumber,
                        activePhase = if (instance == null) null else it.activePhase,
                        connection = ConnectionState.Replaying,
                        // Not listed: the PC no longer runs it. Listed again: started elsewhere.
                        stopped = instance == null,
                    )
                }
                frame.events[workspaceName]?.forEach { reduceEvent(it) }
            }
            is AutoScanWsClient.Frame.CaughtUp -> {
                _ui.update { it.copy(connection = ConnectionState.Connected) }
            }
            is AutoScanWsClient.Frame.Event -> {
                if (frame.event.workspaceName == workspaceName) reduceEvent(frame.event)
            }
            is AutoScanWsClient.Frame.Disconnected -> {
                _ui.update { it.copy(connection = ConnectionState.Disconnected) }
            }
        }
    }

    private fun reduceEvent(ev: AutoScanWsClient.ParsedEvent) {
        val newSeq = ev.seq.coerceAtLeast(_ui.value.lastSeq)
        when (val p = ev.payload) {
            is ScanProgressPayload.Phase -> handlePhase(p, newSeq)
            is ScanProgressPayload.Issue -> handleIssue(p, newSeq)
            is ScanProgressPayload.Worktree -> appendLog("worktree: ${p.path}", newSeq)
            is ScanProgressPayload.Session -> appendLog(
                "session: ${p.sessionId}${if (p.pid != null) " (pid=${p.pid})" else ""}",
                newSeq,
            )
            is ScanProgressPayload.Log -> {
                val parsed = if (p.ansi) AnsiParser.parse(p.line) else AnnotatedString(p.line)
                appendLogAnnotated(parsed, newSeq)
            }
            is ScanProgressPayload.Unknown -> Unit
        }
    }

    private fun handlePhase(p: ScanProgressPayload.Phase, newSeq: Long) {
        when (p.phase) {
            "scan_started" -> {
                // recentIssues is NOT cleared: idle scans (0 issues) must not blank the list.
                _ui.update {
                    it.copy(
                        cycleNumber = p.cycleNumber,
                        activePhase = "scan",
                        phases = it.phases.mapValues { (k, _) ->
                            if (k == "scan") PhaseState("active") else PhaseState()
                        },
                        lastSeq = newSeq,
                    )
                }
                appendLog("--- Scan #${p.cycleNumber} started ---", newSeq)
            }
            "scan_completed" -> {
                val idle = p.issuesProcessed == 0
                _ui.update {
                    it.copy(
                        nextScanAt = p.nextScanAt,
                        activePhase = null,
                        phases = it.phases.mapValues { (_, v) ->
                            when {
                                v.status == "active" -> v.copy(status = "ok")
                                idle && v.status == "pending" -> v.copy(status = "skipped")
                                else -> v
                            }
                        },
                        lastSeq = newSeq,
                    )
                }
                appendLog("--- Scan #${p.cycleNumber} completed ---", newSeq)
                // A failed phase means that there was an issue, e.g. at the session limit.
                if (idle && _ui.value.phases.values.none { it.status == "failed" }) {
                    appendLog(
                        "no matching issues — skipping remaining stages",
                        newSeq,
                    )
                }
            }
            "scan_failed" -> {
                _ui.update {
                    it.copy(
                        nextScanAt = p.nextScanAt,
                        activePhase = null,
                        phases = it.phases.mapValues { (_, v) ->
                            if (v.status == "active") v.copy(status = "failed") else v
                        },
                        lastSeq = newSeq,
                    )
                }
                appendLog("--- Scan #${p.cycleNumber} failed ---", newSeq)
            }
            "scan_stopped" -> {
                markStopped()
                appendLog("--- Scan stopped ---", newSeq)
            }
        }
    }

    private fun handleIssue(p: ScanProgressPayload.Issue, newSeq: Long) {
        val phase = stepToPhase(p.step)
        val newPhaseStatus = when (p.status) {
            "started" -> "active"
            "ok" -> "ok"
            "failed" -> "failed"
            else -> "pending"
        }
        _ui.update { ui ->
            val phases = ui.phases.toMutableMap()
            phases[phase] = (phases[phase] ?: PhaseState()).copy(status = newPhaseStatus)
            val issues = ui.recentIssues.toMutableList().apply {
                add(IssueRow(p.identifier, p.title, p.step, p.status, p.error))
                if (size > 50) removeAt(0)
            }
            ui.copy(
                phases = phases,
                activePhase = if (newPhaseStatus == "active") phase else ui.activePhase,
                recentIssues = issues,
                lastSeq = newSeq,
            )
        }
        val errStr = p.error?.let { " [$it]" } ?: ""
        appendLog("${p.identifier} ${p.step} ${p.status}$errStr", newSeq)
    }

    private fun appendLog(line: String, newSeq: Long) {
        appendLogAnnotated(AnnotatedString(line), newSeq)
    }

    private fun appendLogAnnotated(line: AnnotatedString, newSeq: Long) {
        if (logRing.size >= LOG_RING_MAX) logRing.removeFirst()
        val entry = LogLine(id = nextLogId++, text = line)
        logRing.addLast(entry)
        _ui.update {
            it.copy(
                logLines = logRing.toList(),
                lastSeq = newSeq,
                newLineCount = if (it.isPausedAutoscroll) it.newLineCount + 1 else 0,
            )
        }
    }

    fun runNow() {
        viewModelScope.launch {
            try {
                val response = repository.runNow(workspaceName)
                // Update immediately from REST so the UI resets before the bus event arrives.
                _ui.update { it.copy(nextScanAt = response.next_scan_at) }
            } catch (e: ApiException) {
                if (e.code == 404) markStopped()
            } catch (_: Exception) {
                // Repository already emitted an AutoScanUiEvent.Error.
            }
        }
    }

    fun stop() {
        viewModelScope.launch {
            try {
                repository.stopScan(workspaceName)
                markStopped()
            } catch (e: ApiException) {
                if (e.code == 404) markStopped()
            } catch (_: Exception) {
                // Repository already emitted an AutoScanUiEvent.Error.
            }
        }
    }

    private fun markStopped() {
        _ui.update { it.copy(stopped = true, nextScanAt = null, activePhase = null) }
    }

    fun setPaused(paused: Boolean) {
        _ui.update { it.copy(isPausedAutoscroll = paused, newLineCount = if (paused) it.newLineCount else 0) }
    }

    fun resumeAutoscroll() {
        _ui.update { it.copy(isPausedAutoscroll = false, newLineCount = 0) }
    }

    override fun onCleared() {
        super.onCleared()
        streamJob?.cancel()
    }
}
