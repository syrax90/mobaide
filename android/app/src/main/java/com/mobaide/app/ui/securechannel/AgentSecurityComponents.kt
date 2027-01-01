package com.mobaide.app.ui.securechannel

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ExpandLess
import androidx.compose.material.icons.filled.ExpandMore
import androidx.compose.material.icons.filled.HourglassEmpty
import androidx.compose.material.icons.filled.Lock
import androidx.compose.material.icons.filled.Warning
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.mobaide.app.data.securechannel.AgentSecurityState
import com.mobaide.app.ui.agents.PASTE_CODE_INSTEAD
import com.mobaide.app.ui.agents.ParsedQrPairingPayload
import com.mobaide.app.ui.agents.PasteCodeDialog
import com.mobaide.app.ui.agents.pastedPairingCode
import com.mobaide.app.ui.agents.rememberQrPairingScanner
import com.mobaide.app.ui.common.pixel.PixelAlertDialog
import com.mobaide.app.ui.common.pixel.PixelBlinkCursor
import com.mobaide.app.ui.common.pixel.PixelButton
import com.mobaide.app.ui.common.pixel.PixelButtonStyle
import com.mobaide.app.ui.common.pixel.PixelSettingsSection
import com.mobaide.app.ui.common.pixel.PixelTextButton
import com.mobaide.app.ui.theme.ChromeFontFamily
import com.mobaide.app.ui.theme.MobaideTheme
import com.mobaide.app.ui.theme.pixel

// An approval that the computer has not taken yet blocks the connection, but it is no fault.
private val AgentSecurityState.isFault: Boolean
    get() = isBlocking && this !is AgentSecurityState.ApprovalCarried

@Composable
private fun stateColor(state: AgentSecurityState): Color = when {
    state is AgentSecurityState.Encrypted -> MaterialTheme.pixel.statusRunning
    state.isFault -> MaterialTheme.colorScheme.error
    else -> MaterialTheme.pixel.warning
}

@Composable
fun AgentSecurityLine(state: AgentSecurityState, modifier: Modifier = Modifier) {
    val color = stateColor(state)
    Row(
        modifier = modifier.testTag("agent_security_line"),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        StateIcon(state, Modifier.size(14.dp))
        Text(
            text = SecureChannelCopy.line(state),
            style = MaterialTheme.typography.labelSmall,
            color = color,
        )
    }
}

@Composable
private fun StateIcon(state: AgentSecurityState, modifier: Modifier) {
    Icon(
        imageVector = when {
            state is AgentSecurityState.Encrypted -> Icons.Default.Lock
            state.isFault -> Icons.Default.Warning
            else -> Icons.Default.HourglassEmpty
        },
        contentDescription = null,
        tint = stateColor(state),
        modifier = modifier,
    )
}

/**
 * The action that a state offers, or nothing: "Secure this computer" opens the
 * steps, and "Try again" reads the key store again. When [onGetApproval] is set,
 * the approval of another device comes first, except for a changed key: that
 * needs a pairing at the computer. [prominent] draws the first action as a
 * button, for a place where it is the main action.
 */
@Composable
fun AgentSecurityAction(
    state: AgentSecurityState,
    onSecure: () -> Unit,
    onRetryKeys: () -> Unit,
    modifier: Modifier = Modifier,
    onGetApproval: (() -> Unit)? = null,
    prominent: Boolean = false,
) {
    when (state) {
        is AgentSecurityState.Encrypted,
        AgentSecurityState.UpdateComputer,
        is AgentSecurityState.BrowsersRefused,
        is AgentSecurityState.ApprovalCarried,
        -> Unit
        AgentSecurityState.KeysUnreadable -> SecurityButton(
            text = SecureChannelCopy.TRY_AGAIN,
            onClick = onRetryKeys,
            prominent = prominent,
            modifier = modifier.testTag("agent_security_retry"),
        )
        AgentSecurityState.NotEnrolled,
        AgentSecurityState.OtherAccount,
        is AgentSecurityState.DeviceRemoved,
        is AgentSecurityState.ApprovalPending,
        is AgentSecurityState.ApprovalNeedsUpdate,
        is AgentSecurityState.ApprovalRefused,
        -> Column(
            modifier = modifier,
            horizontalAlignment = Alignment.End,
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            if (onGetApproval != null) {
                SecurityButton(
                    text = SecureChannelCopy.GET_APPROVAL_ACTION,
                    onClick = onGetApproval,
                    prominent = prominent || state == AgentSecurityState.NotEnrolled,
                    modifier = Modifier.testTag("agent_security_get_approval"),
                )
            }
            SecurityButton(
                text = SecureChannelCopy.SECURE_ACTION,
                onClick = onSecure,
                prominent = prominent && onGetApproval == null,
                modifier = Modifier.testTag("agent_security_secure"),
            )
        }
        is AgentSecurityState.KeyChanged -> SecurityButton(
            text = SecureChannelCopy.SECURE_ACTION,
            onClick = onSecure,
            prominent = prominent,
            modifier = modifier.testTag("agent_security_secure"),
        )
    }
}

