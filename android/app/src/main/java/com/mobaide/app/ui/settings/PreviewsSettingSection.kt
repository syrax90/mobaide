package com.mobaide.app.ui.settings

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.defaultMinSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.selection.toggleable
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import com.mobaide.app.ui.common.pixel.PixelCheckbox
import com.mobaide.app.ui.preview.PreviewCopy
import com.mobaide.app.ui.theme.MobaideTheme

const val PREVIEWS_SETTING_CHECKBOX_TAG = "previews_setting_checkbox"
const val PREVIEWS_SETTING_ERROR_TAG = "previews_setting_error"
const val PREVIEWS_SETTING_STRICT_TAG = "previews_setting_strict"

/** "Allow previews": a checkbox row, the whole row one target. Web `AgentSettingsDialog` mirrors it. */
@Composable
fun PreviewsSettingSection(
    state: PreviewsSettingUiState,
    onAllowedChange: (Boolean) -> Unit,
    modifier: Modifier = Modifier,
) {
    val checked = state.saving ?: state.allowed
    Column(
        modifier = modifier
            .padding(horizontal = 16.dp, vertical = 8.dp)
            .testTag("previews_setting_section"),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(text = PreviewCopy.SETTING_TITLE, style = MaterialTheme.typography.titleMedium)
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .defaultMinSize(minHeight = 48.dp)
                .toggleable(
                    value = checked,
                    enabled = state.saving == null,
                    role = Role.Checkbox,
                    onValueChange = onAllowedChange,
                )
                .testTag(PREVIEWS_SETTING_CHECKBOX_TAG),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            PixelCheckbox(checked = checked, onCheckedChange = null, enabled = state.saving == null)
            Spacer(modifier = Modifier.width(8.dp))
            Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text(PreviewCopy.ALLOW_LABEL, style = MaterialTheme.typography.bodyMedium)
                Text(
                    text = PreviewCopy.allowHint(state.agentName),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
        if (state.strict) Note(PreviewCopy.STRICT, PREVIEWS_SETTING_STRICT_TAG)
        if (state.saveFailed) {
            Note(PreviewCopy.allowSaveFailed(state.agentName), PREVIEWS_SETTING_ERROR_TAG, error = true)
        }
    }
}

@Composable
private fun Note(text: String, tag: String, error: Boolean = false) {
    Text(
        text = text,
        modifier = Modifier
            .semantics { liveRegion = LiveRegionMode.Polite }
            .testTag(tag),
        style = MaterialTheme.typography.bodySmall,
        color = if (error) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurfaceVariant,
    )
}

private val previewState = PreviewsSettingUiState(agentName = "MacBook", visible = true, allowed = true)

@Preview(name = "Allow previews light", showBackground = true, backgroundColor = 0xFFF4F4F4)
@Composable
private fun PreviewsSettingSectionPreviewLight() {
    MobaideTheme(darkTheme = false) { PreviewsSettingSection(previewState, onAllowedChange = {}) }
}

@Preview(name = "Allow previews dark", showBackground = true, backgroundColor = 0xFF121212)
@Composable
private fun PreviewsSettingSectionPreviewDark() {
    MobaideTheme(darkTheme = true) {
        PreviewsSettingSection(previewState.copy(strict = true, saveFailed = true), onAllowedChange = {})
    }
}
