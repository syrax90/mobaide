package com.mobaide.app.ui.terminal

import android.view.inputmethod.InputMethodManager
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.scaleIn
import androidx.compose.animation.scaleOut
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.exclude
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.ime
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.systemBars
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Circle
import androidx.compose.material.icons.filled.KeyboardArrowDown
import androidx.compose.material.icons.filled.Menu
import androidx.compose.material3.Badge
import androidx.compose.material3.BadgedBox
import androidx.compose.material3.DrawerValue
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.rememberDrawerState
import com.mobaide.app.ui.securechannel.OnAccessRestored
import com.mobaide.app.ui.securechannel.reconnectingText
import com.mobaide.app.ui.securechannel.sessionNoticeShows
import com.mobaide.app.ui.theme.pixel
import com.mobaide.app.ui.theme.PxDarkRule
import com.mobaide.app.ui.theme.PxDarkSurface
import com.mobaide.app.ui.theme.PxDarkText
import com.mobaide.app.ui.theme.chromeCaps
import com.mobaide.app.data.repository.SwitchDestination
import com.mobaide.app.ui.common.pixel.PixelFab
import com.mobaide.app.ui.common.pixel.PixelIconButton
import com.mobaide.app.ui.common.pixel.PixelStatusDot
import com.mobaide.app.ui.common.pixel.pixelFrame
import com.mobaide.app.ui.common.pixel.PixelScaffold
import androidx.compose.material3.SmallFloatingActionButton
import com.mobaide.app.ui.common.pixel.PixelSnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
import com.mobaide.app.ui.common.pixel.PixelTopBar
import com.mobaide.app.ui.sessions.panel.SessionsDrawer
import com.mobaide.app.ui.sessions.panel.PanelStopTarget
import com.mobaide.app.ui.sessions.panel.SessionsPanel
import com.mobaide.app.ui.sessions.panel.SessionsPanelEvent
import com.mobaide.app.ui.sessions.panel.SessionsPanelViewModel
import com.mobaide.app.ui.sessions.panel.StopSessionDialog
import com.mobaide.app.ui.sessions.panel.edgeSwipeToOpen
import com.mobaide.app.ui.sessions.sessionKindLabel
import com.mobaide.app.ui.sessions.sessionStateColor
import com.mobaide.app.ui.sessions.sessionTitle
import com.mobaide.app.ui.sessions.worktreeInUse
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalView
import com.mobaide.app.ui.chat.openExternalLink
import com.mobaide.app.ui.preview.PreviewHost
import com.mobaide.app.ui.preview.PreviewMenuItem
import com.mobaide.app.ui.preview.PreviewViewModel
import com.mobaide.app.ui.preview.rememberPreviewState
import com.mobaide.app.ui.theme.ChromeFontFamily
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.mobaide.app.ui.voice.VoiceViewModel
import com.mobaide.app.ui.voice.rememberVoiceComposerSlots
import androidx.hilt.navigation.compose.hiltViewModel
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.withResumed
import androidx.lifecycle.compose.LifecycleEventEffect
import androidx.lifecycle.compose.currentStateAsState
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.mobaide.app.ui.theme.TerminalBackground
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull

/** Ceiling on how long a shortcut-sheet snackbar may hold the shared
 *  userMessages collector. Deliberately past Android's largest "Time to take
 *  action" accessibility timeout (2 min), which `SnackbarDuration.toMillis`
 *  honours: a smaller bound would cut those users' messages short while the
 *  host is alive and well. This is a stranded-collector backstop, not a
 *  duration control, so it must never be the thing that ends a snackbar. */
private const val SHEET_SNACKBAR_TIMEOUT_MS = 130_000L