@Composable
private fun SecurityButton(text: String, onClick: () -> Unit, prominent: Boolean, modifier: Modifier = Modifier) {
    if (prominent) {
        PixelButton(text = text, onClick = onClick, style = PixelButtonStyle.Primary, modifier = modifier)
    } else {
        PixelTextButton(onClick = onClick, modifier = modifier) { Text(text) }
    }
}

/**
 * The steps of "Secure this computer": when [onGetApproval] is set, get the
 * approval of another device of the account, else scan an enrolment code.
 * A changed key needs a pairing at the computer, so it offers only the scan.
 */
@Composable
fun SecureStepsDialog(
    state: AgentSecurityState,
    onScan: () -> Unit,
    onDismiss: () -> Unit,
    onGetApproval: (() -> Unit)? = null,
    onPaste: (() -> Unit)? = null,
) {
    val offerApproval = onGetApproval != null && state !is AgentSecurityState.KeyChanged
    // No title slot for a long reason: a long title does not scroll, and in
    // landscape it hid the steps and the actions. The reason is the heading
    // of the scrolling body.
    val reasonInBody =
        state is AgentSecurityState.ApprovalNeedsUpdate || state is AgentSecurityState.ApprovalRefused
    val title: (@Composable () -> Unit)? = if (reasonInBody) {
        null
    } else {
        {
            Text(
                when (state) {
                    is AgentSecurityState.DeviceRemoved -> SecureChannelCopy.DEVICE_REMOVED
                    is AgentSecurityState.ApprovalPending -> SecureChannelCopy.APPROVAL_PENDING
                    is AgentSecurityState.KeyChanged -> SecureChannelCopy.KEY_CHANGED
                    AgentSecurityState.OtherAccount -> SecureChannelCopy.OTHER_ACCOUNT
                    AgentSecurityState.NotEnrolled -> SecureChannelCopy.NOT_ENROLLED
                    else -> SecureChannelCopy.SECURE_ACTION
                },
            )
        }
    }
    PixelAlertDialog(
        onDismissRequest = onDismiss,
        title = title,
        text = {
            Column(
                modifier = Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                if (reasonInBody) {
                    Text(
                        text = SecureChannelCopy.line(state),
                        modifier = Modifier
                            .testTag("secure_steps_reason")
                            .semantics { heading() },
                        style = MaterialTheme.typography.headlineSmall,
                        color = MaterialTheme.colorScheme.primary,
                    )
                }
                if (state is AgentSecurityState.ApprovalPending) {
                    Text(SecureChannelCopy.approvalPendingDetail(state.approverName))
                }
                if (state is AgentSecurityState.ApprovalNeedsUpdate) {
                    Text(SecureChannelCopy.approvalNeedsUpdateDetail(state.approverName))
                }
                if (offerApproval) {
                    Text(SecureChannelCopy.GET_APPROVAL_HINT)
                    PixelButton(
                        text = SecureChannelCopy.GET_APPROVAL_ACTION,
                        onClick = { onGetApproval?.invoke() },
                        style = PixelButtonStyle.Primary,
                        modifier = Modifier.fillMaxWidth().testTag("secure_steps_get_approval"),
                    )
                    Text(
                        text = SecureChannelCopy.CODE_TITLE,
                        modifier = Modifier.semantics { heading() },
                        style = MaterialTheme.typography.titleSmall,
                    )
                }
                if (state is AgentSecurityState.KeyChanged) {
                    Text(SecureChannelCopy.KEY_CHANGED_STEPS)
                } else {
                    Text(SecureChannelCopy.STEP_RUN)
                    Text(SecureChannelCopy.STEP_SCAN)
                }
                if (onPaste != null) {
                    PixelTextButton(
                        onClick = onPaste,
                        modifier = Modifier.testTag("secure_steps_paste"),
                    ) { Text(PASTE_CODE_INSTEAD) }
                }
            }
        },
        confirmButton = {
            PixelButton(text = SecureChannelCopy.SCAN_ACTION, onClick = onScan)
        },
        dismissButton = {
            PixelTextButton(onClick = onDismiss) { Text(SecureChannelCopy.CANCEL) }
        },
    )
}

