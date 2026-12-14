package com.mobaide.app.ui.sessions.panel

import androidx.compose.animation.animateColorAsState
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.tween
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.DragInteraction
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.KeyboardArrowRight
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.KeyboardArrowDown
import androidx.compose.material.icons.filled.Stop
import androidx.compose.material.icons.filled.SwapVert
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import com.mobaide.app.data.network.dto.SessionKind
import com.mobaide.app.data.network.dto.SessionResponse
import com.mobaide.app.data.network.dto.WorkspaceInfo
import com.mobaide.app.ui.common.pixel.PixelIconButton
import com.mobaide.app.ui.common.pixel.PixelStatusDot
import com.mobaide.app.ui.common.pixel.PixelTextButton
import com.mobaide.app.ui.common.pixel.pixelFrame
import com.mobaide.app.ui.securechannel.reconnectingText
import com.mobaide.app.ui.sessions.SessionAttentionChip
import com.mobaide.app.ui.sessions.SessionStatusIndicator
import com.mobaide.app.ui.sessions.sessionKindLabel
import com.mobaide.app.ui.sessions.sessionStatusChip
import com.mobaide.app.ui.sessions.sessionTitle
import com.mobaide.app.ui.theme.ChromeFontFamily
import com.mobaide.app.ui.theme.MobaideTheme
import com.mobaide.app.ui.theme.chromeCaps
import com.mobaide.app.ui.theme.pixel
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.withTimeoutOrNull

const val SESSIONS_PANEL_TAG = "sessions_panel"
const val SESSIONS_PANEL_CLOSE_TAG = "sessions_panel_close"
const val SESSIONS_PANEL_REORDER_TAG = "sessions_panel_reorder"
const val SESSIONS_PANEL_REORDER_DONE_TAG = "sessions_panel_reorder_done"

fun sessionsPanelRowTag(sessionId: String) = "sessions_panel_row_$sessionId"
fun sessionsPanelStopTag(sessionId: String) = "sessions_panel_stop_$sessionId"
fun sessionsPanelAgentTag(agentId: String) = "sessions_panel_agent_$agentId"
fun sessionsPanelAgentAddTag(agentId: String) = "sessions_panel_agent_add_$agentId"
fun sessionsPanelGroupTag(agentId: String, groupKey: String) = "sessions_panel_group_${agentId}_$groupKey"
fun sessionsPanelGroupAddTag(agentId: String, groupKey: String) = "sessions_panel_group_add_${agentId}_$groupKey"
fun sessionsPanelIdleTag(agentId: String) = "sessions_panel_idle_$agentId"

/** How long the selection frame takes to move to another row. */
const val SESSIONS_PANEL_SELECTION_MS = 250

/** The fold key of a workspace group, next to the bare agent ID of its agent. */
fun sessionsPanelGroupFoldKey(agentId: String, groupKey: String) = "$agentId/$groupKey"

/** One line of the flattened tree, so a single lazy list can scroll to any row. */
private sealed interface PanelItem {
    val key: String

    data class AgentHeader(val node: PanelAgentNode, val expanded: Boolean) : PanelItem {
        override val key get() = "agent/${node.agentId}"
    }

    data class Note(val agentId: String, val text: String) : PanelItem {
        override val key get() = "note/$agentId"
    }

    data class GroupHeader(
        val node: PanelAgentNode,
        val group: SessionGroup,
        val count: Int,
        val expanded: Boolean,
    ) : PanelItem {
        override val key get() = "group/${node.agentId}/${group.key}"
    }

    data class SessionItem(val node: PanelAgentNode, val session: SessionResponse, val selected: Boolean) : PanelItem {
        override val key get() = "row/${node.agentId}/${session.session_id}"
    }

    /** The "Other workspaces" node: the agent's workspaces with no session. */
    data class IdleHeader(val node: PanelAgentNode, val count: Int, val expanded: Boolean) : PanelItem {
        override val key get() = "idle/${node.agentId}"
    }

    data class IdleWorkspace(val node: PanelAgentNode, val group: SessionGroup) : PanelItem {
        override val key get() = "idle/${node.agentId}/${group.key}"
    }
}

