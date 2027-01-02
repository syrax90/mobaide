package com.mobaide.app.ui.agents

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.MoreVert
import androidx.compose.material.icons.filled.QrCodeScanner
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material.icons.filled.Terminal
import com.mobaide.app.ui.common.pixel.PixelAlertDialog
import com.mobaide.app.ui.common.pixel.PixelButton
import com.mobaide.app.ui.common.pixel.PixelButtonStyle
import com.mobaide.app.ui.common.pixel.PixelIconButton
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import com.mobaide.app.ui.common.pixel.PixelBlinkCursor
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ExtendedFloatingActionButton
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsPressedAsState
import androidx.compose.material3.FloatingActionButtonDefaults
import com.mobaide.app.ui.common.pixel.PixelStatusDot
import com.mobaide.app.ui.common.pixel.hardShadow
import com.mobaide.app.ui.common.pixel.pressTravel
import com.mobaide.app.ui.common.pixel.pixelFrame
import com.mobaide.app.ui.theme.pixel
import com.mobaide.app.ui.common.pixel.PixelScaffold
import com.mobaide.app.ui.common.pixel.PixelTextButton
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
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import com.mobaide.app.ui.theme.ChromeFontFamily
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.mobaide.app.data.network.dto.AgentSummaryResponse
import com.mobaide.app.data.securechannel.AgentSecurityState
import com.mobaide.app.data.securechannel.stateOf
import com.mobaide.app.ui.securechannel.AgentSecurityAction
import com.mobaide.app.ui.securechannel.AgentSecurityLine
import com.mobaide.app.ui.securechannel.BlockEnrolmentPrompt
import com.mobaide.app.ui.securechannel.EnrolDialogState
import com.mobaide.app.ui.securechannel.EnrolmentDialogs
import androidx.compose.material.icons.filled.ContentPaste
import androidx.hilt.navigation.compose.hiltViewModel
import com.mobaide.app.ui.securechannel.DeviceApprovalHost
import com.mobaide.app.ui.securechannel.DeviceApprovalViewModel
import com.mobaide.app.ui.securechannel.SecureChannelCopy
import com.mobaide.app.ui.securechannel.SecureStepsDialog
import com.mobaide.app.ui.common.GraceBannerSection

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun AgentListScreen(
    viewModel: AgentListViewModel,
    onAgentConnected: () -> Unit,
    onSettingsClick: () -> Unit,
    onAgentSettings: () -> Unit,
    onGetApproval: () -> Unit = {},
    approvalViewModel: DeviceApprovalViewModel = hiltViewModel(),
) {
    val uiState by viewModel.uiState.collectAsStateWithLifecycle()
    // The paste box of decision D10: a code as text, for a computer whose code cannot be scanned.
    var showPasteBox by remember { mutableStateOf(false) }
    val snackbarHostState = remember { SnackbarHostState() }
    val qrScanLauncher = rememberQrPairingScanner()
    // The steps of "Secure this computer", for the state of the row that asked.
    var secureSteps by remember { mutableStateOf<AgentSecurityState?>(null) }

    LaunchedEffect(qrScanLauncher) {
        qrScanLauncher.warmUp()
    }

    LaunchedEffect(qrScanLauncher) {
        viewModel.scanRequests.collect {
            qrScanLauncher.launchText { result -> viewModel.onCodeText(result) }
        }
    }

    LaunchedEffect(Unit) {
        viewModel.approvalCodes.collect(approvalViewModel::onCodeText)
    }

    LaunchedEffect(Unit) {
        viewModel.navigateToSessions.collect {
            onAgentConnected()
        }
    }

    LaunchedEffect(Unit) {
        viewModel.navigateToAgentSettings.collect {
            onAgentSettings()
        }
    }

    LaunchedEffect(Unit) {
        viewModel.messages.collect { snackbarHostState.showSnackbar(it) }
    }

    LaunchedEffect(uiState.error) {
        uiState.error?.let { error ->
            snackbarHostState.showSnackbar(error)
            viewModel.clearError()
        }
    }

    BlockEnrolmentPrompt(
        active = uiState.qrPairing != QrPairingState.Idle ||
            uiState.enrol != EnrolDialogState.Hidden ||
            uiState.isScannerLaunching ||
            secureSteps != null ||
            showPasteBox ||
            uiState.pairAgainAgent != null ||
            uiState.removal != null ||
            uiState.showInstallSheet,
    )

    PixelScaffold(
        topBar = {
            PixelTopBar(
                title = { Text("My Agents") },
                actions = {
                    AgentListOverflowMenu(
                        onPasteCode = { showPasteBox = true },
                        onShowInstall = viewModel::showInstallSheet,
                    )
                    PixelIconButton(Icons.Default.Settings, "Settings", onClick = onSettingsClick)
                },
            )
        },
        floatingActionButton = {
            ScanQrFab(onClick = viewModel::onScanQrClicked)
        },
        snackbarHost = { PixelSnackbarHost(snackbarHostState) },
    ) { padding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(padding),
        ) {
            GraceBannerSection()
            if (uiState.isScannerLaunching) {
                LinearProgressIndicator(modifier = Modifier.fillMaxWidth())
            }
            PullToRefreshBox(
                isRefreshing = uiState.isLoading,
                onRefresh = viewModel::refresh,
                modifier = Modifier.fillMaxSize(),
            ) {
                if (uiState.agents.isEmpty() && !uiState.isLoading) {
                    EmptyAgentsState(
                        onShowInstallClick = viewModel::showInstallSheet,
                        onScanClick = viewModel::onScanQrClicked,
                        onPasteCodeClick = { showPasteBox = true },
                    )
                } else {
                    LazyColumn(
                        modifier = Modifier.fillMaxSize(),
                        verticalArrangement = Arrangement.spacedBy(8.dp),
                        contentPadding = androidx.compose.foundation.layout.PaddingValues(
                            horizontal = 16.dp,
                            vertical = 8.dp,
                        ),
                    ) {
                        items(uiState.agents, key = { it.agent_id }) { agent ->
                            AgentCard(
                                agent = agent,
                                isConnected = agent.agent_id == uiState.connectedAgentId,
                                isConnecting = uiState.isConnecting,
                                onClick = { viewModel.connectToAgent(agent) },
                                onSettings = { viewModel.openAgentSettings(agent) },
                                onPairAgain = { viewModel.showPairAgain(agent) },
                                onDelete = { viewModel.askRemove(agent) },
                                security = uiState.security.takeIf { it.ready }?.stateOf(
                                    agent.agent_id,
                                    agent.agent_protocol_version,
                                    agent.online,
                                ),
                                onSecure = { state -> secureSteps = state },
                                onGetApproval = onGetApproval,
                                onRetryKeys = viewModel::retryKeys,
                            )
                        }
                    }
                }
            }
        }

        if (uiState.isConnecting) {
            Box(
                modifier = Modifier.fillMaxSize(),
                contentAlignment = Alignment.Center,
            ) {
                PixelBlinkCursor()
            }
        }
    }

    uiState.pairAgainAgent?.let { agent ->
        PairAgainDialog(
            agentName = agent.name,
            onScan = {
                viewModel.dismissPairAgain()
                viewModel.onScanQrClicked()
            },
            onPaste = {
                viewModel.dismissPairAgain()
                showPasteBox = true
            },
            onDismiss = viewModel::dismissPairAgain,
        )
    }

    uiState.removal?.let { removal ->
        RemoveAgentDialog(
            state = removal.against(uiState.agents),
            onConfirm = viewModel::confirmRemove,
            onDismiss = viewModel::dismissRemove,
        )
    }

    QrPairingDialogs(
        state = uiState.qrPairing,
        onConfirm = viewModel::confirmQrClaim,
        onKeepWaiting = viewModel::keepWaiting,
        onDismiss = viewModel::dismissQrPairing,
        blockOf = { agentId ->
            val version = uiState.agents.firstOrNull { it.agent_id == agentId }?.agent_protocol_version
            uiState.security.takeIf { it.ready }?.stateOf(agentId, version)?.takeIf { it.isBlocking }
        },
        onSecure = { state ->
            viewModel.dismissQrPairing()
            secureSteps = state
        },
    )

    secureSteps?.let { state ->
        SecureStepsDialog(
            state = state,
            onScan = {
                secureSteps = null
                viewModel.onScanQrClicked()
            },
            onDismiss = { secureSteps = null },
            onGetApproval = {
                secureSteps = null
                onGetApproval()
            },
            onPaste = {
                secureSteps = null
                showPasteBox = true
            },
        )
    }

    EnrolmentDialogs(
        state = uiState.enrol,
        onConfirmReplace = viewModel::confirmReplaceKey,
        onDismiss = viewModel::dismissEnrol,
    )

    if (showPasteBox) {
        PasteCodeDialog(
            onSubmit = { text ->
                showPasteBox = false
                viewModel.onCodeText(Result.success(text))
            },
            onDismiss = { showPasteBox = false },
        )
    }

    DeviceApprovalHost(approvalViewModel)

    if (uiState.showInstallSheet) {
        InstallCommandsSheet(onDismiss = viewModel::dismissInstallSheet)
    }
}

