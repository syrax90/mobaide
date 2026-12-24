package com.mobaide.app.ui.agents

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import com.mobaide.app.data.securechannel.SecureOrders
import com.mobaide.app.data.securechannel.SecureResponse
import com.mobaide.app.ui.common.CopyableCodeBlock
import com.mobaide.app.ui.common.pixel.PixelAlertDialog
import com.mobaide.app.ui.common.pixel.PixelBlinkCursor
import com.mobaide.app.ui.common.pixel.PixelButton
import com.mobaide.app.ui.common.pixel.PixelButtonStyle
import com.mobaide.app.ui.common.pixel.PixelCheckbox
import com.mobaide.app.ui.common.pixel.PixelTextButton
import com.mobaide.app.ui.securechannel.SecureChannelCopy
import com.mobaide.app.ui.theme.MobaideTheme

/** The texts of removing an agent and of pairing it again; the same words on iOS and, for what it offers, the web. */
object AgentRemovalCopy {
    const val TITLE = "Remove agent?"
    const val REMOVE = "Remove"
    const val UNINSTALL_COMMAND = "mobaide-agent uninstall"
    const val STAYS_INSTALLED = "Mobaide stays installed on the computer."
    const val UNINSTALL_THERE = "To uninstall it too, run this on the computer:"
    const val ALSO_UNINSTALL = "Also uninstall Mobaide from this computer"
    const val ALSO_UNINSTALL_HINT = "This device sends the order to the computer. The agent stops and deletes itself."
    const val UNINSTALLING = "Uninstalling Mobaide from the computer…"
    const val REMOVING = "Removing…"

    fun text(name: String) = "Removes “$name” and all of its data from your account."

    fun uninstalling(name: String) = "“$name” is uninstalling Mobaide."

    /** The computer took the order, and the relay did not take the removal. */
    fun stillInAccount(name: String) =
        "“$name” is uninstalling Mobaide, but it is still in your account. Remove it again."

    /** The uninstall order got [answer], not a 200: nothing was removed. */
    fun uninstallFailed(name: String, answer: SecureResponse): String {
        // The answer can get lost after the computer took the order.
        if (!answer.fromAgent) return uninstallNotConfirmed(name)
        val detail = SecureOrders.detailOf(answer)
        val reason = when {
            answer.status == 409 && detail == "not_installed" ->
                "Mobaide runs there without an installation."
            answer.status == 404 -> SecureChannelCopy.APPROVAL_NEEDS_UPDATE
            // A code such as `browsers_cannot_uninstall` is not a text for the user.
            detail == null || CODE.matches(detail) -> "The computer refused the order."
            else -> "${detail.trimEnd('.')}."
        }
        return "Mobaide was not uninstalled, and nothing was removed: “$name” is still in your account. $reason"
    }

    private fun uninstallNotConfirmed(name: String) =
        "The computer did not confirm the uninstall, so “$name” is still in your account. " +
            "If it stays offline, remove it here."

    const val PAIR_AGAIN_TITLE = "Pair again at the computer"
    const val PAIR_AGAIN_COMMAND = "mobaide-agent re-pair"
    const val PAIR_AGAIN_NEXT = "Then scan the code that it shows, or paste the code line."

    fun pairAgainText(name: String) =
        "Do this when “$name” can no longer connect to your account. On that computer, run:"

    private val CODE = Regex("^[a-z_]+$")
}

/**
 * Confirms removing an agent from the account. A computer that takes the order
 * of this device can also uninstall Mobaide first; for every other one the
 * dialog names the command to run there.
 */