private fun panelItems(
    state: SessionsPanelUiState,
    currentSessionId: String,
    departingSessionId: String?,
    reconnecting: String,
): List<PanelItem> = buildList {
    for (node in state.agents) {
        val expanded = node.expandable && node.agentId !in state.collapsed
        add(PanelItem.AgentHeader(node, expanded))
        if (!expanded) continue
        if (!node.synced) {
            add(PanelItem.Note(node.agentId, if (node.current) reconnecting else node.blockMessage ?: "Connecting…"))
            continue
        }
        // The workspaces in use first; the rest fold away under "Other workspaces".
        val (active, idle) = splitIdleWorkspaces(node.groups)
        // A group that only a stopped row still names has nothing left to show
        // or start.
        val shown = active.filter { group ->
            group.configured || group.sessions.any { it.session_id != departingSessionId }
        }
        if (shown.isEmpty()) add(PanelItem.Note(node.agentId, "No active sessions"))
        for (group in shown) {
            val count = group.sessions.count { it.session_id != departingSessionId }
            // A workspace whose last row is fading out reads as empty at once.
            val groupExpanded = count == 0 ||
                sessionsPanelGroupFoldKey(node.agentId, group.key) !in state.collapsed
            add(PanelItem.GroupHeader(node, group, count, groupExpanded))
            if (!groupExpanded) continue
            group.sessions.forEach { session ->
                add(PanelItem.SessionItem(node, session, node.current && session.session_id == currentSessionId))
            }
        }
        if (idle.isNotEmpty()) {
            // Folded until the user opens it, unlike every other node.
            val idleExpanded = sessionsPanelGroupFoldKey(node.agentId, IDLE_GROUP_KEY) in state.collapsed
            add(PanelItem.IdleHeader(node, idle.size, idleExpanded))
            if (idleExpanded) idle.forEach { add(PanelItem.IdleWorkspace(node, it)) }
        }
    }
}

/** How long the drawer waits for the layout of a new item list before it gives up the reveal. */
private const val REVEAL_LAYOUT_WAIT_MS = 1_000L

/**
 * The session screens' left drawer (Herdr's sidebar): a tree of the account's
 * agents, each with its sessions under their workspaces, for one-tap switching,
 * stopping or creating anywhere. An offline agent is a header only; the
 * connected agent keeps its node while offline, since its list is what the
 * screen was opened from. Stateless — the drawer host owns open/closed and
 * reports it in [open].
 *
 * [departingSessionId] is a session already stopped from this panel whose row
 * may still be listed until the agent's push drops it: it is dimmed and inert
 * meanwhile, as is the row of a stop still in flight.
 */
