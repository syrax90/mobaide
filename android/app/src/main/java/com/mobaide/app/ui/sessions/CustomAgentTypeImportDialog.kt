package com.mobaide.app.ui.sessions

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.verticalScroll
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
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import com.mobaide.app.data.network.dto.CustomAgentTypeDto
import com.mobaide.app.ui.common.pixel.PixelAlertDialog
import com.mobaide.app.ui.common.pixel.PixelButton
import com.mobaide.app.ui.common.pixel.PixelButtonStyle
import com.mobaide.app.ui.common.pixel.PixelCheckbox
import com.mobaide.app.ui.common.pixel.PixelTextButton
import com.mobaide.app.ui.theme.ChromeFontFamily
import com.mobaide.app.ui.theme.MobaideTheme
import com.mobaide.app.ui.theme.pixel

/** The texts of custom agent types kept on a computer; the same words on iOS and the web. */
object CustomAgentTypesCopy {
    const val IMPORT_TITLE = "Import custom agent types"
    const val IMPORT_ACTION = "Import custom agent types…"
    const val IMPORT_ACTION_HINT = "Copy your custom agent types to this computer"
    const val IMPORT_INTRO_DETAIL = "This computer now keeps its own list. Choose the types to copy to it."
    const val IMPORT_WARNING = "The Mobaide server stored these commands. Check each command before you import it."
    const val IMPORT_BUTTON = "Import"
    const val IMPORTING = "Importing…"
    const val SKIP_BUTTON = "Skip"
    const val DONE = "Done"
    const val DONE_TITLE = "Import done"
    const val NONE_IMPORTED = "No type was imported."
    const val ADD_HINT_ACCOUNT = "Name + launch command, synced to your account"
    const val ADD_HINT_LOCAL = "Name + launch command, saved on this computer"
    const val NO_REASON = "The computer did not say why."

    fun importIntro(computer: String) = "Import your custom agent types to $computer"

    fun imported(count: Int) = when (count) {
        0 -> NONE_IMPORTED
        1 -> "Imported 1 type."
        else -> "Imported $count types."
    }

    fun skipped(name: String, reason: String) = "$name: not imported. ${skipReason(reason)}"

    fun skipReason(reason: String) = when (reason) {
        "exists" -> "This computer has this type already."
        "name_taken" -> "This computer has a type with this name."
        "limit" -> "This computer has 20 types already."
        "invalid" -> "The name or the command is not valid."
        else -> NO_REASON
    }

    fun importFailed(reason: String) = "Could not import: $reason"

    fun savedOn(computer: String) = "Saved on $computer. Other computers have their own list."

    fun deleteLocal(name: String, computer: String) =
        "Delete \"$name\" from $computer? Saved shortcuts stay. Running sessions are not affected."
}

/**
 * Copies the custom agent types of the account to a computer that keeps its
 * own list. Each type shows its full command, because the Mobaide server
 * stored it and the computer will run it. Skip tells the computer too, so it
 * stops offering the import.
 */
@Composable
fun CustomAgentTypeImportDialog(
    state: TypeImportState,
    computerName: String,
    onToggle: (String) -> Unit,
    onImport: () -> Unit,
    onSkip: () -> Unit,
    onDismiss: () -> Unit,
    modifier: Modifier = Modifier,
) {
    when (state) {
        TypeImportState.Hidden -> Unit
        is TypeImportState.Offer -> ImportOfferDialog(state, computerName, onToggle, onImport, onSkip, onDismiss, modifier)
        is TypeImportState.Done -> ImportDoneDialog(state, onDismiss, modifier)
    }
}

