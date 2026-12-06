package com.mobaide.app.ui.settings

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.material3.CircularProgressIndicator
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
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import com.mobaide.app.data.network.dto.AntigravityKeySettings
import com.mobaide.app.ui.common.SecretTextField
import com.mobaide.app.ui.common.pixel.PixelAlertDialog
import com.mobaide.app.ui.common.pixel.PixelButton
import com.mobaide.app.ui.common.pixel.PixelButtonStyle
import com.mobaide.app.ui.common.pixel.PixelCheckbox
import com.mobaide.app.ui.theme.MobaideTheme

/** Web and iOS `AntigravityKeyCopy` hold the same text. */
object AntigravityKeyCopy {
    const val TITLE = "Antigravity"
    const val DESCRIPTION =
        "Use a Gemini API key instead of your Google login. Every token is billed to the key's Google Cloud project."
    const val NO_KEY = "No key saved"
    const val KEY_SAVED = "Key saved"
    const val ADD = "Add key"
    const val REPLACE = "Replace key"
    const val REMOVE = "Remove key"
    const val FIELD_LABEL = "Gemini API key"
    const val FIELD_PLACEHOLDER = "Paste your key"
    const val SAVE = "Save key"
    const val CANCEL = "Cancel"
    const val FIELD_HINT =
        "Use a key restricted to the Gemini API, with a spend cap. " +
            "With a free-tier key, Google may use your prompts and code to improve its products."
    const val CHECKING = "Checking the key…"
    const val REMOVE_TITLE = "Remove the Gemini API key?"
    const val REMOVE_TEXT = "Antigravity uses your Google login everywhere again."
    const val REMOVE_CONFIRM = "Remove"
    const val USE_FOR = "Use the key for"
    const val NEEDS_KEY = "Save a key to turn these on."
    const val TERMINAL_CAPTION = "Commands in terminal sessions can read the key."
    const val AUTO_SCAN_CAPTION = "In the terminal view, the commands Auto Scan runs can read the key."

    /** The switches in display order: wire value, label, caption. */
    val switches = listOf(
        Triple(AntigravityKeySettings.USE_CHAT, "Chats", null),
        Triple(AntigravityKeySettings.USE_TERMINAL, "Terminal sessions", TERMINAL_CAPTION),
        Triple(AntigravityKeySettings.USE_AUTO_SCAN, "Auto Scan", AUTO_SCAN_CAPTION),
        Triple(AntigravityKeySettings.USE_VOICE_CLEANUP, "Voice cleanup", null),
    )
}

/**
 * The Gemini API key for Antigravity: its status, the add / replace form, the
 * remove confirmation, and the switches that pick where the key is used.
 * The caller shows it only while [AntigravityKeyUiState.settings] is not null.
 */
@Composable
fun AntigravityKeySection(
    state: AntigravityKeyUiState,
    settings: AntigravityKeySettings,
    onOpenForm: () -> Unit,
    onCancelForm: () -> Unit,
    onSaveKey: (String) -> Unit,
    onAskRemove: () -> Unit,
    onDismissRemove: () -> Unit,
    onConfirmRemove: () -> Unit,
    onUseForChange: (String, Boolean) -> Unit,
    modifier: Modifier = Modifier,
) {
    val activity = state.activity
    Column(
        modifier = modifier
            .padding(horizontal = 16.dp, vertical = 8.dp)
            .testTag("antigravity_section"),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(text = AntigravityKeyCopy.TITLE, style = MaterialTheme.typography.titleMedium)
        Caption(AntigravityKeyCopy.DESCRIPTION)
        Text(
            text = if (settings.key_saved) AntigravityKeyCopy.KEY_SAVED else AntigravityKeyCopy.NO_KEY,
            modifier = Modifier.testTag("antigravity_key_status"),
            style = MaterialTheme.typography.bodyMedium,
        )
        if (activity.formOpen) {
            KeyForm(saving = activity.savingKey, onSave = onSaveKey, onCancel = onCancelForm)
        } else {
            Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                PixelButton(
                    text = if (settings.key_saved) AntigravityKeyCopy.REPLACE else AntigravityKeyCopy.ADD,
                    onClick = onOpenForm,
                    enabled = !state.busy,
                    modifier = Modifier.testTag("antigravity_add_key"),
                )
                if (settings.key_saved) {
                    PixelButton(
                        text = AntigravityKeyCopy.REMOVE,
                        onClick = onAskRemove,
                        style = PixelButtonStyle.DangerOutline,
                        enabled = !state.busy,
                        modifier = Modifier.testTag("antigravity_remove_key"),
                    )
                }
            }
        }
        activity.note?.let { Note(it) }
        activity.error?.let { Note(it, error = true) }

        Text(
            text = AntigravityKeyCopy.USE_FOR,
            modifier = Modifier.padding(top = 8.dp),
            style = MaterialTheme.typography.titleSmall,
        )
        if (!settings.key_saved) Caption(AntigravityKeyCopy.NEEDS_KEY)
        val switchesEnabled = settings.key_saved && !state.busy
        AntigravityKeyCopy.switches.forEach { (useFor, label, caption) ->
            UseForRow(
                label = label,
                caption = caption,
                checked = state.isOn(useFor),
                enabled = switchesEnabled,
                onChange = { onUseForChange(useFor, it) },
                modifier = Modifier.testTag("antigravity_use_for_$useFor"),
            )
        }
    }

    if (activity.confirmRemove) {
        PixelAlertDialog(
            onDismissRequest = onDismissRemove,
            title = { Text(AntigravityKeyCopy.REMOVE_TITLE) },
            text = { Text(AntigravityKeyCopy.REMOVE_TEXT) },
            confirmButton = {
                PixelButton(
                    text = AntigravityKeyCopy.REMOVE_CONFIRM,
                    onClick = onConfirmRemove,
                    style = PixelButtonStyle.Danger,
                    modifier = Modifier.testTag("antigravity_remove_confirm"),
                )
            },
            dismissButton = { PixelButton(text = AntigravityKeyCopy.CANCEL, onClick = onDismissRemove) },
        )
    }
}