/** The terminal's fade-out before a stop hand-off, and the next one's fade-in. */
private const val STOP_HAND_OFF_FADE_MS = 250

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun TerminalScreen(
    viewModel: TerminalViewModel,
    voiceViewModel: VoiceViewModel,
    onBack: () -> Unit,
    onSessionEnded: () -> Unit = onBack,
    panelViewModel: SessionsPanelViewModel = hiltViewModel(),
    onSwitchSession: (sessionId: String) -> Unit = {},
    /** Replaces this terminal with [sessionId] under the still-open drawer,
     *  after this terminal's own session was stopped from the panel. */
    onSwitchAfterStop: (sessionId: String, stoppedSessionId: String) -> Unit = { id, _ -> onSwitchSession(id) },
    /** Set when this terminal is the target of such a hand-off. */
    stoppedSessionId: String? = null,
    /** Opens the create wizard on this agent, at the mode step in [workspace] when given. */
    onCreateSession: (workspace: String?) -> Unit = {},
    onOpenGitChanges: () -> Unit = {},
    onOpenGitCommit: () -> Unit = {},
    onOpenGitSync: () -> Unit = {},
    onOpenGitBranches: (workspaceName: String) -> Unit = {},
    onOpenGitRebase: () -> Unit = {},
    /** Shown under the connection pill while the stream is not live: the steps of a computer that refuses this device. */
    connectionNotice: @Composable () -> Unit = {},
    onOpenAgentSettings: () -> Unit = {},
    previewViewModel: PreviewViewModel = hiltViewModel(),
) {
    val sessionState by viewModel.sessionState.collectAsStateWithLifecycle()
    val previewState = rememberPreviewState(previewViewModel)
    val sessionCwd by viewModel.sessionCwd.collectAsStateWithLifecycle()
    val sessionWorkspaceName by viewModel.sessionWorkspaceName.collectAsStateWithLifecycle()
    val gitCommitAvailable by viewModel.gitCommitAvailable.collectAsStateWithLifecycle()
    val gitSyncAvailable by viewModel.gitSyncAvailable.collectAsStateWithLifecycle()
    val gitBranchesAvailable by viewModel.gitBranchesAvailable.collectAsStateWithLifecycle()
    val gitRebaseAvailable by viewModel.gitRebaseAvailable.collectAsStateWithLifecycle()
    val isConnected by viewModel.isConnected.collectAsStateWithLifecycle()
    val connectionState by viewModel.connectionState.collectAsStateWithLifecycle()
    val followMode by viewModel.followMode.collectAsStateWithLifecycle()
    val unreadRows by viewModel.unreadRows.collectAsStateWithLifecycle()
    val inputText by viewModel.inputText.collectAsStateWithLifecycle()
    val requestInputFocus by viewModel.requestInputFocus.collectAsStateWithLifecycle()
    val templates by viewModel.templates.collectAsStateWithLifecycle()
    val templatesLoading by viewModel.templatesLoading.collectAsStateWithLifecycle()
    val displayConfig by viewModel.displayConfig.collectAsStateWithLifecycle()
    val sessionKind by viewModel.sessionKind.collectAsStateWithLifecycle()
    val headerLabel by viewModel.headerLabel.collectAsStateWithLifecycle()
    val composerVisible by viewModel.composerVisible.collectAsStateWithLifecycle()
    val shortcutRecents by viewModel.shortcutRecents.collectAsStateWithLifecycle()
    val savedShortcuts by viewModel.savedShortcutsForKind.collectAsStateWithLifecycle()
    var showFullScreenInput by remember { mutableStateOf(false) }
    var showTemplatesPicker by remember { mutableStateOf(false) }
    var showShortcutPicker by remember { mutableStateOf(false) }
    var showSaveTemplateDialog by remember { mutableStateOf(false) }
    var renameShortcutTarget by remember { mutableStateOf<SavedShortcutUi?>(null) }
    var terminalKeyboardRequest by remember { mutableStateOf(false) }
    val snackbarHostState = remember { SnackbarHostState() }
    val shortcutSheetSnackbarHostState = remember { SnackbarHostState() }
    val panelState by panelViewModel.uiState.collectAsStateWithLifecycle()
    val drawerState = rememberDrawerState(if (stoppedSessionId != null) DrawerValue.Open else DrawerValue.Closed)
    val drawerScope = rememberCoroutineScope()
    var stopTarget by remember { mutableStateOf<PanelStopTarget?>(null) }
    // Set while the panel hands the selection from this stopped session to the
    // next one, before the terminals swap.
    var handOff by remember { mutableStateOf<StopHandOff?>(null) }
    // Saveable so returning to this entry from a pushed screen does not replay it.
    var fadeInDone by rememberSaveable { mutableStateOf(stoppedSessionId == null) }
    val terminalAlpha = remember { Animatable(if (fadeInDone) 1f else 0f) }
    LaunchedEffect(Unit) {
        if (!fadeInDone) {
            terminalAlpha.animateTo(1f, tween(STOP_HAND_OFF_FADE_MS))
            fadeInDone = true
        }
    }
    val lifecycle = LocalLifecycleOwner.current.lifecycle

    LaunchedEffect(viewModel) {
        viewModel.sessionEnded.collect { onSessionEnded() }
    }
    OnAccessRestored {
        viewModel.onAccessRestored()
        voiceViewModel.onAccessRestored()
    }

    val voice = rememberVoiceComposerSlots(
        voiceViewModel,
        sessionKind = sessionKind,
        onTranscript = viewModel::insertTranscript,
        // Launched, not awaited: a suspended showSnackbar would hold back the
        // next transcript.
        onNotice = { notice -> drawerScope.launch { snackbarHostState.showSnackbar(notice) } },
    )
    val micButton = voice.micButton
    val dictationBar = voice.dictationBar

    LaunchedEffect(panelViewModel) {
        panelViewModel.events.collect { event ->
            when (event) {
                // `sessionEnded` never fires for a session this screen has seen
                // alive, so leaving the stopped one on screen is done here: for
                // the nearest open session, or the list when none is left.
                is SessionsPanelEvent.Stopped -> if (event.sessionId == viewModel.sessionId) {
                    viewModel.markEndedByUser()
                    val next = event.nextSessionId
                    if (next == null) {
                        onSessionEnded()
                    } else {
                        // The panel moves its selection while this terminal fades
                        // out, then the terminals swap. Leaving this screen
                        // meanwhile disposes the scope and drops the swap.
                        handOff = StopHandOff(stoppedId = event.sessionId, nextId = next)
                        drawerScope.launch {
                            terminalAlpha.animateTo(0f, tween(STOP_HAND_OFF_FADE_MS))
                            lifecycle.withResumed {
                                if (drawerState.isOpen) onSwitchAfterStop(next, event.sessionId) else onSwitchSession(next)
                            }
                        }
                    }
                } else {
                    // Launched, not awaited: a suspended showSnackbar would hold
                    // back the next event until this one is dismissed.
                    drawerScope.launch { snackbarHostState.showSnackbar("Session stopped") }
                }
                is SessionsPanelEvent.StopFailed -> {
                    viewModel.noteReviewError()
                    drawerScope.launch { snackbarHostState.showSnackbar(event.message) }
                }
                // The drawer would cover the snackbar, and the user stays on this screen.
                is SessionsPanelEvent.SwitchFailed -> {
                    drawerScope.launch { drawerState.close() }
                    drawerScope.launch { snackbarHostState.showSnackbar(event.message) }
                }
            }
        }
    }

    LaunchedEffect(Unit) {
        // The Scaffold host sits behind the shortcut sheet's window and scrim,
        // so while that sheet is up its own save/remove failures would never be
        // seen. Route each message to whichever host is actually on top.
        viewModel.userMessages.collect { message ->
            if (showShortcutPicker) {
                // Backstop only. The sheet's own onDispose covers the reachable
                // case (host owns a snackbar, then the sheet goes away); the
                // read above and this suspend are one uninterrupted main-thread
                // run, so nothing can currently slip between them. This bounds
                // the damage anyway, because a stranded collector silently kills
                // every later message on this screen — too sharp an edge to
                // leave resting on an ordering argument.
                withTimeoutOrNull(SHEET_SNACKBAR_TIMEOUT_MS) {
                    shortcutSheetSnackbarHostState.showSnackbar(message)
                }
            } else {
                snackbarHostState.showSnackbar(message)
            }
        }
    }

    // STOPPED→STARTED edge: screen turned back on, or the user navigated
    // back to this terminal from another screen. If the WS dropped while
    // the activity was stopped (Doze restricts network on screen-off), the
    // session-WS backoff may sit at the 30 s ceiling — without this nudge
    // the user stares at the "Reconnecting…" overlay for up to half a
    // minute. The ViewModel skips when already Live.
    LifecycleEventEffect(Lifecycle.Event.ON_START) {
        viewModel.onScreenVisible()
        previewViewModel.refresh()
    }

    // Tell the notification service which session is on screen so it suppresses
    // a redundant alert for the session the user is already viewing (alerts for
    // other sessions still fire). Cleared when this screen leaves composition.
    val view = LocalView.current
    DisposableEffect(Unit) {
        viewModel.markScreenVisible()
        onDispose {
            viewModel.markScreenHidden()
            // Leaving the session dismisses the keyboard. Hiding via the window token
            // covers both raise paths — the Compose composer and the native terminal
            // surface's InputConnection — since they share this window.
            view.context.getSystemService(InputMethodManager::class.java)
                ?.hideSoftInputFromWindow(view.windowToken, 0)
        }
    }

    // The drawer is not inset for the keyboard, so a raised IME would cover
    // its lower rows; both raise paths share this window token.
    val openDrawer = {
        view.context.getSystemService(InputMethodManager::class.java)
            ?.hideSoftInputFromWindow(view.windowToken, 0)
        drawerScope.launch { drawerState.open() }
        Unit
    }
    val closeDrawer = {
        drawerScope.launch { drawerState.close() }
        Unit
    }

    // Other agents' channels are held only while the drawer is up on a visible
    // screen: each is a socket and a token mint on that agent.
    val panelOpen = drawerState.targetValue == DrawerValue.Open
    val screenStarted = lifecycle.currentStateAsState().value.isAtLeast(Lifecycle.State.STARTED)
    LaunchedEffect(panelOpen, screenStarted) { panelViewModel.setPanelOpen(panelOpen && screenStarted) }

    val stateColor = MaterialTheme.pixel.sessionStateColor(sessionState)

    SessionsDrawer(
        drawerState = drawerState,
        drawerContent = {
            SessionsPanel(
                state = panelState,
                currentSessionId = handOff?.nextId ?: viewModel.sessionId,
                open = panelOpen,
                departingSessionId = handOff?.stoppedId ?: stoppedSessionId,
                onSelectSession = onSwitchSession,
                // Another agent's actions keep the drawer up: its header shows
                // "Connecting…" until the switch replaces this screen.
                onOpenOtherSession = { agentId, sessionId ->
                    panelViewModel.openOnAgent(agentId, SwitchDestination.Sessions, sessionId)
                },
                onStopSession = { agentId, session -> stopTarget = PanelStopTarget(agentId, session) },
                onCreateSession = { workspace ->
                    closeDrawer()
                    onCreateSession(workspace)
                },
                onCreateOnOtherAgent = { agentId, workspace ->
                    panelViewModel.openOnAgent(agentId, SwitchDestination.CreateSession(workspace))
                },
                onToggleFold = panelViewModel::toggleFold,
                onRevealGroup = panelViewModel::reveal,
                onClose = closeDrawer,
                onSetReordering = panelViewModel::setReordering,
                onReorder = panelViewModel::reorder,
            )
        },
    ) {
        PixelScaffold(
            contentWindowInsets = WindowInsets.systemBars,
            snackbarHost = {
                PixelSnackbarHost(
                    snackbarHostState,
                    // Scaffold already insets this slot by systemBars; add only the part
                    // of the keyboard that exceeds them so snackbars float above the IME.
                    modifier = Modifier
                        .windowInsetsPadding(WindowInsets.ime.exclude(WindowInsets.systemBars)),
                )
            },
            topBar = {
                PixelTopBar(
                    title = {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            PixelStatusDot(
                                color = if (isConnected) stateColor else MaterialTheme.pixel.statusStopped,
                                modifier = Modifier.semantics { contentDescription = sessionState },
                            )
                            Spacer(modifier = Modifier.width(8.dp))
                            Text(
                                text = headerLabel,
                                style = MaterialTheme.typography.titleMedium.copy(
                                    fontFamily = ChromeFontFamily,
                                ),
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                        }
                    },
                    navigationIcon = {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            IconButton(onClick = onBack) {
                                Icon(
                                    Icons.AutoMirrored.Filled.ArrowBack,
                                    contentDescription = "Back",
                                )
                            }
                            PixelIconButton(
                                imageVector = Icons.Default.Menu,
                                contentDescription = "Sessions",
                                onClick = openDrawer,
                                compact = true,
                            )
                        }
                    },
                    actions = {
                        // A session without a folder has no Git entries, but can still offer Preview.
                        if (sessionCwd != null || previewState.menuVisible) {
                            val branchesWorkspace = sessionWorkspaceName
                            TerminalOverflowMenu(
                                onOpenGitChanges = onOpenGitChanges,
                                onOpenGitCommit = onOpenGitCommit,
                                commitAvailable = gitCommitAvailable,
                                onOpenGitSync = onOpenGitSync,
                                syncAvailable = gitSyncAvailable,
                                onOpenGitBranches = {
                                    if (branchesWorkspace != null) onOpenGitBranches(branchesWorkspace)
                                },
                                branchesAvailable = gitBranchesAvailable && branchesWorkspace != null,
                                onOpenGitRebase = onOpenGitRebase,
                                rebaseAvailable = gitRebaseAvailable,
                                showGit = sessionCwd != null,
                                sessionItems = if (previewState.menuVisible) {
                                    { closeMenu ->
                                        PreviewMenuItem(onClick = {
                                            closeMenu()
                                            previewViewModel.openSheet()
                                        })
                                    }
                                } else {
                                    null
                                },
                            )
                        }
                    },
                )
            },
        ) { padding ->
            // Shared write-path gate: during replay/reconnect or on a stopped/crashed
            // session the ViewModel's input listener silently drops terminal bytes, so the
            // selection-menu Paste affordance that would feed that path is withheld rather
            // than offered and ignored.
            val sessionInputActive = isConnected && sessionState == "running" &&
                connectionState == ConnectionState.Live
            // Cursor-row bottom (px, view-local) reported by the terminal surface. Read ONLY
            // inside imeCursorCounterPan's placement block: per-output-frame writes then
            // re-run placement, never composition. MAX_VALUE (no report yet) means a zero
            // counter-pan, i.e. the plain full-pan behavior.
            val cursorAnchorBottomPx = remember { mutableIntStateOf(Int.MAX_VALUE) }
            // Clip host: its top edge is the app bar's bottom, so content panned up by
            // the keyboard is clipped instead of drawing over the app bar.
            Box(
                modifier = Modifier
                    .fillMaxSize()
                    .padding(padding)
                    .clipToBounds()
                    .graphicsLayer { alpha = terminalAlpha.value }
                    .edgeSwipeToOpen(enabled = !drawerState.isOpen, onOpen = openDrawer),
            ) {
                Column(
                    modifier = Modifier
                        .fillMaxSize()
                        // Pan, don't resize: the keyboard never changes the terminal's
                        // measured size (and thus never the grid or the remote PTY size) —
                        // the whole column just shifts up so the InputBar rides above the
                        // IME. The terminal surface inside counter-pans to keep the cursor
                        // row visible. See imeFloatingPan / imeCursorCounterPan.
                        .imeFloatingPan(WindowInsets.ime, WindowInsets.systemBars),
                ) {
                    Box(modifier = Modifier.weight(1f)) {
                        // clipToBounds: the counter-pan shifts the surface down by up to the
                        // pan amount; the overhang must not paint over the InputBar below.
                        Box(
                            modifier = Modifier
                                .fillMaxSize()
                                .background(TerminalBackground)
                                .clipToBounds(),
                        ) {
                            TerminalSurfaceView(
                                session = viewModel.session,
                                sessionCallback = viewModel.sessionCallback,
                                displayConfig = displayConfig,
                                cursorReveal = viewModel.cursorReveal,
                                // Ungated by design: a pre-connect layout pass must still cache the
                                // measured grid so enterLiveState()'s resendCachedSize() can deliver it
                                // on connect (matches iOS). resize() only enqueues the frame; it never
                                // touches the local emulator.
                                onResize = { rows, cols ->
                                    viewModel.resize(rows, cols)
                                },
                                onRowTapped = { text, isCurrentInput ->
                                    viewModel.sendTappedRow(text, isCurrentInput)
                                },
                                onRowCopyToInput = { text, _ ->
                                    viewModel.copyTextToInput(text)
                                },
                                onSelectionCopyToInput = { text ->
                                    viewModel.copyTextToInput(text)
                                },
                                onScrollSettled = viewModel::onUserScrollSettled,
                                onCursorAnchorChanged = { cursorAnchorBottomPx.intValue = it },
                                followMode = followMode,
                                requestKeyboard = terminalKeyboardRequest,
                                onKeyboardHandled = { terminalKeyboardRequest = false },
                                // Deliberately independent of composerVisible: pasting into the
                                // terminal is valid whether or not the composer is on screen.
                                pasteFromClipboardEnabled = sessionInputActive,
                                modifier = Modifier
                                    .fillMaxSize()
                                    .imeCursorCounterPan(WindowInsets.ime, WindowInsets.systemBars) {
                                        cursorAnchorBottomPx.intValue
                                    },
                            )
                            JumpToBottomFab(
                                visible = !followMode,
                                unreadRows = unreadRows,
                                onClick = viewModel::jumpToBottom,
                                modifier = Modifier
                                    .align(Alignment.BottomEnd)
                                    .padding(12.dp),
                            )
                        }
                    }
                    InputBar(
                        text = inputText,
                        onTextChange = viewModel::updateInputText,
                        onSend = { text -> viewModel.sendInput(text) },
                        onSendBytes = viewModel::sendBytes,
                        enabled = isConnected && sessionState == "running",
                        requestFocus = requestInputFocus,
                        onFocusHandled = viewModel::consumeFocusRequest,
                        onExpand = { showFullScreenInput = true },
                        onOpenTemplates = {
                            viewModel.refreshTemplates()
                            showTemplatesPicker = true
                        },
                        onOpenShortcuts = {
                            viewModel.refreshShortcutRecents()
                            viewModel.refreshSavedShortcuts()
                            showShortcutPicker = true
                        },
                        savedShortcuts = savedShortcuts,
                        onSendSavedShortcut = { viewModel.sendChord(it.chord) },
                        onRenameSavedShortcut = { renameShortcutTarget = it },
                        onRemoveSavedShortcut = { viewModel.removeShortcut(it.id) },
                        onSaveAsTemplate = { showSaveTemplateDialog = true },
                        sessionKind = sessionKind,
                        composerVisible = composerVisible,
                        onRevealComposer = viewModel::revealComposer,
                        onHideComposer = viewModel::hideComposer,
                        onRaiseTerminalKeyboard = { terminalKeyboardRequest = true },
                        micButton = micButton,
                        dictationBar = dictationBar,
                    )
                }
                // Stationary sibling of the panned Column: the reconnect/replay pill must
                // hold its screen position (and stay un-clipped) while the keyboard pans
                // the content underneath it.
                ConnectionOverlay(state = connectionState, notice = connectionNotice)
            }
        }
    }

    if (showFullScreenInput) {
        FullScreenInputSheet(
            text = inputText,
            onTextChange = viewModel::updateInputText,
            onSend = { text ->
                viewModel.sendInput(text)
                showFullScreenInput = false
            },
            onDismiss = { showFullScreenInput = false },
            enabled = isConnected && sessionState == "running",
            micButton = micButton,
            dictationBar = dictationBar,
        )
    }

    if (showTemplatesPicker) {
        TemplatesPickerSheet(
            templates = templates,
            isLoading = templatesLoading,
            onPick = { template ->
                viewModel.applyTemplate(template)
                showTemplatesPicker = false
            },
            onToggleFavorite = viewModel::toggleTemplateFavorite,
            onDelete = { template ->
                viewModel.deleteTemplate(template.template_id)
            },
            onDismiss = { showTemplatesPicker = false },
        )
    }

    if (showShortcutPicker) {
        ShortcutPickerSheet(
            recents = shortcutRecents,
            onSendChord = { chord ->
                viewModel.sendChord(chord)
                showShortcutPicker = false
            },
            onDismiss = { showShortcutPicker = false },
            enabled = isConnected && sessionState == "running",
            savedShortcuts = savedShortcuts,
            onSaveShortcut = viewModel::saveShortcut,
            onRenameSavedShortcut = { renameShortcutTarget = it },
            onRemoveSavedShortcut = { viewModel.removeShortcut(it.id) },
            snackbarHostState = shortcutSheetSnackbarHostState,
        )
    }

    renameShortcutTarget?.let { target ->
        RenameShortcutDialog(
            shortcut = target,
            onRename = { name ->
                viewModel.renameShortcut(target.id, name)
                renameShortcutTarget = null
            },
            onDismiss = { renameShortcutTarget = null },
        )
    }

    stopTarget?.let { (agentId, target) ->
        StopSessionDialog(
            label = sessionTitle(target, sessionKindLabel(target, panelState.customTypeNames)),
            worktreeBranch = target.worktree_branch,
            worktreeInUse = worktreeInUse(target.session_id, target.cwd, panelState.sessionsOf(agentId)),
            onStop = { force, removeWorktree ->
                panelViewModel.stopSession(target.session_id, force, removeWorktree, agentId)
                stopTarget = null
            },
            onDismiss = { stopTarget = null },
        )
    }

    val context = LocalContext.current
    PreviewHost(
        state = previewState,
        viewModel = previewViewModel,
        onOpenAgentSettings = onOpenAgentSettings,
        onOpenExternalLink = { url -> openExternalLink(context, url) },
    )

    if (showSaveTemplateDialog) {
        SaveTemplateDialog(
            bodyPreview = inputText.text,
            onSave = { name ->
                viewModel.saveCurrentInputAsTemplate(name)
                showSaveTemplateDialog = false
            },
            onDismiss = { showSaveTemplateDialog = false },
        )
    }
}