@Composable
fun SessionsPanel(
    state: SessionsPanelUiState,
    currentSessionId: String,
    open: Boolean,
    onSelectSession: (sessionId: String) -> Unit,
    onOpenOtherSession: (agentId: String, sessionId: String) -> Unit,
    onStopSession: (agentId: String, session: SessionResponse) -> Unit,
    /** The "+" of the connected agent (no workspace) or of one of its workspaces. */
    onCreateSession: (workspace: String?) -> Unit,
    /** The "+" of another agent or of one of its workspaces: the host switches to that agent first. */
    onCreateOnOtherAgent: (agentId: String, workspace: String?) -> Unit,
    onToggleFold: (key: String) -> Unit,
    onRevealGroup: (groupKey: String) -> Unit,
    onClose: () -> Unit,
    modifier: Modifier = Modifier,
    departingSessionId: String? = null,
    onSetReordering: (Boolean) -> Unit = {},
    onReorder: (sectionKey: String, keys: List<String>) -> Unit = { _, _ -> },
) {
    val reconnecting = reconnectingText()
    val items = panelItems(state, currentSessionId, departingSessionId, reconnecting)
    val switching = state.switchingAgentId != null
    val create = { node: PanelAgentNode, workspace: String? ->
        if (node.current) onCreateSession(workspace) else onCreateOnOtherAgent(node.agentId, workspace)
    }

    // The session on screen is never left inside a folded node: its agent and
    // workspace unfold each time the drawer opens, as an editor reveals the
    // active file. A fold made while the drawer is open stays until then.
    val currentGroupKey = state.connectedAgent?.groups
        ?.firstOrNull { group -> group.sessions.any { it.session_id == currentSessionId } }
        ?.key
    LaunchedEffect(open, currentGroupKey) {
        if (open && currentGroupKey != null) onRevealGroup(currentGroupKey)
    }

    val listState = rememberLazyListState()
    val selectedIndex = items.indexOfFirst { it is PanelItem.SessionItem && it.selected }
    val selectedKey = items.getOrNull(selectedIndex)?.key
    val itemCount = items.size
    suspend fun revealSelected() {
        if (!open || selectedIndex < 0) return
        // The layout of these items: one from before an agent's list arrived
        // holds other rows.
        val layout = withTimeoutOrNull(REVEAL_LAYOUT_WAIT_MS) {
            snapshotFlow { listState.layoutInfo }
                .first { it.totalItemsCount == itemCount && it.visibleItemsInfo.isNotEmpty() }
        } ?: return
        val shown = layout.visibleItemsInfo.firstOrNull { it.key == selectedKey }
        val fullyShown = shown != null && shown.offset >= layout.viewportStartOffset &&
            shown.offset + shown.size <= layout.viewportEndOffset
        if (fullyShown) return
        // Centred, as on iOS, so the headers above the row stay in view.
        val rowSize = shown?.size ?: layout.visibleItemsInfo.first().size
        listState.animateScrollToItem(selectedIndex, -(layout.viewportSize.height - rowSize) / 2)
    }
    // The selection can move without a tap (a stop hands it to the nearest
    // session), so bring the current row into view whenever the drawer opens
    // or the row moves.
    LaunchedEffect(currentSessionId, open, selectedIndex >= 0) { revealSelected() }
    // Another agent's list can arrive above the row after the drawer opens and
    // push it down the tree. A user who has dragged the list since the open is
    // heading elsewhere, so an arrival no longer pulls it back.
    var draggedSinceOpen by remember { mutableStateOf(false) }
    LaunchedEffect(open) { if (open) draggedSinceOpen = false }
    LaunchedEffect(listState) {
        listState.interactionSource.interactions.collect {
            if (it is DragInteraction.Start) draggedSinceOpen = true
        }
    }
    val agentListings = state.agents.map { it.agentId to it.synced }
    LaunchedEffect(agentListings) { if (!draggedSinceOpen) revealSelected() }
    Column(
        modifier = modifier
            .fillMaxHeight()
            .width(300.dp)
            .testTag(SESSIONS_PANEL_TAG),
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .heightIn(min = 56.dp)
                .padding(start = 16.dp, end = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                text = "Sessions".chromeCaps(),
                style = MaterialTheme.typography.titleMedium.copy(fontFamily = ChromeFontFamily),
                color = MaterialTheme.colorScheme.primary,
                modifier = Modifier.weight(1f),
            )
            if (state.showReorder) {
                PixelTextButton(
                    onClick = { onSetReordering(false) },
                    modifier = Modifier.testTag(SESSIONS_PANEL_REORDER_DONE_TAG),
                ) {
                    Text("Done")
                }
            } else if (state.reorderSections.isNotEmpty()) {
                PixelIconButton(
                    imageVector = Icons.Default.SwapVert,
                    contentDescription = "Reorder agents and workspaces",
                    onClick = { onSetReordering(true) },
                    compact = true,
                    modifier = Modifier.testTag(SESSIONS_PANEL_REORDER_TAG),
                )
            }
            Spacer(modifier = Modifier.width(4.dp))
            PixelIconButton(
                imageVector = Icons.Default.Close,
                contentDescription = "Close sessions panel",
                onClick = onClose,
                compact = true,
                modifier = Modifier.testTag(SESSIONS_PANEL_CLOSE_TAG),
            )
        }
        Rule()

        if (state.showReorder) {
            TreeReorderList(
                sections = state.reorderSections,
                onReorder = onReorder,
                error = state.reorderError,
                modifier = Modifier
                    .weight(1f)
                    .fillMaxWidth(),
            )
            return@Column
        }

        LazyColumn(
            state = listState,
            modifier = Modifier
                .weight(1f)
                .fillMaxWidth(),
            contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            items(items, key = { it.key }) { item ->
                when (item) {
                    is PanelItem.AgentHeader -> AgentHeader(
                        node = item.node,
                        expanded = item.expanded,
                        connecting = state.switchingAgentId == item.node.agentId,
                        // Another agent's actions switch the app to it: one switch at a time.
                        addEnabled = item.node.current || !switching,
                        onToggle = { onToggleFold(item.node.agentId) },
                        onAdd = { create(item.node, null) },
                    )
                    is PanelItem.Note -> PanelNote(item.text)
                    is PanelItem.GroupHeader -> GroupHeader(
                        agentId = item.node.agentId,
                        group = item.group,
                        count = item.count,
                        expanded = item.expanded,
                        canAdd = item.node.online && item.group.configured && item.group.workspace != null,
                        addEnabled = item.node.current || !switching,
                        onToggle = { onToggleFold(sessionsPanelGroupFoldKey(item.node.agentId, item.group.key)) },
                        onAdd = { create(item.node, item.group.workspace) },
                    )
                    is PanelItem.IdleHeader -> IdleHeader(
                        agentId = item.node.agentId,
                        count = item.count,
                        expanded = item.expanded,
                        onToggle = { onToggleFold(sessionsPanelGroupFoldKey(item.node.agentId, IDLE_GROUP_KEY)) },
                    )
                    is PanelItem.IdleWorkspace -> GroupHeader(
                        agentId = item.node.agentId,
                        group = item.group,
                        count = 0,
                        expanded = false,
                        canAdd = item.node.online && item.group.workspace != null,
                        addEnabled = item.node.current || !switching,
                        onToggle = {},
                        onAdd = { create(item.node, item.group.workspace) },
                        indent = 40.dp,
                    )
                    is PanelItem.SessionItem -> {
                        val session = item.session
                        val id = session.session_id
                        val departing = id == departingSessionId || id == state.stoppingSessionId
                        SessionRow(
                            session = session,
                            kindLabel = sessionKindLabel(session, state.customTypeNames),
                            selected = item.selected,
                            stopping = state.stoppingSessionId != null || id == departingSessionId,
                            departing = departing,
                            enabled = !departing && (item.node.current || !switching),
                            onClick = {
                                when {
                                    item.selected -> onClose()
                                    item.node.current -> onSelectSession(id)
                                    else -> onOpenOtherSession(item.node.agentId, id)
                                }
                            },
                            onStop = { onStopSession(item.node.agentId, session) },
                            // Fades a stopped row out and slides its neighbours into the gap.
                            modifier = Modifier.animateItem(),
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun Rule() {
    Box(
        modifier = Modifier
            .fillMaxWidth()
            .height(2.dp)
            .background(MaterialTheme.colorScheme.outlineVariant),
    )
}

@Composable
private fun PanelNote(text: String) {
    Text(
        text = text,
        style = MaterialTheme.typography.bodyMedium,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
        modifier = Modifier.padding(start = 28.dp, end = 4.dp, top = 8.dp, bottom = 8.dp),
    )
}

/** A fold chevron, or the same width of blank space for a node that cannot fold. */
@Composable
private fun Chevron(expanded: Boolean?) {
    val icon: ImageVector? = when (expanded) {
        null -> null
        true -> Icons.Default.KeyboardArrowDown
        false -> Icons.AutoMirrored.Filled.KeyboardArrowRight
    }
    if (icon == null) {
        Spacer(modifier = Modifier.width(24.dp))
    } else {
        Icon(
            icon,
            contentDescription = null,
            tint = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.size(24.dp),
        )
    }
}

@Composable
private fun AddButton(
    contentDescription: String,
    enabled: Boolean,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    PixelIconButton(onClick = onClick, enabled = enabled, compact = true, modifier = modifier) {
        Icon(
            Icons.Default.Add,
            contentDescription = contentDescription,
            tint = if (enabled) MaterialTheme.colorScheme.primary else MaterialTheme.pixel.gray,
        )
    }
}

@Composable
private fun AgentHeader(
    node: PanelAgentNode,
    expanded: Boolean,
    connecting: Boolean,
    addEnabled: Boolean,
    onToggle: () -> Unit,
    onAdd: () -> Unit,
) {
    val statusColor = if (node.online) MaterialTheme.pixel.statusRunning else MaterialTheme.pixel.statusStopped
    Row(
        modifier = Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Row(
            modifier = Modifier
                .weight(1f)
                .heightIn(min = 48.dp)
                .clickable(enabled = node.expandable, onClick = onToggle)
                .then(
                    if (node.expandable) {
                        Modifier.semantics { stateDescription = if (expanded) "Expanded" else "Collapsed" }
                    } else {
                        Modifier
                    },
                )
                .testTag(sessionsPanelAgentTag(node.agentId)),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Chevron(expanded.takeIf { node.expandable })
            Spacer(modifier = Modifier.width(4.dp))
            PixelStatusDot(color = statusColor)
            Spacer(modifier = Modifier.width(8.dp))
            Text(
                text = node.name,
                style = MaterialTheme.typography.titleSmall,
                fontFamily = ChromeFontFamily,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                color = if (node.expandable) MaterialTheme.colorScheme.onBackground
                else MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.weight(1f),
            )
            Spacer(modifier = Modifier.width(8.dp))
            Text(
                text = when {
                    connecting -> "Connecting…"
                    node.online -> "Online"
                    else -> "Offline"
                },
                style = MaterialTheme.typography.labelSmall,
                color = statusColor,
            )
        }
        if (node.online) {
            Spacer(modifier = Modifier.width(4.dp))
            AddButton(
                contentDescription = "New session on ${node.name}",
                enabled = addEnabled,
                onClick = onAdd,
                modifier = Modifier.testTag(sessionsPanelAgentAddTag(node.agentId)),
            )
        }
    }
}

@Composable
internal fun GroupHeader(
    agentId: String,
    group: SessionGroup,
    count: Int,
    expanded: Boolean,
    canAdd: Boolean,
    addEnabled: Boolean,
    onToggle: () -> Unit,
    onAdd: () -> Unit,
    modifier: Modifier = Modifier,
    indent: Dp = 16.dp,
) {
    val label = group.workspace ?: "Other folders"
    Row(
        modifier = modifier
            .fillMaxWidth()
            .padding(start = indent),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Row(
            modifier = Modifier
                .weight(1f)
                .heightIn(min = 48.dp)
                // An empty workspace has nothing to fold: a plain label, which
                // TalkBack must not read as a disabled control.
                .then(
                    if (count > 0) {
                        Modifier
                            .clickable(onClick = onToggle)
                            .semantics { stateDescription = if (expanded) "Expanded" else "Collapsed" }
                    } else {
                        Modifier
                    },
                )
                .testTag(sessionsPanelGroupTag(agentId, group.key)),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Chevron(expanded.takeIf { count > 0 })
            Spacer(modifier = Modifier.width(4.dp))
            Text(
                text = label,
                style = MaterialTheme.typography.labelLarge,
                fontFamily = ChromeFontFamily,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.weight(1f, fill = false),
            )
            if (count > 0) {
                Spacer(modifier = Modifier.width(6.dp))
                Text(
                    text = "($count)",
                    style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
        if (canAdd) {
            Spacer(modifier = Modifier.width(4.dp))
            AddButton(
                contentDescription = "New session in $label",
                enabled = addEnabled,
                onClick = onAdd,
                modifier = Modifier.testTag(sessionsPanelGroupAddTag(agentId, group.key)),
            )
        }
    }
}

/** The "Other workspaces" node, folded until the user opens it. */
@Composable
internal fun IdleHeader(
    agentId: String,
    count: Int,
    expanded: Boolean,
    onToggle: () -> Unit,
    modifier: Modifier = Modifier,
    indent: Dp = 16.dp,
) {
    Row(
        modifier = modifier
            .fillMaxWidth()
            .padding(start = indent)
            .heightIn(min = 48.dp)
            .clickable(onClick = onToggle)
            .semantics { stateDescription = if (expanded) "Expanded" else "Collapsed" }
            .testTag(sessionsPanelIdleTag(agentId)),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Chevron(expanded)
        Spacer(modifier = Modifier.width(4.dp))
        Text(
            text = "Other workspaces",
            style = MaterialTheme.typography.labelLarge,
            fontFamily = ChromeFontFamily,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.weight(1f, fill = false),
        )
        Spacer(modifier = Modifier.width(6.dp))
        Text(
            text = "($count)",
            style = MaterialTheme.typography.labelMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

/**
 * The kind, then the folder of a session that names no workspace: a typed
 * folder or an Auto Scan worktree. The group already names the workspace.
 */
private fun rowDetail(session: SessionResponse, kindLabel: String): String {
    val cwd = session.cwd
    return if (session.workspace_name.isNullOrEmpty() && !cwd.isNullOrEmpty()) {
        "$kindLabel · ${folderName(cwd)}"
    } else {
        kindLabel
    }
}

@Composable
private fun SessionRow(
    session: SessionResponse,
    kindLabel: String,
    selected: Boolean,
    stopping: Boolean,
    departing: Boolean,
    enabled: Boolean,
    onClick: () -> Unit,
    onStop: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val selectionSpec = tween<Color>(SESSIONS_PANEL_SELECTION_MS)
    val ring by animateColorAsState(
        targetValue = if (selected) MaterialTheme.pixel.brand2 else MaterialTheme.pixel.surface2,
        animationSpec = selectionSpec,
        label = "sessionRowRing",
    )
    // Toward a transparent surface, not Color.Transparent (transparent black):
    // the fade would pass through a dark tint otherwise.
    val fill by animateColorAsState(
        targetValue = MaterialTheme.pixel.surface.copy(alpha = if (selected) 1f else 0f),
        animationSpec = selectionSpec,
        label = "sessionRowFill",
    )
    val contentAlpha by animateFloatAsState(
        targetValue = if (departing) 0.4f else 1f,
        animationSpec = tween(SESSIONS_PANEL_SELECTION_MS),
        label = "sessionRowAlpha",
    )
    Row(
        modifier = modifier
            .fillMaxWidth()
            .padding(start = 28.dp)
            .alpha(contentAlpha)
            .background(fill)
            .pixelFrame(ring)
            .clickable(enabled = enabled, onClick = onClick)
            .semantics { this.selected = selected }
            .testTag(sessionsPanelRowTag(session.session_id))
            .padding(horizontal = 12.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        SessionStatusIndicator(session)
        Spacer(modifier = Modifier.width(10.dp))
        Column(modifier = Modifier.weight(1f)) {
            Text(
                text = sessionTitle(session, kindLabel),
                style = MaterialTheme.typography.titleSmall,
                fontFamily = ChromeFontFamily,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            Text(
                text = rowDetail(session, kindLabel),
                style = MaterialTheme.typography.bodySmall,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            // Under the text, not beside it: the indented row has no width to
            // share, and a chip there would squeeze the title to nothing.
            sessionStatusChip(session)?.let { chip ->
                Spacer(modifier = Modifier.height(4.dp))
                SessionAttentionChip(chip)
            }
        }
        if (session.state == "running" || session.state == "starting") {
            Spacer(modifier = Modifier.width(8.dp))
            PixelIconButton(
                onClick = onStop,
                enabled = !stopping,
                compact = true,
                modifier = Modifier.testTag(sessionsPanelStopTag(session.session_id)),
            ) {
                Icon(
                    Icons.Default.Stop,
                    contentDescription = "Stop session",
                    tint = if (stopping) MaterialTheme.pixel.gray else MaterialTheme.colorScheme.error,
                )
            }
        }
    }
}

private val previewWorkspaces = listOf(
    WorkspaceInfo(name = "app", path = "/home/me/app"),
    WorkspaceInfo(name = "web", path = "/home/me/web", order = 1),
)

private val previewSessions = listOf(
    SessionResponse(
        session_id = "abc12345", state = "running", created_at = "", cwd = "/home/me/app",
        title = "fix: login", workspace_name = "app", kind = SessionKind.Claude,
        attention = "awaiting_permission",
    ),
    SessionResponse(
        session_id = "fed09876", state = "running", created_at = "", cwd = "/home/me/app",
        workspace_name = "app", kind = SessionKind.Claude, activity = "working",
    ),
    SessionResponse(
        session_id = "def67890", state = "running", created_at = "", cwd = "/tmp/scratch",
        kind = SessionKind.Codex,
    ),
)

private val previewState = SessionsPanelUiState(
    agents = listOf(
        PanelAgentNode(
            agentId = "a1", name = "desktop", online = true, current = true, synced = true,
            sessions = previewSessions,
            groups = groupSessionsByWorkspace(previewSessions, previewWorkspaces),
        ),
        PanelAgentNode(agentId = "a2", name = "build box", online = true, current = false, synced = false),
        PanelAgentNode(agentId = "a3", name = "laptop", online = false, current = false, synced = false),
    ),
)

@Composable
private fun SessionsPanelPreview() {
    SessionsPanel(
        state = previewState,
        currentSessionId = "abc12345",
        open = true,
        onSelectSession = {},
        onOpenOtherSession = { _, _ -> },
        onStopSession = { _, _ -> },
        onCreateSession = {},
        onCreateOnOtherAgent = { _, _ -> },
        onToggleFold = {},
        onRevealGroup = {},
        onClose = {},
    )
}

@Preview(name = "Sessions panel dark", showBackground = true, backgroundColor = 0xFF121212)
@Composable
private fun SessionsPanelPreviewDark() {
    MobaideTheme(darkTheme = true) { SessionsPanelPreview() }
}

@Preview(name = "Sessions panel light", showBackground = true, backgroundColor = 0xFFF4F4F4)
@Composable
private fun SessionsPanelPreviewLight() {
    MobaideTheme(darkTheme = false) { SessionsPanelPreview() }
}