@Composable
fun RemoveAgentDialog(
    state: AgentRemovalState,
    onConfirm: (uninstall: Boolean) -> Unit,
    onDismiss: () -> Unit,
) {
    var uninstall by rememberSaveable(state.agentId) { mutableStateOf(state.canUninstall) }
    PixelAlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(AgentRemovalCopy.TITLE) },
        text = {
            Column(
                modifier = Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Text(AgentRemovalCopy.text(state.agentName))
                if (state.canUninstall) {
                    UninstallRow(checked = uninstall, enabled = !state.working, onCheckedChange = { uninstall = it })
                }
                if (!state.canUninstall || !uninstall) {
                    Text("${AgentRemovalCopy.STAYS_INSTALLED} ${AgentRemovalCopy.UNINSTALL_THERE}")
                    CopyableCodeBlock(
                        label = "Uninstall command",
                        code = AgentRemovalCopy.UNINSTALL_COMMAND,
                        singleLine = false,
                        modifier = Modifier.testTag("remove_agent_uninstall_command"),
                    )
                }
                if (state.working) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        PixelBlinkCursor()
                        Spacer(Modifier.width(8.dp))
                        Text(
                            if (state.canUninstall && uninstall) AgentRemovalCopy.UNINSTALLING else AgentRemovalCopy.REMOVING,
                            style = MaterialTheme.typography.bodySmall,
                        )
                    }
                }
                if (state.error != null) {
                    Text(
                        text = state.error,
                        color = MaterialTheme.colorScheme.error,
                        modifier = Modifier
                            .testTag("remove_agent_error")
                            .semantics { liveRegion = LiveRegionMode.Polite },
                    )
                }
            }
        },
        confirmButton = {
            PixelButton(
                text = AgentRemovalCopy.REMOVE,
                onClick = { onConfirm(state.canUninstall && uninstall) },
                style = PixelButtonStyle.Danger,
                enabled = !state.working,
                modifier = Modifier.testTag("remove_agent_confirm"),
            )
        },
        dismissButton = {
            PixelTextButton(onClick = onDismiss, enabled = !state.working) { Text("Cancel") }
        },
    )
}

@Composable
private fun UninstallRow(checked: Boolean, enabled: Boolean, onCheckedChange: (Boolean) -> Unit) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .heightIn(min = 48.dp)
            .toggleable(value = checked, enabled = enabled, role = Role.Checkbox, onValueChange = onCheckedChange)
            .testTag("remove_agent_uninstall_checkbox"),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        PixelCheckbox(checked = checked, onCheckedChange = null)
        Spacer(Modifier.width(8.dp))
        Column(modifier = Modifier.weight(1f)) {
            Text(AgentRemovalCopy.ALSO_UNINSTALL, style = MaterialTheme.typography.bodyMedium)
            Text(
                AgentRemovalCopy.ALSO_UNINSTALL_HINT,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

/** How to give an agent new credentials: the computer makes them, and its code pairs it again. */
@Composable
fun PairAgainDialog(
    agentName: String,
    onScan: () -> Unit,
    onPaste: () -> Unit,
    onDismiss: () -> Unit,
) {
    PixelAlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(AgentRemovalCopy.PAIR_AGAIN_TITLE) },
        text = {
            Column(
                modifier = Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Text(AgentRemovalCopy.pairAgainText(agentName))
                CopyableCodeBlock(
                    label = "Pairing command",
                    code = AgentRemovalCopy.PAIR_AGAIN_COMMAND,
                    singleLine = false,
                    modifier = Modifier.testTag("pair_again_command"),
                )
                Text(AgentRemovalCopy.PAIR_AGAIN_NEXT)
                PixelTextButton(onClick = onPaste, modifier = Modifier.testTag("pair_again_paste")) {
                    Text(PASTE_CODE_INSTEAD)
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

private val PREVIEW_REMOVAL = AgentRemovalState("a1", "workstation", canUninstall = true)

@Preview(name = "Remove agent dark", showBackground = true, backgroundColor = 0xFF121212)
@Composable
private fun RemoveAgentDialogPreviewDark() {
    MobaideTheme(darkTheme = true) { RemoveAgentDialog(PREVIEW_REMOVAL, {}, {}) }
}

@Preview(name = "Remove agent light", showBackground = true, backgroundColor = 0xFFF4F4F4)
@Composable
private fun RemoveAgentDialogPreviewLight() {
    MobaideTheme(darkTheme = false) { RemoveAgentDialog(PREVIEW_REMOVAL.copy(canUninstall = false), {}, {}) }
}

@Preview(name = "Pair again dark", showBackground = true, backgroundColor = 0xFF121212)
@Composable
private fun PairAgainDialogPreviewDark() {
    MobaideTheme(darkTheme = true) { PairAgainDialog("workstation", {}, {}, {}) }
}

@Preview(name = "Pair again light", showBackground = true, backgroundColor = 0xFFF4F4F4)
@Composable
private fun PairAgainDialogPreviewLight() {
    MobaideTheme(darkTheme = false) { PairAgainDialog("workstation", {}, {}, {}) }
}