/** `internal` (vs the screen file's usual `private`) so `AgentListScreenTest` can compose it directly. */
@Composable
internal fun ScanQrFab(onClick: () -> Unit) {
    val source = remember { MutableInteractionSource() }
    val pressed by source.collectIsPressedAsState()
    ExtendedFloatingActionButton(
        onClick = onClick,
        icon = { Icon(Icons.Default.QrCodeScanner, contentDescription = null) },
        text = { Text("Scan to add") },
        modifier = Modifier
            .hardShadow(MaterialTheme.pixel.btnShadow, visible = !pressed)
            .pressTravel(pressed),
        elevation = FloatingActionButtonDefaults.elevation(0.dp, 0.dp, 0.dp, 0.dp),
        interactionSource = source,
    )
}

/** `internal` (vs the screen file's usual `private`) so `AgentListScreenTest` can compose it directly. */
@Composable
internal fun AgentListOverflowMenu(
    onPasteCode: () -> Unit,
    onShowInstall: () -> Unit,
) {
    var menuExpanded by remember { mutableStateOf(false) }
    Box {
        PixelIconButton(Icons.Default.MoreVert, "More options", onClick = { menuExpanded = true })
        DropdownMenu(
            expanded = menuExpanded,
            onDismissRequest = { menuExpanded = false },
        ) {
            // The path that works when the host's screen is not somewhere a
            // camera can see it: an SSH session, a VM console, another room.
            DropdownMenuItem(
                text = { Text(PASTE_CODE_ACTION) },
                onClick = {
                    menuExpanded = false
                    onPasteCode()
                },
                leadingIcon = {
                    Icon(Icons.Default.ContentPaste, contentDescription = null)
                },
                modifier = Modifier.testTag("agent_list_paste_code"),
            )
            DropdownMenuItem(
                text = { Text("Show install commands") },
                onClick = {
                    menuExpanded = false
                    onShowInstall()
                },
                leadingIcon = {
                    Icon(Icons.Default.Terminal, contentDescription = null)
                },
            )
        }
    }
}

