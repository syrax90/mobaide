package com.mobaide.app.ui.workspaces.git

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.automirrored.filled.KeyboardArrowRight
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Checklist
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.ExpandLess
import androidx.compose.material.icons.filled.ExpandMore
import androidx.compose.material3.OutlinedTextField
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.font.FontWeight
import com.mobaide.app.ui.common.pixel.PixelTextFieldDefaults
import com.mobaide.app.ui.theme.ChromeFontFamily
import com.mobaide.app.ui.common.pixel.PixelAlertDialog
import com.mobaide.app.ui.common.pixel.PixelBlinkCursor
import com.mobaide.app.ui.common.pixel.PixelIconButton
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import com.mobaide.app.ui.common.pixel.PixelScaffold
import androidx.compose.material3.SnackbarDuration
import com.mobaide.app.ui.common.pixel.PixelSnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.SnackbarResult
import androidx.compose.material3.SwipeToDismissBox
import androidx.compose.material3.SwipeToDismissBoxValue
import androidx.compose.material3.Text
import com.mobaide.app.ui.common.pixel.PixelTextButton
import com.mobaide.app.ui.common.pixel.PixelTopBar
import androidx.compose.material3.rememberSwipeToDismissBoxState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.mobaide.app.data.network.dto.BusyHolder
import com.mobaide.app.data.network.dto.GitItem
import com.mobaide.app.ui.common.DeleteSwipeBackground
import com.mobaide.app.ui.securechannel.LocalSecureChannelBlock
import com.mobaide.app.ui.securechannel.OnAccessRestored