@Composable
fun EnrolmentDialogs(
    state: EnrolDialogState,
    onConfirmReplace: () -> Unit,
    onDismiss: () -> Unit,
) {
    when (state) {
        EnrolDialogState.Hidden -> Unit
        is EnrolDialogState.Working -> PixelAlertDialog(
            onDismissRequest = {},
            title = { Text(SecureChannelCopy.WORKING_TITLE) },
            text = {
                Box(modifier = Modifier.fillMaxWidth(), contentAlignment = Alignment.Center) {
                    PixelBlinkCursor()
                }
            },
            confirmButton = {},
        )
        is EnrolDialogState.ConfirmReplace -> PixelAlertDialog(
            onDismissRequest = onDismiss,
            // No title slot: a long title does not scroll, and in landscape it
            // took half of the dialog. The question is the heading of one
            // scrolling body, so the name, both fingerprints and the warning
            // are reachable in one scroll, and the buttons stay in view.
            text = {
                Column(
                    modifier = Modifier.verticalScroll(rememberScrollState()),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Text(
                        text = SecureChannelCopy.REPLACE_TITLE,
                        modifier = Modifier
                            .testTag("enrol_replace_question")
                            .semantics { heading() },
                        style = MaterialTheme.typography.headlineSmall,
                        color = MaterialTheme.colorScheme.primary,
                    )
                    if (state.agentName.isNotBlank()) {
                        Text(
                            text = state.agentName,
                            modifier = Modifier.testTag("enrol_replace_computer"),
                            style = MaterialTheme.typography.titleMedium,
                        )
                    }
                    Text(
                        text = SecureChannelCopy.savedKey(state.savedFingerprint),
                        modifier = Modifier.testTag("enrol_replace_saved_key"),
                        style = MaterialTheme.typography.bodySmall,
                        fontFamily = ChromeFontFamily,
                    )
                    Text(
                        text = SecureChannelCopy.newKey(state.newFingerprint),
                        modifier = Modifier.testTag("enrol_replace_new_key"),
                        style = MaterialTheme.typography.bodySmall,
                        fontFamily = ChromeFontFamily,
                    )
                    Text(SecureChannelCopy.REPLACE_TEXT)
                }
            },
            confirmButton = {
                PixelButton(
                    text = SecureChannelCopy.REPLACE_CONFIRM,
                    onClick = onConfirmReplace,
                    modifier = Modifier.testTag("enrol_replace_confirm"),
                    style = PixelButtonStyle.Danger,
                )
            },
            dismissButton = {
                PixelTextButton(onClick = onDismiss) { Text(SecureChannelCopy.CANCEL) }
            },
        )
        is EnrolDialogState.Done -> PixelAlertDialog(
            onDismissRequest = onDismiss,
            title = { Text(SecureChannelCopy.ENCRYPTED) },
            text = {
                Column(
                    modifier = Modifier.verticalScroll(rememberScrollState()),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Text(
                        if (state.afterPairing) {
                            SecureChannelCopy.pairedDone(state.agentName)
                        } else {
                            SecureChannelCopy.ENCRYPTED_DETAIL
                        },
                    )
                    if (state.afterPairing && state.otherDevices) {
                        Text(
                            text = SecureChannelCopy.PAIRED_OTHER_DEVICES,
                            modifier = Modifier
                                .testTag("enrol_done_other_devices")
                                .semantics { liveRegion = LiveRegionMode.Polite },
                        )
                    }
                }
            },
            confirmButton = {
                PixelTextButton(onClick = onDismiss) { Text("OK") }
            },
        )
        is EnrolDialogState.Failed -> PixelAlertDialog(
            onDismissRequest = onDismiss,
            title = { Text(SecureChannelCopy.FAILED_TITLE) },
            text = { Text(state.message) },
            confirmButton = {
                PixelButton(text = "Close", onClick = onDismiss)
            },
        )
    }
}