@Composable
private fun ImportOfferDialog(
    offer: TypeImportState.Offer,
    computerName: String,
    onToggle: (String) -> Unit,
    onImport: () -> Unit,
    onSkip: () -> Unit,
    onDismiss: () -> Unit,
    modifier: Modifier,
) {
    PixelAlertDialog(
        onDismissRequest = { if (!offer.sending) onDismiss() },
        modifier = modifier.testTag("custom_type_import_dialog"),
        title = { Text(CustomAgentTypesCopy.IMPORT_TITLE) },
        text = {
            Column(
                modifier = Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text(CustomAgentTypesCopy.importIntro(computerName), style = MaterialTheme.typography.bodyMedium)
                Text(
                    text = CustomAgentTypesCopy.IMPORT_INTRO_DETAIL,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                Text(
                    text = CustomAgentTypesCopy.IMPORT_WARNING,
                    color = MaterialTheme.pixel.warning,
                    style = MaterialTheme.typography.bodyMedium,
                )
                offer.error?.let {
                    Text(
                        text = it,
                        color = MaterialTheme.colorScheme.error,
                        style = MaterialTheme.typography.bodySmall,
                        modifier = Modifier
                            .semantics { liveRegion = LiveRegionMode.Polite }
                            .testTag("custom_type_import_error"),
                    )
                }
                offer.types.forEach { type ->
                    ImportRow(
                        type = type,
                        checked = type.id in offer.selected,
                        enabled = !offer.sending,
                        onToggle = { onToggle(type.id) },
                    )
                }
            }
        },
        confirmButton = {
            PixelButton(
                text = if (offer.sending) CustomAgentTypesCopy.IMPORTING else CustomAgentTypesCopy.IMPORT_BUTTON,
                onClick = onImport,
                style = PixelButtonStyle.Primary,
                enabled = !offer.sending && offer.selected.isNotEmpty(),
                modifier = Modifier.testTag("custom_type_import_confirm"),
            )
        },
        dismissButton = {
            PixelTextButton(
                onClick = onSkip,
                enabled = !offer.sending,
                modifier = Modifier.testTag("custom_type_import_skip"),
            ) { Text(CustomAgentTypesCopy.SKIP_BUTTON) }
        },
    )
}

@Composable
private fun ImportRow(type: CustomAgentTypeDto, checked: Boolean, enabled: Boolean, onToggle: () -> Unit) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .heightIn(min = 48.dp)
            .toggleable(value = checked, enabled = enabled, role = Role.Checkbox, onValueChange = { onToggle() })
            .testTag("custom_type_import_row_${type.id}"),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        PixelCheckbox(checked = checked, onCheckedChange = null, enabled = enabled)
        Column(modifier = Modifier.weight(1f)) {
            Text(type.name, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold)
            Text(
                text = type.command,
                style = MaterialTheme.typography.bodySmall,
                fontFamily = ChromeFontFamily,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

@Composable
private fun ImportDoneDialog(done: TypeImportState.Done, onDismiss: () -> Unit, modifier: Modifier) {
    PixelAlertDialog(
        onDismissRequest = onDismiss,
        modifier = modifier.testTag("custom_type_import_result"),
        title = { Text(CustomAgentTypesCopy.DONE_TITLE) },
        text = {
            Column(
                modifier = Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text(CustomAgentTypesCopy.imported(done.imported))
                done.skipped.forEach { line ->
                    Text(line, style = MaterialTheme.typography.bodySmall)
                }
            }
        },
        confirmButton = {
            PixelTextButton(onClick = onDismiss) { Text(CustomAgentTypesCopy.DONE) }
        },
    )
}

private val previewTypes = listOf(
    CustomAgentTypeDto("ab12cd34ef56", "Aider", "aider --model sonnet", "2026-07-28T00:00:00+00:00", "2026-07-28T00:00:00+00:00"),
    CustomAgentTypeDto("0123456789ab", "Goose", "goose session", "2026-07-28T00:00:00+00:00", "2026-07-28T00:00:00+00:00"),
)

@Preview(name = "Offer, light", showBackground = true)
@Composable
private fun CustomAgentTypeImportOfferPreview() {
    MobaideTheme(darkTheme = false) {
        CustomAgentTypeImportDialog(
            state = TypeImportState.Offer(previewTypes, selected = setOf("ab12cd34ef56")),
            computerName = "MacBook Pro",
            onToggle = {},
            onImport = {},
            onSkip = {},
            onDismiss = {},
        )
    }
}

@Preview(name = "Result, dark", showBackground = true)
@Composable
private fun CustomAgentTypeImportResultPreview() {
    MobaideTheme(darkTheme = true) {
        CustomAgentTypeImportDialog(
            state = TypeImportState.Done(imported = 1, skipped = listOf(CustomAgentTypesCopy.skipped("Goose", "name_taken"))),
            computerName = "MacBook Pro",
            onToggle = {},
            onImport = {},
            onSkip = {},
            onDismiss = {},
        )
    }
}
