package com.mobaide.app.ui.sessions

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Folder
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material.icons.filled.Stop
import androidx.compose.material.icons.filled.SwapVert
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import com.mobaide.app.ui.common.pixel.PixelEmptyState
import com.mobaide.app.ui.common.pixel.PixelFab
import com.mobaide.app.ui.common.pixel.PixelIconButton
import com.mobaide.app.ui.common.pixel.PixelTextButton
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.foundation.BorderStroke
import androidx.compose.material3.MaterialTheme
import com.mobaide.app.ui.theme.pixel
import com.mobaide.app.ui.common.pixel.PixelScaffold
import com.mobaide.app.ui.common.pixel.PixelSnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
import com.mobaide.app.ui.common.pixel.PixelTopBar
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import com.mobaide.app.ui.securechannel.BlockEnrolmentPrompt
import com.mobaide.app.ui.securechannel.LocalSecureChannelBlock
import com.mobaide.app.ui.securechannel.OnAccessRestored
import kotlinx.coroutines.delay
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import com.mobaide.app.ui.theme.ChromeFontFamily
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.mobaide.app.data.network.dto.SessionKind
import com.mobaide.app.data.network.dto.SessionResponse
import com.mobaide.app.ui.sessions.panel.GroupHeader
import com.mobaide.app.ui.sessions.panel.IDLE_GROUP_KEY
import com.mobaide.app.ui.sessions.panel.IdleHeader
import com.mobaide.app.ui.sessions.panel.StopSessionDialog
import com.mobaide.app.ui.sessions.panel.TreeReorderList
import com.mobaide.app.ui.sessions.panel.sessionsPanelGroupFoldKey
import com.mobaide.app.ui.sessions.panel.splitIdleWorkspaces
import com.mobaide.app.ui.autoscan.AutoScanCard
import com.mobaide.app.ui.update.AgentOutdatedBanner

private const val REFUSED_REFRESH_MS = 400L

const val SESSION_LIST_REORDER_TAG = "session_list_reorder"
const val SESSION_LIST_REORDER_DONE_TAG = "session_list_reorder_done"

/**
 * The pull-to-refresh indicator of the sessions list. While the secure channel
 * of the computer is blocked, "reconnecting" has no end, so it does not turn
 * the indicator: only a pull that was just refused shows it, for a moment.
 */