/**
 * The secure channel of the connected computer on its settings screen: the
 * state, what it means, the fingerprint of the pinned key (collapsed), and the action.
 */
@Composable
fun AgentSecuritySection(
    state: AgentSecurityState?,
    onSecure: () -> Unit,
    onRetryKeys: () -> Unit,
    modifier: Modifier = Modifier,
    onGetApproval: (() -> Unit)? = null,
) {
    if (state == null) return
    PixelSettingsSection(title = SecureChannelCopy.SECTION_TITLE, modifier = modifier.testTag("agent_security_section")) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            StateIcon(state, Modifier.size(16.dp))
            Text(
                text = SecureChannelCopy.line(state),
                modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                style = MaterialTheme.typography.bodyMedium,
                color = stateColor(state),
            )
        }
        when (state) {
            is AgentSecurityState.Encrypted -> Note(SecureChannelCopy.ENCRYPTED_DETAIL)
            AgentSecurityState.OtherAccount,
            is AgentSecurityState.DeviceRemoved,
            -> {
                Note(SecureChannelCopy.STEP_RUN)
                Note(SecureChannelCopy.STEP_SCAN)
            }
            AgentSecurityState.NotEnrolled -> Note(SecureChannelCopy.NOT_ENROLLED_STEPS)
            // An approval that never arrives must not leave the user without a path: the pairing steps stay.
            is AgentSecurityState.ApprovalPending -> {
                Note(SecureChannelCopy.approvalPendingDetail(state.approverName))
                Note(SecureChannelCopy.STEP_RUN)
                Note(SecureChannelCopy.STEP_SCAN)
            }
            // A computer that does not read the ticket still takes a code: the pairing steps stay.
            is AgentSecurityState.ApprovalNeedsUpdate -> {
                Note(SecureChannelCopy.approvalNeedsUpdateDetail(state.approverName))
                Note(SecureChannelCopy.STEP_RUN)
                Note(SecureChannelCopy.STEP_SCAN)
            }
            is AgentSecurityState.ApprovalRefused -> Note(SecureChannelCopy.APPROVAL_REFUSED_STEPS)
            is AgentSecurityState.BrowsersRefused -> Note(SecureChannelCopy.BROWSERS_REFUSED_STEPS)
            is AgentSecurityState.KeyChanged -> Note(SecureChannelCopy.KEY_CHANGED_STEPS)
            AgentSecurityState.UpdateComputer,
            AgentSecurityState.KeysUnreadable,
            is AgentSecurityState.ApprovalCarried,
            -> Unit
        }
        val fingerprint = when (state) {
            is AgentSecurityState.Encrypted -> state.fingerprint
            is AgentSecurityState.DeviceRemoved -> state.fingerprint
            is AgentSecurityState.ApprovalPending -> state.fingerprint
            is AgentSecurityState.ApprovalCarried -> state.fingerprint
            is AgentSecurityState.ApprovalNeedsUpdate -> state.fingerprint
            is AgentSecurityState.ApprovalRefused -> state.fingerprint
            is AgentSecurityState.BrowsersRefused -> state.fingerprint
            is AgentSecurityState.KeyChanged -> state.fingerprint
            else -> null
        }
        if (fingerprint != null) FingerprintDisclosure(fingerprint)
        AgentSecurityAction(
            state = state,
            onSecure = onSecure,
            onRetryKeys = onRetryKeys,
            onGetApproval = onGetApproval,
            prominent = true,
        )
    }
}

/**
 * The fingerprint of the pinned key, collapsed until the user opens it: its 64
 * hex digits take much room, and the scanned code already proved the key.
 */
