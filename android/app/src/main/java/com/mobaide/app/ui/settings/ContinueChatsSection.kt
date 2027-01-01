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
import com.mobaide.app.ui.common.pixel.PixelCheckboxRow
import com.mobaide.app.ui.common.pixel.PixelSettingsSection
import com.mobaide.app.ui.theme.MobaideTheme

/** Web `AgentSettingsDialog.tsx` and iOS `ContinueChatsCopy` hold the same text. */
object ContinueChatsCopy {
    const val TITLE = "Interrupted chats"

    const val LABEL = "Continue interrupted chats after a restart"

    const val HINT =
        "If your computer or the Mobaide agent restarts during a turn and is back within an hour, " +
            "the chat goes on by itself. Uses tokens. A command that was cut may run again."

    fun saveFailed(agentName: String) = "Couldn’t save this setting on $agentName. Try again."
}

/** Whether chats whose turn a restart of the agent cut continue by themselves. */
@Composable
fun ContinueChatsSection(
    state: ContinueChatsUiState,
    agentName: String,
    onEnabledChange: (Boolean) -> Unit,
    modifier: Modifier = Modifier,
) {
    PixelSettingsSection(title = ContinueChatsCopy.TITLE, modifier = modifier.testTag("continue_chats_section")) {
        PixelCheckboxRow(
            label = ContinueChatsCopy.LABEL,
            hint = ContinueChatsCopy.HINT,
            checked = state.saving ?: state.enabled,
            enabled = state.saving == null,
            onCheckedChange = onEnabledChange,
            modifier = Modifier.testTag("continue_chats_checkbox"),
        )
        if (state.saveFailed) {
            Text(
                text = ContinueChatsCopy.saveFailed(agentName),
                modifier = Modifier
                    .semantics { liveRegion = LiveRegionMode.Polite }
                    .testTag("continue_chats_error"),
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.error,
            )
        }
    }
}

private val previewState = ContinueChatsUiState(visible = true, enabled = true)

@Preview(name = "Interrupted chats light", showBackground = true, backgroundColor = 0xFFF4F4F4)
@Composable
private fun ContinueChatsSectionPreviewLight() {
    MobaideTheme(darkTheme = false) { ContinueChatsSection(previewState, "MacBook", onEnabledChange = {}) }
}

@Preview(name = "Interrupted chats dark", showBackground = true, backgroundColor = 0xFF121212)
@Composable
private fun ContinueChatsSectionPreviewDark() {
    MobaideTheme(darkTheme = true) { ContinueChatsSection(previewState, "MacBook", onEnabledChange = {}) }
}
