package com.mobaide.app.ui.securechannel

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.mobaide.app.data.securechannel.ApprovalRequest
import com.mobaide.app.ui.common.CopyableCodeBlock
import com.mobaide.app.ui.common.QrCodeImage
import com.mobaide.app.ui.common.pixel.PixelBlinkCursor
import com.mobaide.app.ui.common.pixel.PixelButton
import com.mobaide.app.ui.common.pixel.PixelButtonStyle
import com.mobaide.app.ui.common.pixel.PixelScaffold
import com.mobaide.app.ui.common.pixel.PixelTextButton
import com.mobaide.app.ui.common.pixel.PixelTopBar
import com.mobaide.app.ui.theme.MobaideTheme
import com.mobaide.app.ui.theme.pixel

/**
 * "Approve from another device": the new device shows its approval code and
 * waits until an enrolled device of the account approves it.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun GetApprovalScreen(
    viewModel: GetApprovalViewModel,
    onBack: () -> Unit,
) {
    val state by viewModel.state.collectAsStateWithLifecycle()
    val leave = {
        viewModel.cancel()
        onBack()
    }
    BackHandler(onBack = leave)
    PixelScaffold(
        topBar = {
            PixelTopBar(
                title = { Text(DeviceApprovalCopy.GET_TITLE) },
                navigationIcon = {
                    IconButton(onClick = leave) {
                        Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back")
                    }
                },
            )
        },
    ) { padding ->
        GetApprovalContent(
            state = state,
            onNewCode = viewModel::start,
            onCancel = leave,
            onDone = onBack,
            modifier = Modifier
                .fillMaxSize()
                .padding(padding),
        )
    }
    (state as? GetApprovalUiState.ConfirmReplace)?.let { confirm ->
        EnrolmentDialogs(
            state = EnrolDialogState.ConfirmReplace(confirm.agentName, confirm.savedFingerprint, confirm.newFingerprint),
            onConfirmReplace = { viewModel.answerReplace(true) },
            onDismiss = { viewModel.answerReplace(false) },
        )
    }
}

@Composable
fun GetApprovalContent(
    state: GetApprovalUiState,
    onNewCode: () -> Unit,
    onCancel: () -> Unit,
    onDone: () -> Unit,
    modifier: Modifier = Modifier,
) {
    Column(
        modifier = modifier
            .verticalScroll(rememberScrollState())
            .padding(16.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(16.dp),
    ) {
        when (state) {
            GetApprovalUiState.Starting -> Working(DeviceApprovalCopy.STARTING)
            GetApprovalUiState.Checking, is GetApprovalUiState.ConfirmReplace -> Working(DeviceApprovalCopy.CHECKING)
            is GetApprovalUiState.Showing -> {
                Text(DeviceApprovalCopy.GET_STEPS, style = MaterialTheme.typography.bodyMedium)
                QrCodeImage(
                    text = state.code,
                    contentDescription = DeviceApprovalCopy.QR_DESCRIPTION,
                    modifier = Modifier.testTag("approval_qr"),
                )
                CopyableCodeBlock(
                    label = DeviceApprovalCopy.CODE_LABEL,
                    code = state.code,
                    isSensitive = true,
                    singleLine = false,
                    modifier = Modifier.testTag("approval_code"),
                )
                Working(DeviceApprovalCopy.WAITING)
                Text(
                    text = DeviceApprovalCopy.expiresIn(state.secondsLeft),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.testTag("approval_countdown"),
                )
                PixelTextButton(onClick = onCancel) { Text(DeviceApprovalCopy.CANCEL) }
            }
            is GetApprovalUiState.Done -> {
                // With no usable computer the reason is the result, never "0 computers".
                val noComputer = state.computers == 0 && state.waiting == 0 && state.carried == 0
                Heading(
                    when {
                        state.shared == 0 -> DeviceApprovalCopy.doneNone(state.approverName)
                        noComputer -> state.error ?: DeviceApprovalCopy.doneNone(state.approverName)
                        state.computers > 0 -> DeviceApprovalCopy.doneTitle(state.computers)
                        // A computer can still refuse the ticket: no promise for it.
                        state.carried > 0 -> DeviceApprovalCopy.DONE_RECEIVED
                        else -> DeviceApprovalCopy.doneAllQueued(state.approverName)
                    },
                )
                if (state.carried > 0) {
                    Text(
                        text = DeviceApprovalCopy.DONE_CARRIED,
                        style = MaterialTheme.typography.bodyMedium,
                        textAlign = TextAlign.Center,
                        modifier = Modifier.fillMaxWidth().testTag("approval_done_carried"),
                    )
                }
                if ((state.computers > 0 || state.carried > 0) && state.waiting > 0) {
                    Text(
                        text = DeviceApprovalCopy.doneWaiting(state.waiting, state.approverName),
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.pixel.warning,
                        textAlign = TextAlign.Center,
                        modifier = Modifier.fillMaxWidth().testTag("approval_done_waiting"),
                    )
                }
                state.error?.takeUnless { noComputer }?.let {
                    Text(
                        text = it,
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.error,
                        textAlign = TextAlign.Center,
                        modifier = Modifier.fillMaxWidth(),
                    )
                }
                PixelButton(
                    text = DeviceApprovalCopy.DONE_ACTION,
                    onClick = onDone,
                    style = PixelButtonStyle.Primary,
                    modifier = Modifier.testTag("approval_done"),
                )
            }
            GetApprovalUiState.Expired -> Retry(DeviceApprovalCopy.EXPIRED, DeviceApprovalCopy.NEW_CODE, onNewCode)
            GetApprovalUiState.NotChecked -> Retry(ApprovalRequest.NOT_CHECKED, DeviceApprovalCopy.NEW_CODE, onNewCode)
            is GetApprovalUiState.Failed -> Retry(state.message, DeviceApprovalCopy.RETRY, onNewCode)
        }
    }
}

@Composable
private fun Working(text: String) {
    Column(horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(8.dp)) {
        PixelBlinkCursor()
        Text(
            text = text,
            style = MaterialTheme.typography.bodyMedium,
            modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
        )
    }
}

@Composable
private fun Heading(text: String) {
    Text(
        text = text,
        style = MaterialTheme.typography.titleLarge,
        textAlign = TextAlign.Center,
        modifier = Modifier
            .fillMaxWidth()
            .semantics { heading() }
            .testTag("approval_result"),
    )
}

@Composable
private fun Retry(message: String, action: String, onClick: () -> Unit) {
    Text(
        text = message,
        textAlign = TextAlign.Center,
        modifier = Modifier
            .fillMaxWidth()
            .semantics { liveRegion = LiveRegionMode.Polite },
    )
    PixelButton(text = action, onClick = onClick, style = PixelButtonStyle.Primary)
}

@Preview(name = "Get approval light", showBackground = true)
@Composable
private fun GetApprovalPreviewLight() {
    MobaideTheme(darkTheme = false) {
        GetApprovalContent(GetApprovalUiState.Showing("MOBAE|preview", 540), {}, {}, {})
    }
}

@Preview(name = "Get approval dark", showBackground = true, backgroundColor = 0xFF121212)
@Composable
private fun GetApprovalPreviewDark() {
    MobaideTheme(darkTheme = true) {
        GetApprovalContent(GetApprovalUiState.Done(1, 2, "Pixel 8", waiting = 1), {}, {}, {})
    }
}
