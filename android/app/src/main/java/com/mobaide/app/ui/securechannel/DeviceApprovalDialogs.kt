package com.mobaide.app.ui.securechannel

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.QrCodeScanner
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.mobaide.app.data.securechannel.ComputerApproval
import com.mobaide.app.data.securechannel.ComputerApprovalStatus
import com.mobaide.app.ui.agents.rememberQrPairingScanner
import com.mobaide.app.ui.common.SecretTextField
import com.mobaide.app.ui.common.pixel.PixelAlertDialog
import com.mobaide.app.ui.common.pixel.PixelBlinkCursor
import com.mobaide.app.ui.common.pixel.PixelButton
import com.mobaide.app.ui.common.pixel.PixelButtonStyle
import com.mobaide.app.ui.common.pixel.PixelTextButton
import com.mobaide.app.ui.theme.MobaideTheme
import com.mobaide.app.ui.theme.pixel

/** The dialogs of [DeviceApprovalViewModel], with the scanner that feeds it. */
@Composable
fun DeviceApprovalHost(viewModel: DeviceApprovalViewModel) {
    val state by viewModel.state.collectAsStateWithLifecycle()
    val scanner = rememberQrPairingScanner()
    BlockEnrolmentPrompt(active = state != ApprovalDialogState.Hidden)
    DeviceApprovalDialogs(
        state = state,
        onScan = { scanner.launchText(viewModel::onScanResult) },
        onCodeText = viewModel::onCodeText,
        onContinue = viewModel::continueAfterWarning,
        onApprove = viewModel::approve,
        onDismiss = viewModel::dismiss,
    )
}

@Composable
fun DeviceApprovalDialogs(
    state: ApprovalDialogState,
    onScan: () -> Unit,
    onCodeText: (String) -> Unit,
    onContinue: () -> Unit,
    onApprove: () -> Unit,
    onDismiss: () -> Unit,
) {
    when (state) {
        ApprovalDialogState.Hidden -> Unit
        is ApprovalDialogState.Input -> ApprovalInputDialog(state.error, onScan, onCodeText, onDismiss)
        ApprovalDialogState.Checking -> WorkingDialog(DeviceApprovalCopy.CHECKING_CODE)
        is ApprovalDialogState.Working -> WorkingDialog(DeviceApprovalCopy.APPROVING)
        is ApprovalDialogState.BrowserWarning -> PixelAlertDialog(
            onDismissRequest = onDismiss,
            title = { Text(DeviceApprovalCopy.BROWSER_WARNING_TITLE) },
            text = {
                Column(
                    modifier = Modifier.verticalScroll(rememberScrollState()),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Text(state.name, style = MaterialTheme.typography.titleMedium)
                    Text(
                        text = DeviceApprovalCopy.BROWSER_WARNING_TEXT,
                        modifier = Modifier.testTag("approval_browser_warning"),
                    )
                }
            },
            confirmButton = {
                PixelButton(text = DeviceApprovalCopy.CONTINUE, onClick = onContinue)
            },
            dismissButton = {
                PixelTextButton(onClick = onDismiss) { Text(DeviceApprovalCopy.CANCEL) }
            },
        )
        is ApprovalDialogState.Confirm -> PixelAlertDialog(
            onDismissRequest = onDismiss,
            title = { Text(DeviceApprovalCopy.CONFIRM_TITLE) },
            text = {
                Text(
                    text = DeviceApprovalCopy.confirmText(state.name, state.platform),
                    modifier = Modifier.verticalScroll(rememberScrollState()),
                )
            },
            confirmButton = {
                PixelButton(
                    text = DeviceApprovalCopy.APPROVE,
                    onClick = onApprove,
                    modifier = Modifier.testTag("approval_confirm"),
                    style = PixelButtonStyle.Primary,
                )
            },
            dismissButton = {
                PixelTextButton(onClick = onDismiss) { Text(DeviceApprovalCopy.CANCEL) }
            },
        )
        is ApprovalDialogState.Done -> ResultDialog(
            title = approvalTitle(state.computers),
            message = state.name,
            computers = state.computers,
            onDismiss = onDismiss,
        )
        ApprovalDialogState.NoComputers -> ResultDialog(
            title = DeviceApprovalCopy.FAILED_TITLE,
            message = DeviceApprovalCopy.NO_COMPUTERS,
            computers = emptyList(),
            onDismiss = onDismiss,
        )
        is ApprovalDialogState.Failed -> ResultDialog(
            title = DeviceApprovalCopy.FAILED_TITLE,
            message = state.message,
            computers = state.computers,
            onDismiss = onDismiss,
        )
        is ApprovalDialogState.NotFinished -> ResultDialog(
            title = DeviceApprovalCopy.NOT_FINISHED_TITLE,
            message = DeviceApprovalCopy.KEYS_NOT_DELIVERED,
            computers = state.computers,
            onDismiss = onDismiss,
        )
    }
}

