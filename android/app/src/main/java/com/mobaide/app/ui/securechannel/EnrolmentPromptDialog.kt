package com.mobaide.app.ui.securechannel

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.setValue
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.mobaide.app.data.securechannel.PromptComputer
import com.mobaide.app.ui.agents.PasteCodeDialog
import com.mobaide.app.ui.agents.rememberQrPairingScanner
import com.mobaide.app.ui.common.pixel.PixelAlertDialog
import com.mobaide.app.ui.common.pixel.PixelButton
import com.mobaide.app.ui.common.pixel.PixelButtonStyle
import com.mobaide.app.ui.common.pixel.PixelTextButton
import com.mobaide.app.ui.theme.MobaideTheme

/** Counts the flows on screen that the prompt "Encrypt this device" must not cover. */
class EnrolmentPromptBlockers {
    var count by mutableIntStateOf(0)
        private set

    internal fun add() {
        count++
    }

    internal fun remove() {
        count--
    }
}

val LocalEnrolmentPromptBlockers = staticCompositionLocalOf { EnrolmentPromptBlockers() }

/** While [active], the prompt "Encrypt this device" does not open: a pairing, enrolment or approval flow shows. */
@Composable
fun BlockEnrolmentPrompt(active: Boolean) {
    val blockers = LocalEnrolmentPromptBlockers.current
    DisposableEffect(blockers, active) {
        if (active) blockers.add()
        onDispose { if (active) blockers.remove() }
    }
}

/**
 * The prompt "Encrypt this device" and the code entry that it opens. The app
 * places it once. [allowed] is true only on a home screen with no other flow
 * on it.
 */
@Composable
fun EnrolmentPromptHost(
    allowed: Boolean,
    onGetApproval: () -> Unit,
    viewModel: EnrolmentPromptViewModel = hiltViewModel(),
) {
    val uiState by viewModel.uiState.collectAsStateWithLifecycle()
    LaunchedEffect(allowed) { viewModel.setAllowed(allowed) }

    val prompt = uiState.prompt
    if (allowed && prompt != null) {
        EnrolmentPromptDialog(
            computers = prompt,
            onApprove = {
                viewModel.approve()
                onGetApproval()
            },
            onUseCode = viewModel::useCode,
            onNotNow = viewModel::notNow,
        )
    }

    val entry = uiState.codeEntry
    // Made only while a code entry is open: making it asks Play services for the scanner module.
    val scanner = if (entry != null) rememberQrPairingScanner() else null
    when (entry) {
        is PromptCodeEntry.Steps -> SecureStepsDialog(
            state = entry.state,
            onScan = {
                viewModel.startScan()
                scanner?.launch(viewModel::onScanResult)
            },
            onDismiss = viewModel::closeCodeEntry,
            onGetApproval = if (entry.offerApproval) {
                {
                    viewModel.closeCodeEntry()
                    onGetApproval()
                }
            } else {
                null
            },
            onPaste = viewModel::pasteCode,
        )
        PromptCodeEntry.Paste -> PasteCodeDialog(onSubmit = viewModel::onPastedText, onDismiss = viewModel::closeCodeEntry)
        PromptCodeEntry.Scanning, null -> Unit
    }
    EnrolmentDialogs(
        state = uiState.enrol,
        onConfirmReplace = viewModel::confirmReplace,
        onDismiss = viewModel::dismissEnrol,
    )
}

/**
 * Names every computer that this device reaches without encryption, and every
 * computer that refuses it, and offers the two ways in. Each way out closes it.
 */
@Composable
fun EnrolmentPromptDialog(
    computers: List<PromptComputer>,
    onApprove: () -> Unit,
    onUseCode: () -> Unit,
    onNotNow: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val reachable = computers.filterNot { it.strict }
    val refusing = computers.filter { it.strict }
    PixelAlertDialog(
        onDismissRequest = onNotNow,
        modifier = modifier.testTag("enrolment_prompt"),
        title = { Text(SecureChannelCopy.PROMPT_TITLE) },
        text = {
            Column(
                modifier = Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                if (reachable.isNotEmpty()) {
                    ComputerNames(SecureChannelCopy.PROMPT_NOT_ENCRYPTED, reachable, "enrolment_prompt_not_encrypted")
                }
                if (refusing.isNotEmpty()) {
                    ComputerNames(SecureChannelCopy.PROMPT_STRICT, refusing, "enrolment_prompt_strict")
                }
                Text(SecureChannelCopy.PROMPT_HINT)
            }
        },
        // Three actions do not fit in one row: they stand one above the other, the main one first.
        confirmButton = {
            Column(
                modifier = Modifier.fillMaxWidth(),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                PixelButton(
                    text = SecureChannelCopy.PROMPT_APPROVE,
                    onClick = onApprove,
                    style = PixelButtonStyle.Primary,
                    modifier = Modifier.fillMaxWidth().testTag("enrolment_prompt_approve"),
                )
                PixelButton(
                    text = SecureChannelCopy.PROMPT_CODE,
                    onClick = onUseCode,
                    modifier = Modifier.fillMaxWidth().testTag("enrolment_prompt_code"),
                )
                PixelTextButton(
                    onClick = onNotNow,
                    modifier = Modifier.fillMaxWidth().testTag("enrolment_prompt_not_now"),
                ) { Text(SecureChannelCopy.PROMPT_NOT_NOW) }
            }
        },
    )
}

@Composable
private fun ComputerNames(intro: String, computers: List<PromptComputer>, tag: String) {
    Column(
        modifier = Modifier.testTag(tag),
        verticalArrangement = Arrangement.spacedBy(2.dp),
    ) {
        Text(intro)
        computers.forEach { computer ->
            Text(
                text = computer.name,
                style = MaterialTheme.typography.titleSmall,
                color = MaterialTheme.colorScheme.onSurface,
            )
        }
    }
}

private val PREVIEW_COMPUTERS = listOf(
    PromptComputer("a1", "workstation", strict = false),
    PromptComputer("b2", "build-server", strict = false),
    PromptComputer("c3", "home-mac", strict = true),
)

@Preview(name = "Enrolment prompt light", showBackground = true, backgroundColor = 0xFFF4F4F4)
@Composable
private fun EnrolmentPromptPreviewLight() {
    MobaideTheme(darkTheme = false) { EnrolmentPromptDialog(PREVIEW_COMPUTERS, {}, {}, {}) }
}

@Preview(name = "Enrolment prompt dark", showBackground = true, backgroundColor = 0xFF121212)
@Composable
private fun EnrolmentPromptPreviewDark() {
    MobaideTheme(darkTheme = true) { EnrolmentPromptDialog(PREVIEW_COMPUTERS, {}, {}, {}) }
}
