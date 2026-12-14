package com.mobaide.app.ui.agents

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import com.mobaide.app.ui.common.SecretTextField
import com.mobaide.app.ui.common.pixel.PixelAlertDialog
import com.mobaide.app.ui.common.pixel.PixelButton
import com.mobaide.app.ui.common.pixel.PixelTextButton
import com.mobaide.app.ui.theme.MobaideTheme

internal const val PASTE_CODE_ACTION = "Paste a code"
internal const val PASTE_CODE_INSTEAD = "Paste a code instead"
private const val PASTE_CODE_TEXT =
    "Paste a pairing code, a pairing link, an enrolment code, or an approval code from another device."
private const val PASTE_CODE_LABEL = "Code"
private const val PASTE_CODE_USE = "Use code"

/**
 * The paste box of My Agents (decision D10): the text goes the same way as a
 * scanned code. The field hides its text, because a code holds a secret.
 */
@Composable
fun PasteCodeDialog(
    onSubmit: (String) -> Unit,
    onDismiss: () -> Unit,
) {
    // Not saveable: a code holds a secret and must not go into the saved state.
    var text by remember { mutableStateOf("") }
    var revealed by remember { mutableStateOf(false) }
    PixelAlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(PASTE_CODE_ACTION) },
        text = {
            Column(
                modifier = Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Text(PASTE_CODE_TEXT)
                SecretTextField(
                    value = text,
                    onValueChange = { text = it },
                    label = PASTE_CODE_LABEL,
                    revealed = revealed,
                    onToggleRevealed = { revealed = !revealed },
                    modifier = Modifier
                        .fillMaxWidth()
                        .testTag("paste_code_field"),
                    imeAction = ImeAction.Done,
                )
            }
        },
        confirmButton = {
            PixelButton(
                text = PASTE_CODE_USE,
                onClick = { onSubmit(text) },
                enabled = text.isNotBlank(),
                modifier = Modifier.testTag("paste_code_use"),
            )
        },
        dismissButton = {
            PixelTextButton(onClick = onDismiss) { Text("Cancel") }
        },
    )
}

@Preview(name = "Paste code light", showBackground = true)
@Composable
private fun PasteCodeDialogPreviewLight() {
    MobaideTheme(darkTheme = false) { PasteCodeDialog(onSubmit = {}, onDismiss = {}) }
}

@Preview(name = "Paste code dark", showBackground = true, backgroundColor = 0xFF121212)
@Composable
private fun PasteCodeDialogPreviewDark() {
    MobaideTheme(darkTheme = true) { PasteCodeDialog(onSubmit = {}, onDismiss = {}) }
}
