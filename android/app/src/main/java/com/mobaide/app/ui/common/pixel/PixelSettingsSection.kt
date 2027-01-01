package com.mobaide.app.ui.common.pixel

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import com.mobaide.app.ui.theme.MobaideTheme
import com.mobaide.app.ui.theme.chromeCaps

/** One group of settings: a small chrome title above a bordered plate. Web `AgentSettingsSection` mirrors it. */
@Composable
fun PixelSettingsSection(
    title: String,
    modifier: Modifier = Modifier,
    content: @Composable ColumnScope.() -> Unit,
) {
    Column(
        modifier = modifier
            .fillMaxWidth()
            .padding(horizontal = 16.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        PixelSettingsLabel(title)
        PixelCard(modifier = Modifier.fillMaxWidth()) {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(14.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
                content = content,
            )
        }
    }
}

/** The title of a settings section, or of a group of rows inside one. */
@Composable
fun PixelSettingsLabel(text: String, modifier: Modifier = Modifier) {
    Text(
        text = text.chromeCaps(),
        style = MaterialTheme.typography.labelLarge,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
        modifier = modifier.semantics {
            heading()
            contentDescription = text
        },
    )
}

@Composable
private fun PreviewSection() {
    PixelSettingsSection(title = "Keep awake") {
        Text("Keep MacBook awake", style = MaterialTheme.typography.bodyMedium)
    }
}

@Preview(name = "Settings section light", showBackground = true, backgroundColor = 0xFFF4F4F4)
@Composable
private fun PixelSettingsSectionPreviewLight() {
    MobaideTheme(darkTheme = false) { PreviewSection() }
}

@Preview(name = "Settings section dark", showBackground = true, backgroundColor = 0xFF121212)
@Composable
private fun PixelSettingsSectionPreviewDark() {
    MobaideTheme(darkTheme = true) { PreviewSection() }
}
