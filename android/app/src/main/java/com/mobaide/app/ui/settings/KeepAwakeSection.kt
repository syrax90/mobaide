package com.mobaide.app.ui.settings

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.tooling.preview.Preview
import com.mobaide.app.data.network.dto.KeepAwakeStatus
import com.mobaide.app.ui.common.pixel.PixelCheckboxRow
import com.mobaide.app.ui.common.pixel.PixelSettingsSection
import com.mobaide.app.ui.theme.MobaideTheme

/** Web `AgentSettingsDialog.tsx` and iOS `KeepAwakeCopy` hold the same text. */
object KeepAwakeCopy {
    const val TITLE = "Keep awake"

    const val NO_AGENT =
        "Stops your computer from going to sleep while it is idle, so your sessions stay reachable. " +
            "Connect to an agent to set it up."

    fun label(agentName: String) = "Keep $agentName awake"

    fun hint(agentName: String) =
        "Keeps your sessions reachable while $agentName is idle. " +
            "The screen can still turn off on most computers. Closing a laptop lid still puts it to sleep."

    fun checking(agentName: String) = "Checking $agentName…"

    fun unreachable(agentName: String) = "Couldn’t reach $agentName. Is it online?"

    fun outdated(agentName: String) =
        "$agentName runs a Mobaide agent without this setting. It updates itself; check again after its next update."

    fun saveFailed(agentName: String) = "Couldn’t save this setting on $agentName. Try again."

    fun unsupported(agentName: String, message: String?) = message ?: "$agentName can’t be kept awake."

    fun failed(agentName: String, message: String?) =
        "$agentName can’t stay awake: " + (message ?: "The computer did not say why.")
}

/**
 * Keep awake for the connected agent: a checkbox row, the whole row one
 * target, and a line that says why the computer is not kept awake when the
 * agent could not do it, or the agent's note on how it keeps it awake.
 */
@Composable
fun KeepAwakeSection(
    state: KeepAwakeUiState,
    onKeepAwakeChange: (Boolean) -> Unit,
    modifier: Modifier = Modifier,
) {
    val name = state.agentName
    PixelSettingsSection(title = KeepAwakeCopy.TITLE, modifier = modifier.testTag("keep_awake_section")) {
        val status = state.status
        when {
            state.availability == KeepAwakeAvailability.NoAgent -> Note(KeepAwakeCopy.NO_AGENT)
            state.availability == KeepAwakeAvailability.Checking -> Note(KeepAwakeCopy.checking(name))
            state.availability == KeepAwakeAvailability.Unreachable -> Note(KeepAwakeCopy.unreachable(name))
            state.availability == KeepAwakeAvailability.Outdated -> Note(KeepAwakeCopy.outdated(name))
            status == null -> Note(KeepAwakeCopy.checking(name))
            else -> KeepAwakeRow(state, status, onKeepAwakeChange)
        }
    }
}

@Composable
private fun KeepAwakeRow(
    state: KeepAwakeUiState,
    status: KeepAwakeStatus,
    onKeepAwakeChange: (Boolean) -> Unit,
) {
    val name = state.agentName
    val unsupported = status.state == KeepAwakeStatus.STATE_UNSUPPORTED
    val checked = state.saving ?: status.enabled
    val enabled = state.saving == null && !(unsupported && !status.enabled)
    PixelCheckboxRow(
        label = KeepAwakeCopy.label(name),
        hint = KeepAwakeCopy.hint(name),
        checked = checked,
        enabled = enabled,
        onCheckedChange = onKeepAwakeChange,
        modifier = Modifier.testTag("keep_awake_checkbox"),
    )
    when {
        state.saveFailed -> Note(KeepAwakeCopy.saveFailed(name), error = true)
        unsupported -> Note(KeepAwakeCopy.unsupported(name, status.message))
        state.saving == null && status.enabled && status.state != KeepAwakeStatus.STATE_ACTIVE ->
            Note(KeepAwakeCopy.failed(name, status.message), error = true)
        status.state == KeepAwakeStatus.STATE_ACTIVE && status.message != null -> Note(status.message)
    }
}

@Composable
private fun Note(text: String, error: Boolean = false) {
    Text(
        text = text,
        modifier = Modifier
            .semantics { liveRegion = LiveRegionMode.Polite }
            .testTag("keep_awake_note"),
        style = MaterialTheme.typography.bodySmall,
        color = if (error) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurfaceVariant,
    )
}

private val previewState = KeepAwakeUiState(
    agentName = "MacBook",
    availability = KeepAwakeAvailability.Available,
    status = KeepAwakeStatus(enabled = true, state = KeepAwakeStatus.STATE_FAILED, message = "systemd-inhibit: Access denied"),
)

@Preview(name = "Keep awake light", showBackground = true, backgroundColor = 0xFFF4F4F4)
@Composable
private fun KeepAwakeSectionPreviewLight() {
    MobaideTheme(darkTheme = false) { KeepAwakeSection(previewState, onKeepAwakeChange = {}) }
}

@Preview(name = "Keep awake dark", showBackground = true, backgroundColor = 0xFF121212)
@Composable
private fun KeepAwakeSectionPreviewDark() {
    MobaideTheme(darkTheme = true) { KeepAwakeSection(previewState, onKeepAwakeChange = {}) }
}