/** The key lives only in this form's own state, which is dropped when the form closes after a save. */
@Composable
private fun KeyForm(
    saving: Boolean,
    onSave: (String) -> Unit,
    onCancel: () -> Unit,
) {
    var key by remember { mutableStateOf("") }
    var revealed by remember { mutableStateOf(false) }
    val canSave = !saving && key.isNotBlank()
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        SecretTextField(
            value = key,
            onValueChange = { key = it },
            label = AntigravityKeyCopy.FIELD_LABEL,
            placeholder = AntigravityKeyCopy.FIELD_PLACEHOLDER,
            revealed = revealed,
            onToggleRevealed = { revealed = !revealed },
            enabled = !saving,
            imeAction = ImeAction.Done,
            keyboardActions = KeyboardActions(onDone = { if (canSave) onSave(key) }),
            modifier = Modifier.fillMaxWidth(),
        )
        Caption(AntigravityKeyCopy.FIELD_HINT)
        if (saving) {
            Row(
                modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                verticalAlignment = Alignment.CenterVertically,
            ) {
                CircularProgressIndicator(modifier = Modifier.size(16.dp), strokeWidth = 2.dp)
                Spacer(modifier = Modifier.width(8.dp))
                Caption(AntigravityKeyCopy.CHECKING)
            }
        }
        Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            PixelButton(
                text = AntigravityKeyCopy.SAVE,
                onClick = { onSave(key) },
                style = PixelButtonStyle.Primary,
                enabled = canSave,
                modifier = Modifier.testTag("antigravity_save_key"),
            )
            PixelButton(text = AntigravityKeyCopy.CANCEL, onClick = onCancel, enabled = !saving)
        }
    }
}

@Composable
private fun UseForRow(
    label: String,
    caption: String?,
    checked: Boolean,
    enabled: Boolean,
    onChange: (Boolean) -> Unit,
    modifier: Modifier = Modifier,
) {
    Row(
        modifier = modifier
            .fillMaxWidth()
            .heightIn(min = 48.dp)
            .toggleable(value = checked, enabled = enabled, role = Role.Checkbox, onValueChange = onChange),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        PixelCheckbox(checked = checked, onCheckedChange = null, enabled = enabled)
        Spacer(modifier = Modifier.width(8.dp))
        Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text(
                text = label,
                style = MaterialTheme.typography.bodyMedium,
                color = if (enabled) MaterialTheme.colorScheme.onSurface else MaterialTheme.colorScheme.onSurfaceVariant,
            )
            caption?.let { Caption(it) }
        }
    }
}

@Composable
private fun Caption(text: String) {
    Text(
        text = text,
        style = MaterialTheme.typography.bodySmall,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
    )
}

@Composable
private fun Note(text: String, error: Boolean = false) {
    Text(
        text = text,
        modifier = Modifier
            .semantics { liveRegion = LiveRegionMode.Polite }
            .testTag("antigravity_note"),
        style = MaterialTheme.typography.bodySmall,
        color = if (error) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurfaceVariant,
    )
}

private val previewSettings = AntigravityKeySettings(
    key_saved = true,
    use_for = listOf(AntigravityKeySettings.USE_CHAT, AntigravityKeySettings.USE_AUTO_SCAN),
)

@Composable
private fun PreviewSection() {
    AntigravityKeySection(
        state = AntigravityKeyUiState(agentName = "MacBook", settings = previewSettings),
        settings = previewSettings,
        onOpenForm = {},
        onCancelForm = {},
        onSaveKey = {},
        onAskRemove = {},
        onDismissRemove = {},
        onConfirmRemove = {},
        onUseForChange = { _, _ -> },
    )
}

@Preview(name = "Antigravity key light", showBackground = true, backgroundColor = 0xFFF4F4F4)
@Composable
private fun AntigravityKeySectionPreviewLight() {
    MobaideTheme(darkTheme = false) { PreviewSection() }
}

@Preview(name = "Antigravity key dark", showBackground = true, backgroundColor = 0xFF121212)
@Composable
private fun AntigravityKeySectionPreviewDark() {
    MobaideTheme(darkTheme = true) { PreviewSection() }
}
