package com.mobaide.app.ui.devices

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Refresh
import com.mobaide.app.ui.common.pixel.PixelAlertDialog
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import com.mobaide.app.ui.common.pixel.PixelBlinkCursor
import com.mobaide.app.ui.common.pixel.PixelIconButton
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import com.mobaide.app.ui.common.pixel.PixelButton
import com.mobaide.app.ui.common.pixel.PixelButtonStyle
import com.mobaide.app.ui.common.pixel.PixelScaffold
import com.mobaide.app.ui.common.pixel.PixelSnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
import com.mobaide.app.ui.common.pixel.PixelTextButton
import com.mobaide.app.ui.common.pixel.PixelTopBar
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import com.mobaide.app.ui.theme.ChromeFontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.mobaide.app.data.network.dto.DeviceResponse
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import com.mobaide.app.data.securechannel.ComputerRemoval
import com.mobaide.app.data.securechannel.RemovalStatus
import com.mobaide.app.data.securechannel.WaitingOrder
import android.text.format.DateFormat
import java.util.Date
import com.mobaide.app.ui.theme.pixel
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.tooling.preview.Preview
import androidx.hilt.navigation.compose.hiltViewModel
import com.mobaide.app.ui.chat.parseIsoMillis
import com.mobaide.app.ui.securechannel.DeviceApprovalCopy
import com.mobaide.app.ui.securechannel.DeviceApprovalHost
import com.mobaide.app.ui.securechannel.DeviceApprovalViewModel
import com.mobaide.app.ui.securechannel.SecureChannelCopy
import com.mobaide.app.ui.theme.MobaideTheme

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun DevicesScreen(
    viewModel: DevicesViewModel,
    onBack: () -> Unit,
    onGetApproval: () -> Unit = {},
    approvalViewModel: DeviceApprovalViewModel = hiltViewModel(),
) {
    val uiState by viewModel.uiState.collectAsStateWithLifecycle()
    val snackbarHostState = remember { SnackbarHostState() }

    LaunchedEffect(uiState.error) {
        uiState.error?.let {
            snackbarHostState.showSnackbar(it)
            viewModel.clearError()
        }
    }

    PixelScaffold(
        topBar = {
            PixelTopBar(
                title = { Text("My devices") },
                navigationIcon = {
                    IconButton(onClick = onBack) {
                        Icon(
                            Icons.AutoMirrored.Filled.ArrowBack,
                            contentDescription = "Back",
                        )
                    }
                },
                actions = {
                    PixelIconButton(Icons.Default.Refresh, "Refresh", onClick = { viewModel.refresh() })
                },
            )
        },
        snackbarHost = { PixelSnackbarHost(snackbarHostState) },
    ) { padding ->
        DevicesContent(
            padding = padding,
            devices = uiState.devices,
            currentDeviceId = uiState.currentDeviceId,
            isLoading = uiState.isLoading,
            removalSending = uiState.removalSending,
            waitingOrders = uiState.waitingOrders,
            onRefresh = viewModel::refresh,
            onRevokeClick = viewModel::showRevokeConfirm,
            header = {
                EncryptionApprovalCard(
                    onApprove = approvalViewModel::open,
                    onGetApproval = onGetApproval,
                )
            },
        )
    }

    DeviceApprovalHost(approvalViewModel)

    uiState.removal?.let { removal ->
        ComputerRemovalDialog(removal = removal, onDismiss = viewModel::dismissRemoval)
    }

    uiState.revokeTarget?.let { target ->
        val isCurrent = target.device_id == uiState.currentDeviceId
        PixelAlertDialog(
            onDismissRequest = viewModel::dismissRevokeConfirm,
            title = { Text("Revoke device?") },
            text = {
                Text(
                    if (isCurrent) {
                        "Revoking this device signs you out right away. " +
                            "You can sign back in afterwards. " +
                            "Every agent paired with it is signed out too."
                    } else {
                        "${target.name ?: target.device_id} will be signed out " +
                            "right away. Every agent paired with it is " +
                            "signed out too."
                    }
                )
            },
            confirmButton = {
                PixelButton(
                    text = "Revoke",
                    onClick = { viewModel.confirmRevoke(target) },
                    style = PixelButtonStyle.Danger,
                )
            },
            dismissButton = {
                PixelTextButton(onClick = viewModel::dismissRevokeConfirm) {
                    Text("Cancel")
                }
            },
        )
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun DevicesContent(
    padding: PaddingValues,
    devices: List<DeviceResponse>,
    currentDeviceId: String?,
    isLoading: Boolean,
    onRefresh: () -> Unit,
    onRevokeClick: (DeviceResponse) -> Unit,
    removalSending: Boolean = false,
    waitingOrders: List<WaitingOrder> = emptyList(),
    header: @Composable () -> Unit = {},
) {
    PullToRefreshBox(
        isRefreshing = isLoading,
        onRefresh = onRefresh,
        modifier = Modifier.fillMaxSize().padding(padding),
    ) {
        LazyColumn(
            modifier = Modifier.fillMaxSize(),
            contentPadding = PaddingValues(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            item(key = "encryption") { header() }
            if (waitingOrders.isNotEmpty()) {
                item(key = "waiting_orders") { WaitingOrdersCard(waitingOrders) }
            }
            if (removalSending) {
                item(key = "removal_sending") {
                    Row(
                        modifier = Modifier.fillMaxWidth().padding(horizontal = 8.dp).testTag("devices_removal_sending"),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        PixelBlinkCursor()
                        Text(DeviceApprovalCopy.REMOVAL_SENDING, style = MaterialTheme.typography.bodyMedium)
                    }
                }
            }
            when {
                isLoading && devices.isEmpty() -> item(key = "loading") {
                    Box(modifier = Modifier.fillMaxWidth().padding(24.dp), contentAlignment = Alignment.Center) {
                        PixelBlinkCursor()
                    }
                }
                devices.isEmpty() -> item(key = "empty") {
                    Text(
                        text = "No devices yet. Pair an agent to register this device.",
                        modifier = Modifier.padding(horizontal = 8.dp, vertical = 24.dp),
                        style = MaterialTheme.typography.bodyMedium,
                    )
                }
                else -> items(devices, key = { it.device_id }) { device ->
                    DeviceCard(
                        device = device,
                        isCurrent = device.device_id == currentDeviceId,
                        onRevokeClick = { onRevokeClick(device) },
                    )
                }
            }
        }
    }
}

/** The result of an account device removal on each encrypted computer. */
@Composable
internal fun ComputerRemovalDialog(removal: List<ComputerRemoval>, onDismiss: () -> Unit) {
    PixelAlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(removalTitle(removal)) },
        text = {
            Column(
                modifier = Modifier
                    .verticalScroll(rememberScrollState())
                    .testTag("devices_removal_results"),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                removal.forEach { computer ->
                    Column {
                        Text(computer.agentName, style = MaterialTheme.typography.titleSmall)
                        Text(
                            text = removalStatusText(computer),
                            style = MaterialTheme.typography.bodySmall,
                            color = when (computer.status) {
                                RemovalStatus.SENT -> MaterialTheme.pixel.ok
                                RemovalStatus.QUEUED -> MaterialTheme.pixel.warning
                                else -> MaterialTheme.colorScheme.error
                            },
                        )
                    }
                }
            }
        },
        confirmButton = {
            PixelButton(text = DeviceApprovalCopy.OK, onClick = onDismiss)
        },
    )
}

/** "Removed" only when every computer of the report removed the device. */
internal fun removalTitle(removal: List<ComputerRemoval>): String =
    if (removal.all { it.status == RemovalStatus.SENT }) {
        DeviceApprovalCopy.REMOVAL_TITLE
    } else {
        DeviceApprovalCopy.REMOVAL_TITLE_PARTIAL
    }

private fun removalStatusText(computer: ComputerRemoval): String = when (computer.status) {
    RemovalStatus.SENT -> DeviceApprovalCopy.REMOVAL_SENT
    RemovalStatus.QUEUED -> DeviceApprovalCopy.REMOVAL_QUEUED
    RemovalStatus.NO_KEY -> DeviceApprovalCopy.REMOVAL_NO_KEY
    RemovalStatus.NOT_SAVED -> DeviceApprovalCopy.removalNotSaved(computer.detail)
    RemovalStatus.REFUSED -> DeviceApprovalCopy.removalRefused(computer.detail)
}

/**
 * The two ways to share encryption between the devices of the account: this
 * device approves a new one, or another device approves this one.
 */
@Composable
internal fun EncryptionApprovalCard(
    onApprove: () -> Unit,
    onGetApproval: () -> Unit,
    modifier: Modifier = Modifier,
) {
    Card(
        modifier = modifier.fillMaxWidth().testTag("devices_encryption_card"),
        elevation = CardDefaults.cardElevation(defaultElevation = 2.dp),
    ) {
        Column(
            modifier = Modifier.padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Text(
                text = SecureChannelCopy.SECTION_TITLE,
                style = MaterialTheme.typography.titleMedium,
                fontWeight = FontWeight.SemiBold,
            )
            Text(
                text = DeviceApprovalCopy.ACCOUNT_DEVICES_HINT,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            PixelButton(
                text = DeviceApprovalCopy.APPROVE_ACTION,
                onClick = onApprove,
                modifier = Modifier.testTag("devices_approve_new"),
            )
            PixelTextButton(onClick = onGetApproval, modifier = Modifier.testTag("devices_get_approval")) {
                Text(SecureChannelCopy.GET_APPROVAL_ACTION)
            }
        }
    }
}

/**
 * The orders of this device that have not reached their computers yet, in
 * queue order. A row goes when its order leaves the queue.
 */
@Composable
internal fun WaitingOrdersCard(orders: List<WaitingOrder>, modifier: Modifier = Modifier) {
    val context = LocalContext.current
    Card(
        modifier = modifier.fillMaxWidth().testTag("devices_waiting_orders"),
        elevation = CardDefaults.cardElevation(defaultElevation = 2.dp),
    ) {
        Column(
            modifier = Modifier.padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Text(
                text = DeviceApprovalCopy.WAITING_TITLE,
                modifier = Modifier.semantics { heading() },
                style = MaterialTheme.typography.titleMedium,
                fontWeight = FontWeight.SemiBold,
            )
            orders.forEach { order ->
                Column(modifier = Modifier.testTag("devices_waiting_order")) {
                    Text(
                        text = when (order.kind) {
                            WaitingOrder.Kind.REMOVE -> DeviceApprovalCopy.waitingRemove(order.deviceName)
                            WaitingOrder.Kind.ADD -> DeviceApprovalCopy.waitingApprove(order.deviceName)
                        },
                        style = MaterialTheme.typography.titleSmall,
                    )
                    Text(
                        text = order.agentName ?: DeviceApprovalCopy.WAITING_UNKNOWN_COMPUTER,
                        style = MaterialTheme.typography.bodySmall,
                    )
                    Text(
                        text = DeviceApprovalCopy.waitingSince(shortDateTime(context, order.createdAtMs)),
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
            Text(
                text = DeviceApprovalCopy.WAITING_NOTE,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

/** The short local date and time of the device, with its 12- or 24-hour setting. */
private fun shortDateTime(context: android.content.Context, timeMs: Long): String {
    val date = Date(timeMs)
    return "${DateFormat.getDateFormat(context).format(date)} ${DateFormat.getTimeFormat(context).format(date)}"
}

private fun relayDateTime(context: android.content.Context, iso: String): String =
    parseIsoMillis(iso)?.let { shortDateTime(context, it) } ?: iso

private val PREVIEW_WAITING_ORDERS = listOf(
    WaitingOrder("r1", WaitingOrder.Kind.REMOVE, "Pixel 7", "workstation", 1_765_000_000_000L),
    WaitingOrder("r2", WaitingOrder.Kind.ADD, null, null, 1_765_100_000_000L),
)

@Preview(name = "Waiting orders light", showBackground = true)
@Composable
private fun WaitingOrdersCardPreviewLight() {
    MobaideTheme(darkTheme = false) { WaitingOrdersCard(PREVIEW_WAITING_ORDERS, Modifier.padding(16.dp)) }
}

@Preview(name = "Waiting orders dark", showBackground = true, backgroundColor = 0xFF121212)
@Composable
private fun WaitingOrdersCardPreviewDark() {
    MobaideTheme(darkTheme = true) { WaitingOrdersCard(PREVIEW_WAITING_ORDERS, Modifier.padding(16.dp)) }
}

@Preview(name = "Encryption card light", showBackground = true)
@Composable
private fun EncryptionApprovalCardPreviewLight() {
    MobaideTheme(darkTheme = false) { EncryptionApprovalCard({}, {}, Modifier.padding(16.dp)) }
}

@Preview(name = "Encryption card dark", showBackground = true, backgroundColor = 0xFF121212)
@Composable
private fun EncryptionApprovalCardPreviewDark() {
    MobaideTheme(darkTheme = true) { EncryptionApprovalCard({}, {}, Modifier.padding(16.dp)) }
}

@Composable
private fun DeviceCard(
    device: DeviceResponse,
    isCurrent: Boolean,
    onRevokeClick: () -> Unit,
) {
    val context = LocalContext.current
    Card(
        modifier = Modifier.fillMaxWidth(),
        elevation = CardDefaults.cardElevation(defaultElevation = 2.dp),
    ) {
        Column(modifier = Modifier.padding(16.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        text = device.name ?: DeviceApprovalCopy.UNNAMED_DEVICE,
                        style = MaterialTheme.typography.titleMedium,
                        fontWeight = FontWeight.SemiBold,
                    )
                    if (isCurrent) {
                        Text(
                            text = "This device",
                            style = MaterialTheme.typography.labelMedium,
                            color = MaterialTheme.colorScheme.primary,
                        )
                    }
                }
                PixelButton(onClick = onRevokeClick, style = PixelButtonStyle.DangerOutline) {
                    Text("Revoke")
                }
            }
            Spacer(modifier = Modifier.height(8.dp))
            HorizontalDivider(thickness = 2.dp)
            Spacer(modifier = Modifier.height(8.dp))
            Text(
                text = "Device id",
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            Text(
                text = device.device_id,
                style = MaterialTheme.typography.bodySmall,
                fontFamily = ChromeFontFamily,
            )
            Spacer(modifier = Modifier.height(8.dp))
            Text(
                text = "Added: ${relayDateTime(context, device.created_at)}",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            Text(
                text = "Last seen: ${device.last_seen_at?.let { relayDateTime(context, it) } ?: "—"}",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}