const val GIT_NEW_BRANCH_BUTTON_TAG = "git_new_branch_button"
const val GIT_FILTER_TAG = "git_filter"
const val GIT_REMOTE_HEADER_TAG = "git_remote_header"
const val GIT_FOLDER_ROW_TAG = "git_folder_row"
const val GIT_BUSY_CHECKOUT_CONFIRM_TAG = "git_busy_checkout_confirm"
const val GIT_DELETE_PROGRESS_TAG = "git_delete_progress"

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun GitScreen(
    workspaceName: String,
    viewModel: GitViewModel,
    onBack: () -> Unit,
    connectionNotice: @Composable () -> Unit = {},
) {
    val state by viewModel.uiState.collectAsStateWithLifecycle()
    val snackbarHostState = remember { SnackbarHostState() }
    OnAccessRestored(viewModel::reloadAll)

    LaunchedEffect(viewModel) {
        viewModel.events.collect { event ->
            when (event) {
                is GitUiEvent.Message -> snackbarHostState.showSnackbar(event.text)
            }
        }
    }

    // The undo window is owned by the ViewModel: when it elapses, `undoPrompt`
    // clears, this effect is cancelled and the snackbar goes away without either
    // branch running. A second delete raises a new id, replacing the snackbar
    // with the coalesced count.
    val undoPrompt = state.undoPrompt
    LaunchedEffect(undoPrompt?.id) {
        if (undoPrompt == null) return@LaunchedEffect
        val result = snackbarHostState.showSnackbar(
            message = "Deleting ${undoPrompt.count} item(s)…",
            actionLabel = "Undo",
            withDismissAction = true,
            duration = SnackbarDuration.Indefinite,
        )
        if (result == SnackbarResult.ActionPerformed) viewModel.undo() else viewModel.commitNow()
    }

    BackHandler(enabled = state.inSelectionMode) { viewModel.exitSelection() }

    PixelScaffold(
        topBar = {
            if (state.inSelectionMode) {
                PixelTopBar(
                    title = { Text("${state.selected.size} selected") },
                    navigationIcon = {
                        IconButton(onClick = viewModel::exitSelection) {
                            Icon(Icons.Default.Close, contentDescription = "Exit selection")
                        }
                    },
                    actions = {
                        PixelIconButton(
                            imageVector = Icons.Default.Delete,
                            contentDescription = "Delete selected",
                            onClick = viewModel::requestDelete,
                            enabled = state.selected.isNotEmpty() && !state.deleting,
                        )
                    },
                )
            } else {
                PixelTopBar(
                    title = { Text("Git: $workspaceName") },
                    navigationIcon = {
                        IconButton(onClick = onBack) {
                            Icon(
                                Icons.AutoMirrored.Filled.ArrowBack,
                                contentDescription = "Back",
                            )
                        }
                    },
                    actions = {
                        if (state.branchesEnabled) {
                            PixelIconButton(
                                imageVector = Icons.Default.Add,
                                contentDescription = "New branch",
                                onClick = viewModel::openNewBranch,
                                enabled = !state.rowBusy,
                                modifier = Modifier.testTag(GIT_NEW_BRANCH_BUTTON_TAG),
                            )
                        }
                        if (state.hasDeletableItems) {
                            PixelIconButton(
                                imageVector = Icons.Default.Checklist,
                                contentDescription = "Select items",
                                onClick = viewModel::enterSelectionMode,
                            )
                        }
                    },
                )
            }
        },
        snackbarHost = { PixelSnackbarHost(snackbarHostState) },
    ) { padding ->
        // A blocked computer sends no list: its notice is the whole screen.
        if (LocalSecureChannelBlock.current != null) {
            Box(modifier = Modifier.padding(padding)) { connectionNotice() }
            return@PixelScaffold
        }
        Box(
            modifier = Modifier
                .fillMaxSize()
                .padding(padding),
        ) {
            val visibleItems = state.visibleItems
            when {
                state.isLoading && visibleItems.isEmpty() -> {
                    PixelBlinkCursor(modifier = Modifier.align(Alignment.Center))
                }
                state.errorMessage != null && visibleItems.isEmpty() -> {
                    Text(
                        text = state.errorMessage.orEmpty(),
                        color = MaterialTheme.colorScheme.error,
                        modifier = Modifier.align(Alignment.Center).padding(24.dp),
                    )
                }
                visibleItems.isEmpty() -> {
                    Text(
                        text = state.deleteProgress?.let(::deleteProgressMessage)
                            ?: "No branches or worktrees.",
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier
                            .align(Alignment.Center)
                            .semantics { liveRegion = LiveRegionMode.Polite },
                    )
                }
                else -> {
                    val localItems = state.localItems
                    val remoteItems = state.remoteItems
                    val localRows = state.localRows
                    val remoteRows = if (state.remoteOpen) state.remoteRows else emptyList()
                    Column(modifier = Modifier.fillMaxSize()) {
                        // Pinned above the list: a list item inserted at the top
                        // would stay above the viewport of a scrolled list.
                        val progress = state.deleteProgress
                        if (progress != null) {
                            Text(
                                text = deleteProgressMessage(progress),
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                style = MaterialTheme.typography.bodySmall,
                                modifier = Modifier
                                    .padding(horizontal = 16.dp, vertical = 4.dp)
                                    .semantics { liveRegion = LiveRegionMode.Polite }
                                    .testTag(GIT_DELETE_PROGRESS_TAG),
                            )
                        }
                        LazyColumn(
                            modifier = Modifier.weight(1f),
                            contentPadding = PaddingValues(vertical = 8.dp),
                            verticalArrangement = Arrangement.spacedBy(2.dp),
                        ) {
                            if (state.filterable) {
                                item(key = "filter") {
                                    OutlinedTextField(
                                        colors = PixelTextFieldDefaults.colors(),
                                        value = state.filter,
                                        onValueChange = viewModel::setFilter,
                                        modifier = Modifier
                                            .fillMaxWidth()
                                            .padding(horizontal = 12.dp, vertical = 4.dp)
                                            .testTag(GIT_FILTER_TAG),
                                        placeholder = { Text("Filter branches") },
                                        singleLine = true,
                                    )
                                }
                            }
                            if (localItems.isEmpty() && remoteItems.isEmpty()) {
                                item(key = "no-match") {
                                    Text(
                                        text = "No matching branches or worktrees.",
                                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                                        modifier = Modifier.padding(24.dp),
                                    )
                                }
                            }
                            items(localRows, key = { it.key }) { row ->
                                GitTreeLine(row = row, state = state, viewModel = viewModel)
                            }
                            if (remoteItems.isNotEmpty()) {
                                item(key = "remote-header") {
                                    RemoteSectionHeader(
                                        count = remoteItems.size,
                                        open = state.remoteOpen,
                                        onToggle = viewModel::toggleRemote,
                                    )
                                }
                                items(remoteRows, key = { it.key }) { row ->
                                    GitTreeLine(row = row, state = state, viewModel = viewModel)
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    val checkoutPrompt = state.checkoutPrompt
    if (checkoutPrompt != null) {
        val branch = primaryLabel(checkoutPrompt)
        PixelAlertDialog(
            onDismissRequest = viewModel::dismissCheckoutPrompt,
            title = { Text("Check out $branch?") },
            text = { Text(checkoutConfirmMessage(branch, workspaceName)) },
            confirmButton = {
                PixelTextButton(onClick = viewModel::confirmCheckout) { Text("Check out") }
            },
            dismissButton = {
                PixelTextButton(onClick = viewModel::dismissCheckoutPrompt) { Text("Cancel") }
            },
        )
    }

    val newBranch = state.newBranch
    if (newBranch != null) {
        GitNewBranchSheet(
            state = newBranch,
            items = state.visibleItems,
            workspaceName = workspaceName,
            onDismiss = viewModel::dismissNewBranch,
            onCreate = viewModel::createBranch,
        )
    }

    val busyDialog = state.busyDialog
    if (busyDialog != null) {
        BusyConflictDialog(
            holders = busyDialog,
            onDismiss = viewModel::dismissBusyDialog,
        )
    }

    val busyCheckout = state.busyCheckoutPrompt
    if (busyCheckout != null) {
        PixelAlertDialog(
            onDismissRequest = viewModel::dismissBusyCheckoutPrompt,
            title = { Text(BUSY_CHECKOUT_TITLE) },
            text = {
                Text(
                    busyCheckoutMessage(busyCheckout.branch) + "\n\n" +
                        busyCheckout.holders.joinToString("\n", transform = ::busyHolderLine),
                )
            },
            confirmButton = {
                PixelTextButton(
                    onClick = viewModel::confirmBusyCheckout,
                    modifier = Modifier.testTag(GIT_BUSY_CHECKOUT_CONFIRM_TAG),
                ) { Text("Check out anyway") }
            },
            dismissButton = {
                PixelTextButton(onClick = viewModel::dismissBusyCheckoutPrompt) { Text("Cancel") }
            },
        )
    }

    val remotePrompt = state.remoteDeletePrompt
    if (remotePrompt != null) {
        val refs = remotePrompt.filter { it.kind == GitItem.KIND_REMOTE_BRANCH }.map(::primaryLabel)
        PixelAlertDialog(
            onDismissRequest = viewModel::dismissRemoteDeletePrompt,
            title = { Text("Delete on the remote?") },
            text = { Text(remoteDeleteMessage(refs)) },
            confirmButton = {
                PixelTextButton(onClick = viewModel::confirmRemoteDelete) { Text("Delete") }
            },
            dismissButton = {
                PixelTextButton(onClick = viewModel::dismissRemoteDeletePrompt) { Text("Cancel") }
            },
        )
    }

    val forcePrompt = state.forceDeletePrompt
    if (forcePrompt != null) {
        PixelAlertDialog(
            onDismissRequest = viewModel::dismissForceDeletePrompt,
            title = { Text("Force delete?") },
            text = {
                Text(
                    "These items have unmerged commits or uncommitted changes and" +
                        " can't be deleted normally: ${forcePrompt.refs.joinToString(", ")}." +
                        " Force-delete permanently discards that work.",
                )
            },
            confirmButton = {
                PixelTextButton(onClick = viewModel::confirmForceDelete) { Text("Force delete") }
            },
            dismissButton = {
                PixelTextButton(onClick = viewModel::dismissForceDeletePrompt) { Text("Cancel") }
            },
        )
    }
}

@Composable
private fun GitTreeLine(
    row: GitTreeRow,
    state: GitUiState,
    viewModel: GitViewModel,
) {
    when (row) {
        is GitTreeRow.Folder -> GitFolderRow(
            folder = row,
            enabled = !state.filterActive,
            onToggle = { viewModel.toggleFolder(row.id) },
        )
        is GitTreeRow.Leaf -> SwipeableGitRow(
            item = row.item,
            label = row.label,
            depth = row.depth,
            state = state,
            viewModel = viewModel,
        )
    }
}

/** A branch-name folder: toggles its rows, never selectable or deletable itself. */
@Composable
private fun GitFolderRow(
    folder: GitTreeRow.Folder,
    enabled: Boolean,
    onToggle: () -> Unit,
) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clickable(enabled = enabled, role = Role.Button, onClick = onToggle)
            .semantics { stateDescription = if (folder.expanded) "Expanded" else "Collapsed" }
            .padding(start = 16.dp + TREE_INDENT * folder.depth, end = 16.dp, top = 8.dp, bottom = 8.dp)
            .testTag(GIT_FOLDER_ROW_TAG),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Icon(
            imageVector = if (folder.expanded) {
                Icons.Default.ExpandMore
            } else {
                Icons.AutoMirrored.Filled.KeyboardArrowRight
            },
            contentDescription = null,
            tint = MaterialTheme.colorScheme.primary,
        )
        Text(
            text = folder.name,
            style = MaterialTheme.typography.bodyLarge.copy(fontFamily = ChromeFontFamily),
        )
        Text(
            text = "(${folder.count})",
            style = MaterialTheme.typography.bodySmall.copy(fontFamily = ChromeFontFamily),
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun SwipeableGitRow(
    item: GitItem,
    label: String,
    depth: Int,
    state: GitUiState,
    viewModel: GitViewModel,
) {
    val row: @Composable () -> Unit = {
        GitItemRow(
            item = item,
            label = label,
            indent = TREE_INDENT * depth,
            selected = item.id in state.selected,
            inSelectionMode = state.inSelectionMode,
            deletable = state.canDelete(item),
            onTap = {
                if (state.inSelectionMode) viewModel.toggle(item.id)
            },
            onLongPress = { viewModel.enterSelection(item.id) },
            checkoutEnabled = state.branchesEnabled,
            busy = state.rowBusy,
            onCheckout = { viewModel.requestCheckout(item.id) },
            onRemoveWorktree = { viewModel.removeWorktree(item.id) },
            onDelete = { viewModel.deleteItem(item.id) },
        )
    }
    if (state.canDelete(item) && !state.inSelectionMode) {
        val dismissState = rememberSwipeToDismissBoxState(
            confirmValueChange = { value ->
                if (value == SwipeToDismissBoxValue.EndToStart) {
                    viewModel.deleteItem(item.id)
                }
                // Return false so the row isn't locked in the dismissed
                // position: the VM hides it via pendingDeleteIds, and Undo
                // must restore it.
                false
            },
        )
        SwipeToDismissBox(
            state = dismissState,
            enableDismissFromStartToEnd = false,
            enableDismissFromEndToStart = true,
            backgroundContent = { DeleteSwipeBackground() },
        ) {
            row()
        }
    } else {
        row()
    }
}

@Composable
private fun RemoteSectionHeader(
    count: Int,
    open: Boolean,
    onToggle: () -> Unit,
) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clickable(onClick = onToggle)
            .padding(horizontal = 16.dp, vertical = 12.dp)
            .testTag(GIT_REMOTE_HEADER_TAG),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.SpaceBetween,
    ) {
        Text(
            text = "Remote branches ($count)",
            style = MaterialTheme.typography.titleSmall.copy(fontFamily = ChromeFontFamily),
            fontWeight = FontWeight.Medium,
            color = MaterialTheme.colorScheme.primary,
        )
        Icon(
            imageVector = if (open) Icons.Default.ExpandLess else Icons.Default.ExpandMore,
            contentDescription = if (open) "Collapse remote branches" else "Expand remote branches",
            tint = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

private fun busyHolderLine(holder: BusyHolder): String = when (holder.kind) {
    "session" -> "Session: ${holder.cwd ?: "?"}"
    "auto_scan" -> "Auto-scan ${holder.workspace_name ?: "?"}: ${holder.worktree_path ?: "?"}"
    else -> "${holder.kind}: ${holder.cwd ?: holder.worktree_path ?: "?"}"
}

@Composable
private fun BusyConflictDialog(
    holders: List<BusyHolder>,
    onDismiss: () -> Unit,
) {
    PixelAlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Item is in use") },
        text = {
            Text("Stop the holder, then try again.\n\n" + holders.joinToString("\n", transform = ::busyHolderLine))
        },
        confirmButton = {
            PixelTextButton(onClick = onDismiss) { Text("OK") }
        },
    )
}
