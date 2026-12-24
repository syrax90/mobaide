package com.mobaide.app.ui.settings

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.produceState
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import com.mobaide.app.ui.common.pixel.PixelAlertDialog
import com.mobaide.app.ui.common.pixel.PixelButton
import com.mobaide.app.ui.common.pixel.PixelButtonStyle
import com.mobaide.app.ui.common.pixel.PixelCheckboxRow
import com.mobaide.app.ui.common.pixel.PixelSettingsLabel
import com.mobaide.app.ui.common.pixel.PixelSettingsSection
import com.mobaide.app.ui.common.pixel.PixelTextButton
import com.mobaide.app.ui.preview.PreviewCopy
import com.mobaide.app.ui.sessions.relativeTime
import com.mobaide.app.ui.theme.MobaideTheme
import com.mobaide.app.ui.theme.pixel
import kotlinx.coroutines.delay

const val PREVIEWS_SETTING_CHECKBOX_TAG = "previews_setting_checkbox"
const val PREVIEWS_SETTING_ERROR_TAG = "previews_setting_error"
const val OPEN_PREVIEWS_STATUS_TAG = "open_previews_status"
const val OPEN_PREVIEWS_ERROR_TAG = "open_previews_error"
const val PREVIEWS_CONSENT_CONFIRM_TAG = "previews_consent_confirm"
const val PREVIEWS_CONSENT_CANCEL_TAG = "previews_consent_cancel"

fun openPreviewStopTag(id: String) = "open_preview_stop_$id"

/** "Opened 5 min ago" moves on by itself this often. */
private const val CLOCK_MS = 60_000L

/**
 * The dev-server previews of the computer: the "Allow previews" row, the whole
 * row one target, and every open preview with Stop. A preview outlives the
 * session that opened it, so this is the place to stop one without a session.
 * Web `PreviewsSetting` mirrors it.
 */
@Composable
fun PreviewsSettingSection(
    state: PreviewsSettingUiState,
    onAllowedChange: (Boolean) -> Unit,
    onConfirmConsent: () -> Unit,
    onDismissConsent: () -> Unit,
    onStop: (OpenPreviewRow) -> Unit,
    modifier: Modifier = Modifier,
) {
    val checked = state.saving ?: state.allowed
    PixelSettingsSection(
        title = PreviewCopy.SETTING_TITLE,
        modifier = modifier.testTag("previews_setting_section"),
    ) {
        PixelCheckboxRow(
            label = PreviewCopy.ALLOW_LABEL,
            hint = PreviewCopy.allowHint(state.agentName),
            checked = checked,
            enabled = state.saving == null,
            onCheckedChange = onAllowedChange,
            modifier = Modifier.testTag(PREVIEWS_SETTING_CHECKBOX_TAG),
        )
        when (state.saveError) {
            PreviewsSaveError.None -> Unit
            PreviewsSaveError.Failed ->
                ErrorText(PreviewCopy.allowSaveFailed(state.agentName), PREVIEWS_SETTING_ERROR_TAG)
            PreviewsSaveError.SecureChannelRequired ->
                ErrorText(PreviewCopy.SECURE_FIRST_SETTING, PREVIEWS_SETTING_ERROR_TAG)
        }
        when (val open = state.open) {
            OpenPreviewsContent.Hidden -> Unit
            OpenPreviewsContent.Unreachable -> Status(PreviewCopy.UNREACHABLE)
            OpenPreviewsContent.Strict -> Status(PreviewCopy.STRICT)
            OpenPreviewsContent.RelayUnsupported -> Status(PreviewCopy.RELAY_UNSUPPORTED)
            is OpenPreviewsContent.Open -> OpenPreviews(open.rows, state.stoppingId, state.stopError, onStop)
        }
    }
    if (state.asking) PreviewsConsentDialog(onConfirm = onConfirmConsent, onDismiss = onDismissConsent)
}

/** Strict mode: previews are the one exception to end-to-end encryption, so the user accepts it first. */
@Composable
private fun PreviewsConsentDialog(onConfirm: () -> Unit, onDismiss: () -> Unit) {
    PixelAlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(PreviewCopy.CONSENT_TITLE) },
        text = {
            Text(text = PreviewCopy.CONSENT, modifier = Modifier.verticalScroll(rememberScrollState()))
        },
        confirmButton = {
            PixelButton(
                text = PreviewCopy.CONSENT_CONFIRM,
                onClick = onConfirm,
                style = PixelButtonStyle.Danger,
                modifier = Modifier.testTag(PREVIEWS_CONSENT_CONFIRM_TAG),
            )
        },
        dismissButton = {
            PixelTextButton(
                onClick = onDismiss,
                modifier = Modifier.testTag(PREVIEWS_CONSENT_CANCEL_TAG),
            ) { Text(PreviewCopy.CANCEL) }
        },
    )
}