@Composable
private fun FingerprintDisclosure(fingerprint: String) {
    var expanded by rememberSaveable { mutableStateOf(false) }
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .clickable(
                    role = Role.Button,
                    onClickLabel = if (expanded) "Collapse" else "Expand",
                    onClick = { expanded = !expanded },
                )
                .semantics { stateDescription = if (expanded) "Expanded" else "Collapsed" }
                .heightIn(min = 48.dp)
                .testTag("agent_key_fingerprint_toggle"),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                text = SecureChannelCopy.FINGERPRINT_LABEL,
                style = MaterialTheme.typography.labelLarge,
                modifier = Modifier.weight(1f),
            )
            Icon(
                imageVector = if (expanded) Icons.Filled.ExpandLess else Icons.Filled.ExpandMore,
                contentDescription = null,
            )
        }
        if (expanded) {
            Note(SecureChannelCopy.FINGERPRINT_HINT)
            SelectionContainer {
                Text(
                    text = fingerprint,
                    modifier = Modifier.testTag("agent_key_fingerprint"),
                    style = MaterialTheme.typography.bodySmall,
                    fontFamily = ChromeFontFamily,
                )
            }
        }
    }
}

@Composable
private fun Note(text: String) {
    Text(
        text = text,
        style = MaterialTheme.typography.bodySmall,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
    )
}

/**
 * A banner for a state in which the connection to the computer cannot work,
 * with the way in. It shows nothing in every other state.
 */
@Composable
fun SecureChannelNotice(
    state: AgentSecurityState?,
    onSecure: () -> Unit,
    onRetryKeys: () -> Unit,
    modifier: Modifier = Modifier,
    onGetApproval: (() -> Unit)? = null,
) {
    if (state == null || !state.isBlocking) return
    val container = if (state.isFault) MaterialTheme.colorScheme.errorContainer else MaterialTheme.colorScheme.tertiaryContainer
    val onContainer = if (state.isFault) MaterialTheme.colorScheme.onErrorContainer else MaterialTheme.colorScheme.onTertiaryContainer
    // A column: at a large font scale a button beside the message would squeeze it.
    Column(
        modifier = modifier
            .fillMaxWidth()
            .background(container)
            .padding(horizontal = 16.dp, vertical = 8.dp)
            .testTag("secure_channel_notice"),
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        Text(
            text = SecureChannelCopy.line(state),
            style = MaterialTheme.typography.bodySmall,
            color = onContainer,
            modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
        )
        val detail = when (state) {
            is AgentSecurityState.ApprovalPending -> SecureChannelCopy.approvalPendingDetail(state.approverName)
            is AgentSecurityState.ApprovalNeedsUpdate -> SecureChannelCopy.approvalNeedsUpdateDetail(state.approverName)
            is AgentSecurityState.ApprovalRefused -> SecureChannelCopy.APPROVAL_REFUSED_STEPS
            is AgentSecurityState.BrowsersRefused -> SecureChannelCopy.BROWSERS_REFUSED_STEPS
            AgentSecurityState.NotEnrolled -> SecureChannelCopy.NOT_ENROLLED_STEPS
            else -> null
        }
        if (detail != null) {
            Text(
                text = detail,
                style = MaterialTheme.typography.bodySmall,
                color = onContainer,
            )
        }
        AgentSecurityAction(
            state = state,
            onSecure = onSecure,
            onRetryKeys = onRetryKeys,
            modifier = Modifier.align(Alignment.End),
            onGetApproval = onGetApproval,
        )
    }
}

/**
 * [SecureChannelNotice] for the connected computer, with its scanner and its
 * dialogs. A drop-in for the screens that show the connection errors of the
 * computer, so it gets its ViewModel by itself, as `GraceBannerSection` does.
 */
@Composable
fun SecureChannelNoticeSection(
    modifier: Modifier = Modifier,
    onGetApproval: (() -> Unit)? = null,
    viewModel: AgentSecurityViewModel = hiltViewModel(),
) {
    val uiState by viewModel.uiState.collectAsStateWithLifecycle()
    val security = uiState.security
    AgentSecurityHost(
        uiState = uiState,
        canScan = security?.isBlocking == true,
        onScanResult = viewModel::onScanResult,
        onConfirmReplace = viewModel::confirmReplace,
        onDismissEnrol = viewModel::dismissEnrol,
        onGetApproval = onGetApproval,
    ) { onSecure ->
        SecureChannelNotice(
            state = security,
            onSecure = onSecure,
            onRetryKeys = viewModel::retryKeys,
            modifier = modifier,
            onGetApproval = onGetApproval,
        )
    }
}