internal fun sessionListRefreshing(reconnecting: Boolean, connectionBlocked: Boolean, refusedRefresh: Boolean): Boolean =
    if (connectionBlocked) refusedRefresh else reconnecting

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SessionListScreen(
    viewModel: SessionListViewModel,
    onSessionClick: (String) -> Unit,
    onCreateClick: () -> Unit,
    onSettingsClick: () -> Unit,
    onWorkspacesClick: () -> Unit = {},
    onAutoScanClick: (String) -> Unit = {},
    /** The "+" of one of the agent's workspaces: the create wizard with it chosen. */
    onCreateInWorkspace: (String) -> Unit = {},
    onBack: (() -> Unit)? = null,
    /** Shown above the list: the notice of a secure channel state that blocks the connection. */
    connectionNotice: @Composable () -> Unit = {},
) {
    val uiState by viewModel.uiState.collectAsStateWithLifecycle()
    val snackbarHostState = remember { SnackbarHostState() }
    var stopTarget by remember { mutableStateOf<SessionResponse?>(null) }

    LaunchedEffect(uiState.error) {
        uiState.error?.let {
            snackbarHostState.showSnackbar(it)
            viewModel.clearError()
        }
    }

    LaunchedEffect(uiState.notice) {
        uiState.notice?.let {
            snackbarHostState.showSnackbar(it)
            viewModel.clearNotice()
        }
    }

    LaunchedEffect(viewModel) {
        viewModel.autoResumeSessionId.collect { sessionId ->
            onSessionClick(sessionId)
        }
    }

    OnAccessRestored(viewModel::probeAgentVersion)

    LifecycleResumeEffect(viewModel) {
        viewModel.onScreenResumed()
        onPauseOrDispose { viewModel.onScreenPaused() }
    }

    PixelScaffold(
        topBar = {
            PixelTopBar(
                title = { Text("Sessions") },
                navigationIcon = {
                    if (onBack != null) {
                        IconButton(onClick = onBack) {
                            Icon(
                                Icons.AutoMirrored.Filled.ArrowBack,
                                contentDescription = "Back",
                            )
                        }
                    }
                },
                actions = {
                    if (uiState.showReorder) {
                        PixelTextButton(
                            onClick = { viewModel.setReordering(false) },
                            modifier = Modifier.testTag(SESSION_LIST_REORDER_DONE_TAG),
                        ) { Text("Done") }
                    } else if (uiState.reorderSection != null) {
                        PixelIconButton(
                            Icons.Default.SwapVert,
                            "Reorder workspaces",
                            onClick = { viewModel.setReordering(true) },
                            modifier = Modifier.testTag(SESSION_LIST_REORDER_TAG),
                        )
                    }
                    PixelIconButton(Icons.Default.Folder, "Workspaces", onClick = onWorkspacesClick)
                    PixelIconButton(Icons.Default.Settings, "Settings", onClick = onSettingsClick)
                },
            )
        },
        floatingActionButton = {
            PixelFab(onClick = onCreateClick) {
                Icon(Icons.Default.Add, contentDescription = "New Session")
            }
        },
        snackbarHost = { PixelSnackbarHost(snackbarHostState) },
    ) { padding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(padding),
        ) {
            connectionNotice()
            uiState.outdated?.let { outdated ->
                AgentOutdatedBanner(
                    currentVersion = outdated.currentVersion,
                    latestVersion = outdated.latestVersion,
                    onInstallNow = viewModel::forceUpdateNow,
                    onDismiss = {},
                )
            }
            // A computer whose secure channel is blocked cannot answer a
            // refresh, and its connection never leaves "reconnecting". So no
            // refresh starts, and the indicator of a pull goes away by itself.
            val connectionBlocked = LocalSecureChannelBlock.current != null
            val reorderSection = uiState.reorderSection
            if (uiState.showReorder && reorderSection != null) {
                TreeReorderList(
                    sections = listOf(reorderSection),
                    onReorder = { _, keys -> viewModel.reorderWorkspaces(keys) },
                    modifier = Modifier.fillMaxSize(),
                )
                return@Column
            }
            var refusedRefresh by remember { mutableStateOf(false) }
            LaunchedEffect(refusedRefresh) {
                if (refusedRefresh) {
                    delay(REFUSED_REFRESH_MS)
                    refusedRefresh = false
                }
            }
            PullToRefreshBox(
                isRefreshing = sessionListRefreshing(uiState.isReconnecting, connectionBlocked, refusedRefresh),
                onRefresh = { if (connectionBlocked) refusedRefresh = true else viewModel.refresh() },
                modifier = Modifier.fillMaxSize(),
            ) {
                LazyColumn(
                    modifier = Modifier.fillMaxSize(),
                    contentPadding = androidx.compose.foundation.layout.PaddingValues(16.dp),
                    verticalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                if (uiState.activeScans.isNotEmpty()) {
                    item {
                        Text(
                            text = "Active Auto Scans",
                            style = MaterialTheme.typography.titleSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
                items(uiState.activeScans, key = { it.workspace_name }) { instance ->
                    AutoScanCard(
                        instance = instance,
                        onStop = viewModel::stopAutoScan,
                        onClick = onAutoScanClick,
                    )
                }

                val agentId = uiState.agentId.orEmpty()
                val (active, idle) = splitIdleWorkspaces(uiState.groups)
                if (uiState.sessions.isEmpty() && !uiState.isReconnecting) {
                    item(key = "empty") {
                        // A full plate only when the list has nothing else;
                        // above other rows a short line keeps them in view.
                        if (idle.isEmpty() && uiState.activeScans.isEmpty()) {
                            PixelEmptyState("No active sessions")
                        } else {
                            Text(
                                text = "No active sessions",
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                }

                // The sessions panel's tree for this agent: the workspaces in
                // use, each with its sessions, then the rest folded away.
                // A gap above each group but the first, so the cards read as
                // their header's (the list spaces every row alike).
                val groupGap = Modifier.padding(top = 12.dp)
                active.forEachIndexed { index, group ->
                    val foldKey = sessionsPanelGroupFoldKey(agentId, group.key)
                    val expanded = foldKey !in uiState.collapsed
                    item(key = "group/${group.key}") {
                        GroupHeader(
                            modifier = if (index > 0) groupGap else Modifier,
                            agentId = agentId,
                            group = group,
                            count = group.sessions.size,
                            expanded = expanded,
                            canAdd = group.configured && group.workspace != null,
                            addEnabled = true,
                            onToggle = { viewModel.toggleFold(foldKey) },
                            onAdd = { group.workspace?.let(onCreateInWorkspace) },
                            indent = 0.dp,
                        )
                    }
                    if (expanded) {
                        items(group.sessions, key = { it.session_id }) { session ->
                            SessionCard(
                                session = session,
                                kindLabel = sessionKindLabel(session, uiState.customTypeNames),
                                onClick = { onSessionClick(session.session_id) },
                                onStop = { stopTarget = session },
                            )
                        }
                    }
                }
                if (idle.isNotEmpty()) {
                    val idleKey = sessionsPanelGroupFoldKey(agentId, IDLE_GROUP_KEY)
                    // Folded until the user opens it, unlike every other node.
                    val idleExpanded = idleKey in uiState.collapsed
                    item(key = "idle") {
                        IdleHeader(
                            modifier = if (active.isNotEmpty()) groupGap else Modifier,
                            agentId = agentId,
                            count = idle.size,
                            expanded = idleExpanded,
                            onToggle = { viewModel.toggleFold(idleKey) },
                            indent = 0.dp,
                        )
                    }
                    if (idleExpanded) {
                        items(idle, key = { "idle/${it.key}" }) { group ->
                            GroupHeader(
                                agentId = agentId,
                                group = group,
                                count = 0,
                                expanded = false,
                                canAdd = group.workspace != null,
                                addEnabled = true,
                                onToggle = {},
                                onAdd = { group.workspace?.let(onCreateInWorkspace) },
                                indent = 24.dp,
                            )
                        }
                    }
                }
                }
            }
        }
    }

    BlockEnrolmentPrompt(active = stopTarget != null)

    stopTarget?.let { target ->
        StopSessionDialog(
            label = sessionTitle(target, sessionKindLabel(target, uiState.customTypeNames)),
            worktreeBranch = target.worktree_branch,
            worktreeInUse = worktreeInUse(target.session_id, target.cwd, uiState.sessions),
            onStop = { force, removeWorktree ->
                viewModel.deleteSession(target.session_id, force, removeWorktree)
                stopTarget = null
            },
            onDismiss = { stopTarget = null },
        )
    }
}

@Composable
private fun SessionCard(
    session: SessionResponse,
    kindLabel: String,
    onClick: () -> Unit,
    onStop: () -> Unit,
) {
    val stateColor = MaterialTheme.pixel.sessionStateColor(session.state)

    Card(
        modifier = Modifier
            .fillMaxWidth()
            .clickable(onClick = onClick),
        border = BorderStroke(2.dp, MaterialTheme.pixel.surface2),
        elevation = CardDefaults.cardElevation(defaultElevation = 0.dp),
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(16.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            SessionStatusIndicator(session)

            Spacer(modifier = Modifier.width(12.dp))

            Column(modifier = Modifier.weight(1f)) {
                Text(
                    text = sessionTitle(session, kindLabel),
                    style = MaterialTheme.typography.titleSmall,
                    fontFamily = ChromeFontFamily,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Spacer(modifier = Modifier.height(4.dp))
                Text(
                    text = kindLabel,
                    style = MaterialTheme.typography.bodySmall,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                session.cwd?.let { cwd ->
                    Text(
                        text = cwd,
                        style = MaterialTheme.typography.bodySmall,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                Spacer(modifier = Modifier.height(4.dp))
                Text(
                    text = session.state.replaceFirstChar { it.uppercase() },
                    style = MaterialTheme.typography.labelSmall,
                    color = stateColor,
                )
            }

            sessionStatusChip(session)?.let { chip ->
                Spacer(modifier = Modifier.width(8.dp))
                SessionAttentionChip(chip)
            }

            if (session.state == "running" || session.state == "starting") {
                IconButton(onClick = onStop) {
                    Icon(
                        Icons.Default.Stop,
                        contentDescription = "Stop session",
                        tint = MaterialTheme.colorScheme.error,
                    )
                }
            }
        }
    }
}