@Preview(name = "Preview consent light", showBackground = true)
@Composable
private fun PreviewsConsentDialogPreviewLight() {
    MobaideTheme(darkTheme = false) { PreviewsConsentDialog({}, {}) }
}

@Preview(name = "Preview consent dark", showBackground = true)
@Composable
private fun PreviewsConsentDialogPreviewDark() {
    MobaideTheme(darkTheme = true) { PreviewsConsentDialog({}, {}) }
}

@Composable
private fun OpenPreviews(
    rows: List<OpenPreviewRow>,
    stoppingId: String?,
    error: String?,
    onStop: (OpenPreviewRow) -> Unit,
) {
    HorizontalDivider(thickness = 2.dp, color = MaterialTheme.pixel.surface2)
    PixelSettingsLabel(PreviewCopy.OPEN_PREVIEWS)
    if (rows.isEmpty()) {
        Hint(PreviewCopy.NO_GRANTS)
    } else {
        val now by produceState(System.currentTimeMillis(), rows) {
            while (true) {
                value = System.currentTimeMillis()
                delay(CLOCK_MS)
            }
        }
        rows.forEach { row ->
            OpenPreviewItem(row, now, stopEnabled = stoppingId == null, onStop = { onStop(row) })
        }
        Hint(PreviewCopy.OPEN_HINT)
    }
    if (error != null) ErrorText(error, OPEN_PREVIEWS_ERROR_TAG)
}

@Composable
private fun OpenPreviewItem(row: OpenPreviewRow, now: Long, stopEnabled: Boolean, onStop: () -> Unit) {
    val opened = relativeTime(row.openedAt, now)?.let(PreviewCopy::opened)
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .padding(vertical = 4.dp),
        horizontalArrangement = Arrangement.spacedBy(12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text(PreviewCopy.portName(row.port), style = MaterialTheme.typography.titleSmall)
            Hint(listOfNotNull(row.session, opened).joinToString(" · "))
        }
        PixelButton(
            text = PreviewCopy.STOP,
            onClick = onStop,
            style = PixelButtonStyle.DangerOutline,
            enabled = stopEnabled,
            modifier = Modifier
                .semantics { contentDescription = PreviewCopy.stopLabel(row.port) }
                .testTag(openPreviewStopTag(row.id)),
        )
    }
}

@Composable
private fun Hint(text: String) {
    Text(
        text = text,
        style = MaterialTheme.typography.bodySmall,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
    )
}

@Composable
private fun Status(text: String) {
    Text(
        text = text,
        modifier = Modifier
            .semantics { liveRegion = LiveRegionMode.Polite }
            .testTag(OPEN_PREVIEWS_STATUS_TAG),
        style = MaterialTheme.typography.bodySmall,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
    )
}

@Composable
private fun ErrorText(text: String, tag: String) {
    Text(
        text = text,
        modifier = Modifier
            .semantics { liveRegion = LiveRegionMode.Polite }
            .testTag(tag),
        style = MaterialTheme.typography.bodySmall,
        color = MaterialTheme.colorScheme.error,
    )
}

private val previewState = PreviewsSettingUiState(
    agentName = "MacBook",
    visible = true,
    allowed = true,
    open = OpenPreviewsContent.Open(
        listOf(
            OpenPreviewRow("a", 5173, PreviewCopy.SESSION_CLOSED, "2026-12-23T10:00:00Z"),
            OpenPreviewRow("b", 8000, "Claude Code · website", "2026-12-23T11:00:00Z"),
        ),
    ),
)

@Preview(name = "Previews setting light", showBackground = true, backgroundColor = 0xFFF4F4F4)
@Composable
private fun PreviewsSettingSectionPreviewLight() {
    MobaideTheme(darkTheme = false) { PreviewsSettingSection(previewState, {}, {}, {}, {}) }
}

@Preview(name = "Previews setting dark", showBackground = true, backgroundColor = 0xFF121212)
@Composable
private fun PreviewsSettingSectionPreviewDark() {
    MobaideTheme(darkTheme = true) {
        PreviewsSettingSection(previewState.copy(stopError = PreviewCopy.stopFailed(5173)), {}, {}, {}, {})
    }
}