@Composable
private fun JumpToBottomFab(
    visible: Boolean,
    unreadRows: Int,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    AnimatedVisibility(
        visible = visible,
        enter = fadeIn() + scaleIn(),
        exit = fadeOut() + scaleOut(),
        modifier = modifier,
    ) {
        BadgedBox(
            badge = {
                if (unreadRows > 0) {
                    Badge(
                        containerColor = MaterialTheme.pixel.brand,
                        contentColor = Color.White,
                    ) {
                        Text(text = if (unreadRows > 999) "999+" else unreadRows.toString())
                    }
                }
            },
        ) {
            PixelFab(onClick = onClick, modifier = Modifier.size(40.dp)) {
                Icon(
                    imageVector = Icons.Default.KeyboardArrowDown,
                    contentDescription = "Jump to bottom",
                )
            }
        }
    }
}

@Composable
private fun ConnectionOverlay(state: ConnectionState, notice: @Composable () -> Unit = {}) {
    // Composed while live too: the dialogs of an enrolment that the notice
    // started must outlive the reconnect that the new pin starts. The notice
    // draws nothing then, and the pill is not drawn.
    val label = when (state) {
        ConnectionState.Reconnecting -> reconnectingText()
        ConnectionState.ReplayingBuffer -> "Replaying buffer\u2026"
        // Rarely on screen: returning to the terminal resumes the stream in the
        // same pass that recomposes this. It exists so the state is honest for
        // the frame in between, and so the input gates read a suspend as "not
        // live" rather than as a dropped connection.
        ConnectionState.Suspended -> "Paused"
        ConnectionState.Live -> null
    }
    Column(
        modifier = Modifier
            .fillMaxSize()
            .padding(12.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        // Floats over the always-dark terminal grid, so it hardcodes the dark
        // tokens instead of following the app theme.
        if (label != null && !sessionNoticeShows()) {
            Box(
                modifier = Modifier
                    .background(PxDarkSurface)
                    .pixelFrame(PxDarkRule)
                    .padding(horizontal = 16.dp, vertical = 6.dp),
            ) {
                Text(
                    text = label.chromeCaps(),
                    color = PxDarkText,
                    style = MaterialTheme.typography.labelMedium,
                )
            }
        }
        notice()
    }
}

private data class StopHandOff(val stoppedId: String, val nextId: String)