/**
 * Gives [content] the "Secure this computer" action: it shows the steps, opens
 * the QR scanner, and shows the dialogs of the enrolment that follows. The
 * scanner is made only while [canScan] is true, because making it asks Play
 * services for the scanner module.
 */
@Composable
fun AgentSecurityHost(
    uiState: AgentSecurityUiState,
    canScan: Boolean,
    onScanResult: (Result<ParsedQrPairingPayload>) -> Unit,
    onConfirmReplace: () -> Unit,
    onDismissEnrol: () -> Unit,
    onGetApproval: (() -> Unit)? = null,
    content: @Composable (onSecure: () -> Unit) -> Unit,
) {
    val scanner = if (canScan) rememberQrPairingScanner() else null
    var showSteps by remember { mutableStateOf(false) }
    var showPaste by remember { mutableStateOf(false) }
    // The steps close when the state that offered them is gone.
    LaunchedEffect(uiState.security) {
        if (uiState.security == null || uiState.security is AgentSecurityState.Encrypted) showSteps = false
    }

    content { showSteps = true }

    val security = uiState.security
    BlockEnrolmentPrompt(active = (showSteps && security != null) || showPaste || uiState.enrol != EnrolDialogState.Hidden)
    if (showSteps && security != null) {
        SecureStepsDialog(
            state = security,
            onScan = {
                showSteps = false
                scanner?.launch(onScanResult)
            },
            onDismiss = { showSteps = false },
            onGetApproval = onGetApproval?.let { open ->
                {
                    showSteps = false
                    open()
                }
            },
            onPaste = {
                showSteps = false
                showPaste = true
            },
        )
    }
    if (showPaste) {
        PasteCodeDialog(
            onSubmit = { text ->
                showPaste = false
                onScanResult(pastedPairingCode(text))
            },
            onDismiss = { showPaste = false },
        )
    }
    EnrolmentDialogs(
        state = uiState.enrol,
        onConfirmReplace = onConfirmReplace,
        onDismiss = onDismissEnrol,
    )
}

private const val PREVIEW_FINGERPRINT =
    "3f1a 9c0e 77b2 4d5a 0e1f 8a6b c3d4 e5f6 0718 293a 4b5c 6d7e 8f90 a1b2 c3d4 e5f6"

@Composable
private fun AgentSecurityPreviewContent() {
    Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
        AgentSecurityLine(AgentSecurityState.Encrypted(PREVIEW_FINGERPRINT))
        AgentSecurityLine(AgentSecurityState.NotEnrolled)
        AgentSecurityLine(AgentSecurityState.UpdateComputer)
        SecureChannelNotice(AgentSecurityState.KeyChanged(PREVIEW_FINGERPRINT), onSecure = {}, onRetryKeys = {})
        SecureChannelNotice(AgentSecurityState.KeysUnreadable, onSecure = {}, onRetryKeys = {})
        SecureChannelNotice(AgentSecurityState.NotEnrolled, onSecure = {}, onRetryKeys = {}, onGetApproval = {})
        SecureChannelNotice(
            AgentSecurityState.ApprovalCarried(PREVIEW_FINGERPRINT, "Pixel 8", online = false),
            onSecure = {},
            onRetryKeys = {},
        )
        AgentSecuritySection(AgentSecurityState.Encrypted(PREVIEW_FINGERPRINT), onSecure = {}, onRetryKeys = {})
        AgentSecuritySection(AgentSecurityState.NotEnrolled, onSecure = {}, onRetryKeys = {}, onGetApproval = {})
    }
}

@Preview(name = "Secure channel light", showBackground = true, backgroundColor = 0xFFF4F4F4)
@Composable
private fun AgentSecurityPreviewLight() {
    MobaideTheme(darkTheme = false) { AgentSecurityPreviewContent() }
}

@Preview(name = "Secure channel dark", showBackground = true, backgroundColor = 0xFF121212)
@Composable
private fun AgentSecurityPreviewDark() {
    MobaideTheme(darkTheme = true) { AgentSecurityPreviewContent() }
}
