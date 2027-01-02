package com.mobaide.app.ui.terminal.git

import androidx.lifecycle.SavedStateHandle
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.mobaide.app.data.network.dto.GitJobResponse
import com.mobaide.app.data.network.dto.GitPullRequest
import com.mobaide.app.data.network.dto.GitStatusEntry
import com.mobaide.app.data.network.dto.GitStatusResponse
import com.mobaide.app.data.network.dto.SessionResponse
import com.mobaide.app.data.repository.GitCapabilities
import com.mobaide.app.data.repository.GitRepository
import com.mobaide.app.data.repository.SessionGitException
import com.mobaide.app.data.repository.SessionGitJobLoad
import com.mobaide.app.data.repository.SessionGitStatusLoad
import com.mobaide.app.data.repository.SessionRepository
import com.mobaide.app.notifications.AppForegroundTracker
import com.mobaide.app.notifications.ForegroundSessionTracker
import dagger.hilt.android.lifecycle.HiltViewModel
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.channels.BufferOverflow
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.filterNotNull
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.flatMapLatest
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.onCompletion
import kotlinx.coroutines.flow.onEach
import kotlinx.coroutines.flow.onStart
import kotlinx.coroutines.flow.receiveAsFlow
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull
import javax.inject.Inject

@HiltViewModel
class GitChangesViewModel @Inject constructor(
    private val savedStateHandle: SavedStateHandle,
    private val gitRepository: GitRepository,
    sessionRepository: SessionRepository,
    appForegroundTracker: AppForegroundTracker,
    private val foregroundSessionTracker: ForegroundSessionTracker,
) : ViewModel() {

    val sessionId: String = savedStateHandle.get<String>("sessionId").orEmpty()

    private val sessionRow: StateFlow<SessionResponse?> =
        sessionRepository.observeSessionList()
            .map { sessions -> sessions.firstOrNull { it.session_id == sessionId } }
            .stateIn(viewModelScope, SharingStarted.Eagerly, null)

    private val refreshRequests = MutableSharedFlow<Unit>(
        extraBufferCapacity = 1,
        onBufferOverflow = BufferOverflow.DROP_OLDEST,
    )
    private val manualRefreshing = MutableStateFlow(false)
    private val capabilities = MutableStateFlow(GitCapabilities.NONE)
    private val selectedKeys = MutableStateFlow<Set<String>>(emptySet())
    private val selecting = MutableStateFlow(false)
    private val busy = MutableStateFlow(false)

    /** Re-seeds the poll's etag cache each time the screen resubscribes. */
    private var lastStatus: GitStatusResponse? = null

    private val loads: Flow<SessionGitStatusLoad> =
        gitRepository.observeSessionGitStatus(
            sessionId = sessionId,
            workspaceName = { sessionRow.value?.workspace_name },
            foreground = appForegroundTracker.isForeground,
            refreshRequests = refreshRequests,
            initial = { lastStatus },
        ).onStart {
            manualRefreshing.value = false
            loadCapabilities()
        }
            .onEach { load ->
                load.cached?.let { status ->
                    lastStatus = status
                    pruneSelection(status)
                }
                if (load.manual) manualRefreshing.value = false
            }
            .onCompletion { manualRefreshing.value = false }

    private val selection: Flow<Pair<Set<String>, Boolean>> =
        combine(selectedKeys, selecting) { keys, entering -> keys to entering }

    // The fetch / pull / push this screen follows. Adopted from wherever it
    // surfaces — this screen's own start, a socket frame for a job another
    // client started, or the id a `409 job_running` names — and let go of by
    // dismissing its result; the dismissed id is remembered so a late frame
    // does not re-adopt it. Shared eagerly: the poll it drives is bounded by
    // the job's own lifetime and gated on the app being foregrounded, and the
    // auto-dismiss below needs the same feed without starting a second poll.
    private val activeJobId = MutableStateFlow<String?>(null)
    private var dismissedJobId: String? = null
    private var startingSync = false
    /** The start answer, so the feed's first frame costs no request. */
    private var seededJob: GitJobResponse? = null

    @OptIn(ExperimentalCoroutinesApi::class)
    private val jobBanner: StateFlow<GitJobBanner?> =
        activeJobId.flatMapLatest { jobId ->
            if (jobId == null) {
                flowOf(null)
            } else {
                gitRepository.observeSessionGitJob(
                    sessionId = sessionId,
                    jobId = jobId,
                    foreground = appForegroundTracker.isForeground,
                    initial = { seededJob?.takeIf { it.job_id == jobId } },
                ).map { load ->
                    when (load) {
                        is SessionGitJobLoad.Loaded -> GitJobBanner(jobId, load.job)
                        is SessionGitJobLoad.Failed -> GitJobBanner(jobId, load.cached)
                        SessionGitJobLoad.Lost -> GitJobBanner(jobId, null, lost = true)
                    }
                }.onStart { emit(GitJobBanner(jobId, seededJob?.takeIf { it.job_id == jobId })) }
            }
        }.stateIn(viewModelScope, SharingStarted.Eagerly, null)

    private val activity: Flow<Pair<Boolean, GitJobBanner?>> =
        combine(busy, jobBanner) { inFlight, banner -> inFlight to banner }

    val uiState: StateFlow<GitChangesUiState> =
        combine(loads, manualRefreshing, capabilities, selection, activity) {
            load, refreshing, caps, (selected, entering), (inFlight, banner) ->
            toUiState(load, refreshing, caps, selected, entering, inFlight, banner)
        }.stateIn(
            viewModelScope,
            SharingStarted.WhileSubscribed(5_000),
            GitChangesUiState.Loading,
        )

    private val _discardPrompt = MutableStateFlow<DiscardPrompt?>(null)
    val discardPrompt: StateFlow<DiscardPrompt?> = _discardPrompt.asStateFlow()

    /** The resolved path whose *Restore conflict…* awaits confirmation. */
    private val _restorePrompt = MutableStateFlow<String?>(null)
    val restorePrompt: StateFlow<String?> = _restorePrompt.asStateFlow()

    private val _commitSheet = MutableStateFlow<CommitSheetState?>(null)
    val commitSheet: StateFlow<CommitSheetState?> = _commitSheet.asStateFlow()

    private val _syncSheet = MutableStateFlow<SyncSheetState?>(null)
    val syncSheet: StateFlow<SyncSheetState?> = _syncSheet.asStateFlow()

    private val _rebaseSheet = MutableStateFlow<RebaseSheetState?>(null)
    val rebaseSheet: StateFlow<RebaseSheetState?> = _rebaseSheet.asStateFlow()

    /** Skip or Abort waiting for its confirmation. */
    private val _rebasePrompt = MutableStateFlow<RebasePromptStep?>(null)
    val rebasePrompt: StateFlow<RebasePromptStep?> = _rebasePrompt.asStateFlow()

    private val _events = Channel<GitChangesEvent>(Channel.BUFFERED)
    val events: Flow<GitChangesEvent> = _events.receiveAsFlow()

    init {
        // Entered from the terminal menu's Commit… or Fetch / Pull / Push…: the
        // sheet opens over the list. Consumed once, so a restored screen does
        // not reopen it.
        if (savedStateHandle.get<Boolean>("commit") == true) {
            savedStateHandle["commit"] = false
            openCommit()
        }
        if (savedStateHandle.get<Boolean>("sync") == true) {
            savedStateHandle["sync"] = false
            openSync()
        }
        if (savedStateHandle.get<Boolean>("rebase") == true) {
            savedStateHandle["rebase"] = false
            openRebase()
        }
        viewModelScope.launch {
            gitRepository.observeSessionGitJobFrames(sessionId).collect { job ->
                if (job.job_id != dismissedJobId && job.job_id != activeJobId.value) {
                    seededJob = job
                    activeJobId.value = job.job_id
                }
            }
        }
        // A successful job clears its own banner; a failure stays until
        // dismissed, because its follow-ups live behind it.
        viewModelScope.launch {
            jobBanner.collectLatest { banner ->
                val job = banner?.job ?: return@collectLatest
                if (job.running || job.ok != true) return@collectLatest
                delay(JOB_RESULT_DISMISS_MS)
                if (activeJobId.value == banner.jobId) dismissJobResult()
            }
        }
    }

    fun openSync() {
        _syncSheet.value = SyncSheetState()
    }

    fun closeSync() {
        if (_syncSheet.value?.starting == true) return
        _syncSheet.value = null
    }

    /** The sheet's plain rows: fetch, a fast-forward pull, a push without force. */
    fun startSync(op: String) = launchSync(op, GitPullRequest.MODE_FF_ONLY, force = false)

    fun requestFollowUp(followUp: SyncFollowUp) {
        _syncSheet.update { it?.copy(pendingFollowUp = followUp) }
    }

    fun dismissFollowUp() {
        _syncSheet.update { it?.copy(pendingFollowUp = null) }
    }

    fun confirmFollowUp() {
        val followUp = _syncSheet.value?.pendingFollowUp ?: return
        _syncSheet.update { it?.copy(pendingFollowUp = null) }
        when (followUp) {
            SyncFollowUp.PullRebase ->
                launchSync(GitJobResponse.OP_PULL, GitPullRequest.MODE_REBASE, force = false)
            SyncFollowUp.PullMerge ->
                launchSync(GitJobResponse.OP_PULL, GitPullRequest.MODE_MERGE, force = false)
            SyncFollowUp.ForcePush ->
                launchSync(GitJobResponse.OP_PUSH, GitPullRequest.MODE_FF_ONLY, force = true)
        }
    }

    fun cancelSync() {
        val jobId = activeJobId.value ?: return
        viewModelScope.launch {
            try {
                gitRepository.cancelSessionGitJob(sessionId, jobId)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                _events.send(GitChangesEvent.ShowMessage(mutationErrorCopy(e)))
            }
        }
    }

    fun dismissJobResult() {
        dismissedJobId = activeJobId.value
        activeJobId.value = null
    }

    // Guarded synchronously, before the coroutine: two taps in one frame would
    // otherwise both pass and the second answers `job_running` for the user's
    // own job.
    private fun launchSync(op: String, pullMode: String, force: Boolean) {
        if (startingSync) return
        startingSync = true
        _syncSheet.update { it?.copy(starting = true, error = null) }
        viewModelScope.launch {
            try {
                val job = gitRepository.startSessionGitJob(sessionId, op, pullMode, force)
                seededJob = job
                dismissedJobId = null
                activeJobId.value = job.job_id
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                // Another client got there first: follow its job instead of failing.
                val running = (e as? SessionGitException.GitError)
                    ?.takeIf { it.code == SessionGitException.CODE_JOB_RUNNING }
                    ?.detailMessage
                    ?.takeIf { it.isNotEmpty() }
                if (running != null) {
                    seededJob = null
                    dismissedJobId = null
                    activeJobId.value = running
                }
                val copy = mutationErrorCopy(e)
                if (_syncSheet.value != null) {
                    _syncSheet.update { it?.copy(error = copy) }
                } else {
                    _events.send(GitChangesEvent.ShowMessage(copy))
                }
            } finally {
                startingSync = false
                _syncSheet.update { it?.copy(starting = false) }
            }
        }
    }

    fun refresh() {
        // A pull on a finished feed (old agent, session gone) has nobody to
        // answer it; arming the indicator then would leave it spinning.
        if (refreshRequests.subscriptionCount.value > 0) manualRefreshing.value = true
        refreshRequests.tryEmit(Unit)
        loadCapabilities()
    }

    /** Asks again for what the computer refused during a block; an open commit sheet keeps its text. */
    fun onAccessRestored() {
        refresh()
        if (_commitSheet.value?.context is CommitContextState.Failed) loadCommitContext()
    }

    fun onEntryClick(entry: GitStatusEntry) {
        val ready = uiState.value as? GitChangesUiState.Ready
        if (ready != null && ready.inSelectionMode) {
            keyFor(ready, entry)?.let(::toggleSelection)
            return
        }
        viewModelScope.launch {
            _events.send(
                if (ready != null && opensResolver(entry, ready.capabilities)) {
                    GitChangesEvent.OpenConflict(sessionId, entry.path)
                } else {
                    GitChangesEvent.OpenDiff(sessionId, entry, diffScopeFor(entry))
                },
            )
        }
    }

    /** A message another screen left for this one: a resolved conflict's outcome. */
    fun showMessage(text: String) {
        viewModelScope.launch { _events.send(GitChangesEvent.ShowMessage(text)) }
        refreshRequests.tryEmit(Unit)
    }

    fun requestRestore(path: String) {
        _restorePrompt.value = path
    }

    fun dismissRestore() {
        _restorePrompt.value = null
    }

    fun confirmRestore() {
        val path = _restorePrompt.value ?: return
        _restorePrompt.value = null
        if (busy.value) return
        viewModelScope.launch {
            busy.value = true
            try {
                gitRepository.restoreSessionConflict(sessionId, path)
                _events.send(GitChangesEvent.ShowMessage(restoredNotice(path)))
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                _events.send(GitChangesEvent.ShowMessage(mutationErrorCopy(e)))
            } finally {
                refreshRequests.tryEmit(Unit)
                busy.value = false
            }
        }
    }

    fun onEntryLongClick(entry: GitStatusEntry) {
        val ready = uiState.value as? GitChangesUiState.Ready ?: return
        if (!rowActions(entry, ready.capabilities).any) return
        keyFor(ready, entry)?.let(::toggleSelection)
    }

    fun toggleSelection(key: String) {
        selectedKeys.update { if (key in it) it - key else it + key }
    }

    /** The top bar's Select: the checkboxes appear before anything is ticked. */
    fun enterSelection() {
        selecting.value = true
    }

    fun clearSelection() {
        selecting.value = false
        selectedKeys.value = emptySet()
    }

    fun stage(entries: List<GitStatusEntry>) = mutate(entries) {
        gitRepository.stageSessionPaths(sessionId, pathsFor(entries))
    }

    fun unstage(entries: List<GitStatusEntry>) = mutate(entries) {
        gitRepository.unstageSessionPaths(sessionId, pathsFor(entries))
    }

    fun requestDiscard(entries: List<GitStatusEntry>) {
        if (entries.isNotEmpty()) _discardPrompt.value = DiscardPrompt(entries)
    }

    fun dismissDiscard() {
        _discardPrompt.value = null
    }

    // One request per scope: a selection can mix modified and untracked
    // files, and the route takes one scope at a time.
    fun confirmDiscard() {
        val prompt = _discardPrompt.value ?: return
        _discardPrompt.value = null
        mutate(prompt.entries) {
            val byScope = prompt.entries.groupBy(::discardScopeFor)
            for ((scope, entries) in byScope) {
                gitRepository.discardSessionPaths(sessionId, pathsFor(entries), scope)
            }
        }
    }

    fun stageSelection() = stage(selectionSubsets().stage)

    fun unstageSelection() = unstage(selectionSubsets().unstage)

    fun discardSelection() = requestDiscard(selectionSubsets().discard)

    fun openCommit() {
        _commitSheet.value = CommitSheetState()
        loadCommitContext()
    }

    private fun loadCommitContext() {
        viewModelScope.launch {
            val context = try {
                val response = gitRepository.sessionCommitContext(sessionId)
                CommitContextState.Ready(response.author, response.head)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                CommitContextState.Failed(mutationErrorCopy(e))
            }
            _commitSheet.update { sheet -> sheet?.copy(context = context) }
        }
    }

    fun closeCommit() {
        if (_commitSheet.value?.committing == true) return
        _commitSheet.value = null
    }

    fun commit(summary: String, description: String, amend: Boolean, noVerify: Boolean) {
        if (busy.value) return
        val message = composeCommitMessage(summary, description)
        if (message.isBlank()) return
        viewModelScope.launch {
            busy.value = true
            _commitSheet.update { it?.copy(committing = true, error = null) }
            try {
                val result = gitRepository.commitSession(sessionId, message, amend, noVerify)
                _commitSheet.value = null
                _events.send(GitChangesEvent.ShowMessage(commitNotice(result)))
                refreshRequests.tryEmit(Unit)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                val output = (e as? SessionGitException.GitError)
                    ?.takeIf { it.code == SessionGitException.CODE_HOOK_FAILED }
                    ?.detailMessage
                _commitSheet.update {
                    it?.copy(committing = false, error = CommitError(mutationErrorCopy(e), output))
                }
            } finally {
                busy.value = false
            }
        }
    }

    /**
     * A workspace-backed session picks from the workspace's branches; any other
     * session — or a list that fails to load — types the ref. Reached straight
     * from the terminal menu, the session row may not have landed yet, so it
     * is waited for briefly.
     */
    fun openRebase() {
        _rebaseSheet.value = RebaseSheetState(targets = RebaseTargetsState.Loading)
        viewModelScope.launch {
            val workspaceName = withTimeoutOrNull(SESSION_ROW_WAIT_MS) {
                sessionRow.filterNotNull().first()
            }?.workspace_name
            val targets = if (workspaceName == null) {
                RebaseTargetsState.Typed
            } else {
                try {
                    RebaseTargetsState.Ready(gitRepository.listGitItems(workspaceName))
                } catch (e: CancellationException) {
                    throw e
                } catch (_: Exception) {
                    RebaseTargetsState.Typed
                }
            }
            _rebaseSheet.update { it?.copy(targets = targets) }
        }
    }

    fun closeRebase() {
        if (_rebaseSheet.value?.starting == true) return
        _rebaseSheet.value = null
    }

    fun startRebase(onto: String) {
        val target = onto.trim()
        if (target.isEmpty() || busy.value) return
        // The branch is read before the call: HEAD is detached while a rebase runs.
        val branch = rebasedBranch((uiState.value as? GitChangesUiState.Ready)?.repo)
        busy.value = true
        _rebaseSheet.update { it?.copy(starting = true, error = null) }
        viewModelScope.launch {
            try {
                val result = gitRepository.rebaseSession(sessionId, target)
                _rebaseSheet.value = null
                _events.send(GitChangesEvent.ShowMessage(rebaseOutcomeNotice(result, branch, target)))
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                _rebaseSheet.update {
                    it?.copy(starting = false, error = CommitError(rebaseErrorCopy(e), rebaseErrorOutput(e)))
                }
            } finally {
                busy.value = false
                refreshRequests.tryEmit(Unit)
            }
        }
    }

    fun continueRebase() = runRebaseStep(GitRepository.REBASE_CONTINUE)

    fun requestRebaseStep(step: RebasePromptStep) {
        _rebasePrompt.value = step
    }

    fun dismissRebaseStep() {
        _rebasePrompt.value = null
    }

    fun confirmRebaseStep() {
        val step = _rebasePrompt.value ?: return
        _rebasePrompt.value = null
        runRebaseStep(
            when (step) {
                RebasePromptStep.Skip -> GitRepository.REBASE_SKIP
                RebasePromptStep.Abort -> GitRepository.REBASE_ABORT
            },
        )
    }

    private fun runRebaseStep(step: String) {
        if (busy.value) return
        val branch = rebasedBranch((uiState.value as? GitChangesUiState.Ready)?.repo)
        busy.value = true
        viewModelScope.launch {
            try {
                val result = gitRepository.stepSessionRebase(sessionId, step)
                _events.send(GitChangesEvent.ShowMessage(rebaseOutcomeNotice(result, branch, null)))
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                _events.send(GitChangesEvent.ShowMessage(rebaseErrorCopy(e)))
            } finally {
                busy.value = false
                refreshRequests.tryEmit(Unit)
            }
        }
    }

    /** Stage a fixed conflict; the agent refuses a file that still holds markers. */
    fun resolve(entry: GitStatusEntry) = stage(listOf(entry))

    fun holdWatch() = foregroundSessionTracker.holdWatch(sessionId)

    fun releaseWatch() = foregroundSessionTracker.releaseWatch(sessionId)

    /**
     * One mutation at a time; on success the ticked rows are forgotten and
     * the feed re-reads the working tree at once — the agent's `git.changed`
     * echo would do the same a moment later through the etag path.
     */
    private fun mutate(entries: List<GitStatusEntry>, block: suspend () -> Unit) {
        if (entries.isEmpty() || busy.value) return
        viewModelScope.launch {
            busy.value = true
            try {
                block()
                val ready = uiState.value as? GitChangesUiState.Ready
                if (ready != null && selectedKeys.value.isNotEmpty()) {
                    // One lookup table, not an indexOf per entry: "Stage all" on a
                    // 5 000-row section would otherwise cost 25 M data-class
                    // comparisons on the main thread.
                    val keyByEntry = ready.sections
                        .flatMap { section -> section.entries.zip(section.keys) }
                        .toMap()
                    val done = entries.mapNotNull(keyByEntry::get).toSet()
                    selectedKeys.update { it - done }
                }
                // Selection mode ends with the last ticked row, whichever way
                // it was entered (top-bar Select or long-press).
                if (selectedKeys.value.isEmpty()) selecting.value = false
                refreshRequests.tryEmit(Unit)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                _events.send(GitChangesEvent.ShowMessage(mutationErrorCopy(e)))
                refreshRequests.tryEmit(Unit)
            } finally {
                busy.value = false
            }
        }
    }

    /**
     * Ticked rows that vanished with a refresh are dropped from the source
     * flow itself, not only from the projected state: a stale key would keep
     * the selection bar open at "0 selected" after the next action and
     * re-tick the row if the same key came back (iOS and web prune the same way).
     */
    private fun pruneSelection(status: GitStatusResponse) {
        if (selectedKeys.value.isEmpty()) return
        val live = sectionsFor(status).flatMapTo(hashSetOf()) { it.keys }
        selectedKeys.update { keys -> if (keys.all { it in live }) keys else keys.intersect(live) }
    }

    private fun selectionSubsets(): SelectionSubsets {
        val ready = uiState.value as? GitChangesUiState.Ready ?: return SelectionSubsets()
        return selectionSubsets(ready.sections, ready.selectedKeys, ready.capabilities)
    }

    private fun keyFor(ready: GitChangesUiState.Ready, entry: GitStatusEntry): String? {
        for (section in ready.sections) {
            val index = section.entries.indexOf(entry)
            if (index >= 0) return section.keys[index]
        }
        return null
    }

    private fun loadCapabilities() {
        viewModelScope.launch {
            try {
                capabilities.value = gitRepository.gitCapabilities()
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
                // An unreadable probe keeps the read-only viewer; the poll's
                // own failure state reports the connection problem.
            }
        }
    }

    private fun toUiState(
        load: SessionGitStatusLoad,
        refreshing: Boolean,
        caps: GitCapabilities,
        selected: Set<String>,
        entering: Boolean,
        inFlight: Boolean,
        banner: GitJobBanner?,
    ): GitChangesUiState =
        when (load) {
            is SessionGitStatusLoad.Loaded ->
                fromStatus(load.status, refreshing, null, caps, selected, entering, inFlight, banner)
            is SessionGitStatusLoad.Failed -> when (val error = load.error) {
                is SessionGitException.AgentOutdated -> GitChangesUiState.AgentOutdated
                is SessionGitException.SessionGone -> GitChangesUiState.SessionGone
                else -> {
                    val cached = load.cached
                    when {
                        // Retry with nothing cached: show progress rather than the
                        // unchanged Error, which StateFlow would dedupe into silence.
                        cached == null && refreshing -> GitChangesUiState.Loading
                        cached == null -> GitChangesUiState.Error(sessionGitErrorCopy(error))
                        else -> fromStatus(
                            cached,
                            refreshing = refreshing,
                            staleError = sessionGitErrorCopy(error),
                            caps = caps,
                            selected = selected,
                            entering = entering,
                            inFlight = inFlight,
                            banner = banner,
                        )
                    }
                }
            }
        }

    private fun fromStatus(
        status: GitStatusResponse,
        refreshing: Boolean,
        staleError: String?,
        caps: GitCapabilities,
        selected: Set<String>,
        entering: Boolean,
        inFlight: Boolean,
        banner: GitJobBanner?,
    ): GitChangesUiState {
        val repo = status.repo
        val reason = status.unavailable_reason
        if (repo == null || reason != null) {
            return GitChangesUiState.Unavailable(
                reason ?: GitStatusResponse.UNAVAILABLE_NOT_A_REPO,
                status.cwd,
            )
        }
        val sections = sectionsFor(status)
        // The source flow is pruned as each body lands (`pruneSelection`); the
        // intersection here only covers the one emission in between.
        val live = sections.flatMapTo(mutableSetOf()) { it.keys }
        return GitChangesUiState.Ready(
            status = status,
            repo = repo,
            sections = sections,
            refreshing = refreshing,
            staleError = staleError,
            capabilities = caps,
            selectedKeys = if (selected.all { it in live }) selected else selected.intersect(live),
            selecting = entering,
            // While a job owns the repository the agent answers `job_running`
            // to every write; Cancel, refresh and the Sync button stay live.
            busy = inFlight || banner?.running == true,
            job = banner,
        )
    }

    private companion object {
        const val SESSION_ROW_WAIT_MS = 2_000L
    }
}