/** `internal` (vs the screen file's usual `private`) so `AgentListScreenTest` can compose it directly. */
@Composable
internal fun EmptyAgentsState(
    onShowInstallClick: () -> Unit,
    onScanClick: () -> Unit,
    onPasteCodeClick: () -> Unit,
) {
    // Centered while it fits, scrollable once it does not: in landscape, at
    // large font scales, or under the grace banner the two steps plus their
    // fallbacks outgrow the viewport, and a plain Box would clip the last one
    // out of reach. `heightIn` must precede `padding`, or the 32dp would be
    // added on top of a full-viewport minimum and the state would always
    // scroll by 64dp.
    BoxWithConstraints(modifier = Modifier.fillMaxSize()) {
        Column(
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(16.dp, Alignment.CenterVertically),
            modifier = Modifier
                .verticalScroll(rememberScrollState())
                .heightIn(min = maxHeight)
                .fillMaxWidth()
                .padding(32.dp),
        ) {
            Box(
                modifier = Modifier
                    .size(96.dp)
                    .background(MaterialTheme.colorScheme.surfaceContainerHighest)
                    .pixelFrame(MaterialTheme.pixel.rule),
                contentAlignment = Alignment.Center,
            ) {
                Icon(
                    Icons.Default.QrCodeScanner,
                    contentDescription = null,
                    modifier = Modifier.size(56.dp),
                    tint = MaterialTheme.colorScheme.onSecondaryContainer,
                )
            }
            Text(
                text = "No agents yet",
                style = MaterialTheme.typography.titleLarge,
                color = MaterialTheme.colorScheme.onSurface,
            )
            Text(
                text = "Install mobaide-agent on a host machine. The agent will display " +
                    "a pairing QR after install — scan it here to finish setup.",
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                textAlign = TextAlign.Center,
            )
            Text(
                text = "1. Install on your host",
                style = MaterialTheme.typography.labelLarge,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            PixelButton(
                style = PixelButtonStyle.Primary,
                onClick = onShowInstallClick,
                contentPadding = ButtonDefaults.ButtonWithIconContentPadding,
            ) {
                Icon(
                    Icons.Default.Terminal,
                    contentDescription = null,
                    modifier = Modifier.size(ButtonDefaults.IconSize),
                )
                Spacer(modifier = Modifier.width(ButtonDefaults.IconSpacing))
                Text("Show install commands")
            }
            Text(
                text = "2. Scan the pairing QR shown after install",
                style = MaterialTheme.typography.labelLarge,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                textAlign = TextAlign.Center,
            )
            PixelButton(
                onClick = onScanClick,
                contentPadding = ButtonDefaults.ButtonWithIconContentPadding,
            ) {
                Icon(
                    Icons.Default.QrCodeScanner,
                    contentDescription = null,
                    modifier = Modifier.size(ButtonDefaults.IconSize),
                )
                Spacer(modifier = Modifier.width(ButtonDefaults.IconSpacing))
                Text("Scan QR code")
            }
            // The path that works when the host's screen is not somewhere a
            // camera can see it — an SSH session, a VM console, another room.
            PixelTextButton(onClick = onPasteCodeClick) {
                Text(PASTE_CODE_INSTEAD)
            }
        }
    }
}

@Composable
private fun QrPairingDialogs(
    state: QrPairingState,
    onConfirm: () -> Unit,
    onKeepWaiting: () -> Unit,
    onDismiss: () -> Unit,
    /** The state that keeps this device out of an agent, or null. */
    blockOf: (agentId: String) -> AgentSecurityState?,
    onSecure: (AgentSecurityState) -> Unit,
) {
    when (state) {
        QrPairingState.Idle -> Unit
        is QrPairingState.Confirming -> PixelAlertDialog(
            onDismissRequest = onDismiss,
            title = { Text("Pair this agent?") },
            text = {
                Text(
                    "Relay: ${state.payload.relayUrl}\n" +
                    "Pairing code: ${state.payload.nonce.take(8)}…\n" +
                    "Expires ${expiresInMessage(state.payload.expUnix, System.currentTimeMillis() / 1000)}.",
                )
            },
            confirmButton = {
                PixelTextButton(onClick = onConfirm) { Text("Pair") }
            },
            dismissButton = {
                PixelTextButton(onClick = onDismiss) { Text("Cancel") }
            },
        )
        is QrPairingState.Claiming -> PixelAlertDialog(
            onDismissRequest = {},
            title = { Text("Pairing…") },
            text = {
                Box(
                    modifier = Modifier.fillMaxWidth(),
                    contentAlignment = Alignment.Center,
                ) {
                    PixelBlinkCursor()
                }
            },
            confirmButton = {},
        )
        is QrPairingState.WaitingForOnline -> PixelAlertDialog(
            // The watcher coroutine owns the timeout — letting the user
            // dismiss only abandons the wait, it does not cancel the
            // server-side claim (which has already succeeded). The dismiss
            // button is wired so a user who wants to stop watching can.
            onDismissRequest = onDismiss,
            title = { Text("Waiting for agent…") },
            text = {
                Column {
                    Text(
                        "Pairing request accepted. Waiting for " +
                            "${state.friendlyName} (${state.agentId.take(8)}…) " +
                            "to come online.",
                    )
                    Spacer(modifier = Modifier.size(12.dp))
                    Box(
                        modifier = Modifier.fillMaxWidth(),
                        contentAlignment = Alignment.Center,
                    ) {
                        PixelBlinkCursor()
                    }
                    Spacer(modifier = Modifier.size(12.dp))
                    Text(
                        "Elapsed: ${state.elapsedSeconds}s / " +
                            "$WAIT_FOR_ONLINE_TIMEOUT_SECONDS s",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            },
            confirmButton = {},
            dismissButton = {
                PixelTextButton(onClick = onDismiss) { Text("Stop waiting") }
            },
        )
        is QrPairingState.WaitTimedOut -> PixelAlertDialog(
            onDismissRequest = onDismiss,
            title = { Text("Agent not online yet") },
            text = {
                Text(
                    buildWaitTimeoutMessage(
                        friendlyName = state.friendlyName,
                        wsDeliveredAtClaim = state.wsDeliveredAtClaim,
                    ),
                )
            },
            confirmButton = {
                PixelButton(onClick = onKeepWaiting) { Text("Keep waiting") }
            },
            dismissButton = {
                PixelTextButton(onClick = onDismiss) { Text("Close") }
            },
        )
        is QrPairingState.Success -> when (val block = blockOf(state.agentId)) {
            null -> PixelAlertDialog(
                onDismissRequest = onDismiss,
                title = { Text("Paired") },
                text = {
                    Text(
                        "Agent ${state.friendlyName} (${state.agentId}) " +
                            "has been paired to your account.",
                    )
                },
                confirmButton = {
                    PixelTextButton(onClick = onDismiss) { Text("OK") }
                },
            )
            // A code with no agent key pairs the computer, and enrols no device.
            AgentSecurityState.UpdateComputer -> PixelAlertDialog(
                onDismissRequest = onDismiss,
                title = { Text("Paired") },
                text = { Text(SecureChannelCopy.pairedNotEnrolled(SecureChannelCopy.UPDATE_COMPUTER)) },
                confirmButton = {
                    PixelTextButton(onClick = onDismiss) { Text("OK") }
                },
            )
            else -> PixelAlertDialog(
                onDismissRequest = onDismiss,
                title = { Text("Paired") },
                text = { Text(SecureChannelCopy.pairedNotEnrolled(SecureChannelCopy.PAIRED_SECURE_NEXT)) },
                confirmButton = {
                    PixelButton(text = SecureChannelCopy.SECURE_ACTION, onClick = { onSecure(block) })
                },
                dismissButton = {
                    PixelTextButton(onClick = onDismiss) { Text("Close") }
                },
            )
        }
        is QrPairingState.Error -> PixelAlertDialog(
            onDismissRequest = onDismiss,
            title = { Text("Pairing failed") },
            text = { Text(state.message) },
            confirmButton = {
                PixelButton(onClick = onDismiss) { Text("Close") }
            },
        )
    }
}

@Composable
private fun AgentCard(
    agent: AgentSummaryResponse,
    isConnected: Boolean,
    isConnecting: Boolean,
    onClick: () -> Unit,
    onSettings: () -> Unit,
    onPairAgain: () -> Unit,
    onDelete: () -> Unit,
    security: AgentSecurityState?,
    onSecure: (AgentSecurityState) -> Unit,
    onGetApproval: () -> Unit,
    onRetryKeys: () -> Unit,
) {
    var menuExpanded by remember { mutableStateOf(false) }

    Card(
        modifier = Modifier
            .fillMaxWidth()
            .clickable(enabled = !isConnecting) { onClick() },
        border = BorderStroke(2.dp, MaterialTheme.pixel.surface2),
        elevation = CardDefaults.cardElevation(defaultElevation = 0.dp),
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(16.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            val statusColor = if (agent.online) MaterialTheme.pixel.statusRunning else MaterialTheme.pixel.statusStopped
            PixelStatusDot(color = statusColor)

            Spacer(modifier = Modifier.width(12.dp))

            Column(modifier = Modifier.weight(1f)) {
                Text(
                    text = agent.name,
                    style = MaterialTheme.typography.titleMedium,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Text(
                    text = agent.agent_id,
                    style = MaterialTheme.typography.bodySmall,
                    fontFamily = ChromeFontFamily,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                Text(
                    text = if (agent.online) "Online" else "Offline",
                    style = MaterialTheme.typography.labelSmall,
                    color = if (agent.online) MaterialTheme.pixel.statusRunning else MaterialTheme.pixel.statusStopped,
                )
                if (security != null) {
                    AgentSecurityLine(state = security)
                    AgentSecurityAction(
                        state = security,
                        onSecure = { onSecure(security) },
                        onGetApproval = onGetApproval,
                        onRetryKeys = onRetryKeys,
                    )
                }
            }

            if (isConnected && agent.online && security?.isBlocking != true) {
                Icon(
                    Icons.Default.CheckCircle,
                    contentDescription = "Connected",
                    tint = MaterialTheme.pixel.statusRunning,
                    modifier = Modifier.size(24.dp),
                )
                Spacer(modifier = Modifier.width(4.dp))
            }

            Box {
                IconButton(onClick = { menuExpanded = true }) {
                    Icon(Icons.Default.MoreVert, contentDescription = "Options")
                }
                DropdownMenu(
                    expanded = menuExpanded,
                    onDismissRequest = { menuExpanded = false },
                ) {
                    DropdownMenuItem(
                        text = { Text("Settings") },
                        onClick = {
                            menuExpanded = false
                            onSettings()
                        },
                        enabled = !isConnecting,
                        leadingIcon = {
                            Icon(Icons.Default.Settings, contentDescription = null)
                        },
                    )
                    DropdownMenuItem(
                        text = { Text("Pair again") },
                        onClick = {
                            menuExpanded = false
                            onPairAgain()
                        },
                        leadingIcon = {
                            Icon(Icons.Default.Refresh, contentDescription = null)
                        },
                    )
                    DropdownMenuItem(
                        text = {
                            Text(
                                "Remove",
                                color = MaterialTheme.colorScheme.error,
                            )
                        },
                        onClick = {
                            menuExpanded = false
                            onDelete()
                        },
                        leadingIcon = {
                            Icon(
                                Icons.Default.Delete,
                                contentDescription = null,
                                tint = MaterialTheme.colorScheme.error,
                            )
                        },
                    )
                }
            }
        }
    }
}