@Composable
private fun ApprovalInputDialog(
    error: String?,
    onScan: () -> Unit,
    onCodeText: (String) -> Unit,
    onDismiss: () -> Unit,
) {
    // Not saveable: the code holds the link secret and must not go into the saved state.
    var text by remember { mutableStateOf("") }
    var revealed by remember { mutableStateOf(false) }
    PixelAlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(DeviceApprovalCopy.APPROVE_TITLE) },
        text = {
            Column(
                modifier = Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Text(DeviceApprovalCopy.APPROVE_STEPS)
                if (error != null) {
                    Text(
                        text = error,
                        modifier = Modifier
                            .testTag("approval_code_error")
                            .semantics { liveRegion = LiveRegionMode.Polite },
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.error,
                    )
                }
                PixelButton(
                    onClick = onScan,
                    modifier = Modifier.testTag("approval_scan"),
                    contentPadding = ButtonDefaults.ButtonWithIconContentPadding,
                ) {
                    Icon(
                        Icons.Default.QrCodeScanner,
                        contentDescription = null,
                        modifier = Modifier.size(ButtonDefaults.IconSize),
                    )
                    Spacer(modifier = Modifier.width(ButtonDefaults.IconSpacing))
                    Text(DeviceApprovalCopy.SCAN_CODE)
                }
                SecretTextField(
                    value = text,
                    onValueChange = { text = it },
                    label = DeviceApprovalCopy.PASTE_LABEL,
                    revealed = revealed,
                    onToggleRevealed = { revealed = !revealed },
                    modifier = Modifier
                        .fillMaxWidth()
                        .testTag("approval_paste_field"),
                    imeAction = ImeAction.Done,
                )
            }
        },
        confirmButton = {
            PixelButton(
                text = DeviceApprovalCopy.PASTE_ACTION,
                onClick = { onCodeText(text) },
                enabled = text.isNotBlank(),
                modifier = Modifier.testTag("approval_use_code"),
            )
        },
        dismissButton = {
            PixelTextButton(onClick = onDismiss) { Text(DeviceApprovalCopy.CANCEL) }
        },
    )
}

@Composable
private fun WorkingDialog(title: String) {
    PixelAlertDialog(
        onDismissRequest = {},
        title = { Text(title) },
        text = {
            Box(modifier = Modifier.fillMaxWidth(), contentAlignment = Alignment.Center) {
                PixelBlinkCursor()
            }
        },
        confirmButton = {},
    )
}

@Composable
private fun ResultDialog(
    title: String,
    message: String,
    computers: List<ComputerApproval>,
    onDismiss: () -> Unit,
) {
    PixelAlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(title) },
        text = {
            Column(
                modifier = Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text(message)
                ComputerApprovalList(computers)
            }
        },
        confirmButton = {
            PixelButton(text = DeviceApprovalCopy.OK, onClick = onDismiss)
        },
    )
}

/** One line for each computer: its name and what the approval did for it. */
@Composable
fun ComputerApprovalList(computers: List<ComputerApproval>, modifier: Modifier = Modifier) {
    Column(modifier = modifier.testTag("approval_results"), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        computers.forEach { computer ->
            Column {
                Text(computer.agentName, style = MaterialTheme.typography.titleSmall)
                Text(
                    text = approvalStatusText(computer),
                    style = MaterialTheme.typography.bodySmall,
                    color = when (computer.status) {
                        ComputerApprovalStatus.APPROVED, ComputerApprovalStatus.TICKET -> MaterialTheme.pixel.ok
                        ComputerApprovalStatus.WAITING -> MaterialTheme.pixel.warning
                        ComputerApprovalStatus.NOT_INCLUDED -> MaterialTheme.colorScheme.onSurfaceVariant
                        else -> MaterialTheme.colorScheme.error
                    },
                    modifier = Modifier.padding(start = 2.dp),
                )
            }
        }
    }
}

/** "Approval sent" when at least one computer took the new device, waits for it, or gets its ticket. */
internal fun approvalTitle(computers: List<ComputerApproval>): String =
    if (computers.any {
            it.status == ComputerApprovalStatus.APPROVED || it.status == ComputerApprovalStatus.WAITING ||
                it.status == ComputerApprovalStatus.TICKET
        }
    ) {
        DeviceApprovalCopy.RESULT_TITLE
    } else {
        DeviceApprovalCopy.FAILED_TITLE
    }

fun approvalStatusText(computer: ComputerApproval): String = when (computer.status) {
    ComputerApprovalStatus.APPROVED -> DeviceApprovalCopy.STATUS_APPROVED
    ComputerApprovalStatus.TICKET -> DeviceApprovalCopy.STATUS_TICKET
    ComputerApprovalStatus.WAITING -> DeviceApprovalCopy.STATUS_WAITING
    ComputerApprovalStatus.BROWSERS_REFUSED -> DeviceApprovalCopy.STATUS_BROWSERS_REFUSED
    ComputerApprovalStatus.UPDATE_COMPUTER -> DeviceApprovalCopy.STATUS_UPDATE_COMPUTER
    ComputerApprovalStatus.FAILED -> DeviceApprovalCopy.statusFailed(computer.detail)
    ComputerApprovalStatus.NOT_INCLUDED -> DeviceApprovalCopy.STATUS_NOT_INCLUDED
}

private val previewComputers = listOf(
    ComputerApproval("a1", "Work laptop", ComputerApprovalStatus.TICKET),
    ComputerApproval("a2", "Home desktop", ComputerApprovalStatus.WAITING),
    ComputerApproval("a3", "Build box", ComputerApprovalStatus.BROWSERS_REFUSED),
)

@Preview(name = "Approval results light", showBackground = true)
@Composable
private fun ComputerApprovalListPreviewLight() {
    MobaideTheme(darkTheme = false) { ComputerApprovalList(previewComputers, Modifier.padding(16.dp)) }
}

@Preview(name = "Approval results dark", showBackground = true, backgroundColor = 0xFF121212)
@Composable
private fun ComputerApprovalListPreviewDark() {
    MobaideTheme(darkTheme = true) { ComputerApprovalList(previewComputers, Modifier.padding(16.dp)) }
}
