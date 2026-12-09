package com.mobaide.app.ui.settings

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.selection.toggleable
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import com.mobaide.app.ui.common.pixel.PixelAlertDialog
import com.mobaide.app.ui.common.pixel.PixelBlinkCursor
import com.mobaide.app.ui.common.pixel.PixelButton
import com.mobaide.app.ui.common.pixel.PixelButtonStyle
import com.mobaide.app.ui.common.pixel.PixelTextButton
import com.mobaide.app.ui.common.pixel.pixelSwitchColors
import com.mobaide.app.ui.securechannel.DeviceApprovalCopy
import com.mobaide.app.ui.theme.MobaideTheme

/**
 * The devices of the connected computer: who can use it with encryption,
 * the browser setting, and "Approve a new device".
 */
@Composable
fun ComputerDevicesSection(
    state: ComputerDevicesUiState,
    onRetry: () -> Unit,
    onAskRemove: (ComputerDeviceRow) -> Unit,
    onConfirmRemove: () -> Unit,
    onDismissRemove: () -> Unit,
    onAllowBrowsersChange: (Boolean) -> Unit,
    onApprove: () -> Unit,
    modifier: Modifier = Modifier,
) {
    Column(
        modifier = modifier
            .fillMaxWidth()
            .padding(16.dp)
            .testTag("computer_devices"),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(
            text = DeviceApprovalCopy.DEVICES_TITLE,
            style = MaterialTheme.typography.titleMedium,
            modifier = Modifier.semantics { heading() },
        )
        when (val content = state.content) {
            ComputerDevicesContent.NotEncrypted -> Note(DeviceApprovalCopy.NOT_ENCRYPTED)
            ComputerDevicesContent.Offline -> Note(DeviceApprovalCopy.COMPUTER_OFFLINE)
            ComputerDevicesContent.Loading -> Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                PixelBlinkCursor()
                Note(DeviceApprovalCopy.LOADING)
            }
            ComputerDevicesContent.UpdateComputer -> Note(DeviceApprovalCopy.UPDATE_COMPUTER)
            is ComputerDevicesContent.Failed -> {
                Note(content.message)
                PixelTextButton(onClick = onRetry) { Text(DeviceApprovalCopy.RETRY) }
            }
            is ComputerDevicesContent.Loaded -> {
                Note(DeviceApprovalCopy.DEVICES_HINT)
                content.devices.forEach { row ->
                    DeviceRow(row = row, enabled = !state.busy, onRemove = { onAskRemove(row) })
                }
                AllowBrowsersRow(
                    checked = content.allowBrowsers,
                    enabled = !state.busy,
                    onCheckedChange = onAllowBrowsersChange,
                )
                PixelButton(
                    text = DeviceApprovalCopy.APPROVE_ACTION,
                    onClick = onApprove,
                    enabled = !state.busy,
                    modifier = Modifier.testTag("computer_devices_approve"),
                )
            }
        }
    }
    state.removeTarget?.let { target ->
        PixelAlertDialog(
            onDismissRequest = onDismissRemove,
            title = { Text(DeviceApprovalCopy.removeTitle(target.name)) },
            text = { Text(DeviceApprovalCopy.REMOVE_TEXT) },
            confirmButton = {
                PixelButton(
                    text = DeviceApprovalCopy.REMOVE,
                    onClick = onConfirmRemove,
                    style = PixelButtonStyle.Danger,
                    modifier = Modifier.testTag("computer_device_remove_confirm"),
                )
            },
            dismissButton = {
                PixelTextButton(onClick = onDismissRemove) { Text(DeviceApprovalCopy.CANCEL) }
            },
        )
    }
}

@Composable
private fun Note(text: String) {
    Text(
        text = text,
        style = MaterialTheme.typography.bodySmall,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
        modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
    )
}

@Composable
private fun DeviceRow(row: ComputerDeviceRow, enabled: Boolean, onRemove: () -> Unit) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .heightIn(min = 48.dp)
            .testTag("computer_device_row"),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text(
                text = "${row.name} · ${row.platform}",
                style = MaterialTheme.typography.bodyMedium,
                fontWeight = FontWeight.SemiBold,
            )
            if (row.isThisDevice) {
                Text(
                    text = DeviceApprovalCopy.THIS_DEVICE,
                    style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.primary,
                )
            }
            Text(
                text = row.addedBy,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            Text(
                text = row.lastSeen,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        // A device does not remove itself (PROTOCOL.md): its own row has no Remove.
        if (!row.isThisDevice) {
            PixelTextButton(onClick = onRemove, enabled = enabled) { Text(DeviceApprovalCopy.REMOVE) }
        }
    }
}

@Composable
private fun AllowBrowsersRow(checked: Boolean, enabled: Boolean, onCheckedChange: (Boolean) -> Unit) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .heightIn(min = 48.dp)
            .toggleable(value = checked, enabled = enabled, role = Role.Switch, onValueChange = onCheckedChange)
            .testTag("computer_devices_allow_browsers"),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(modifier = Modifier.weight(1f)) {
            Text(DeviceApprovalCopy.ALLOW_BROWSERS, style = MaterialTheme.typography.bodyMedium)
            Text(
                text = DeviceApprovalCopy.ALLOW_BROWSERS_HINT,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        Switch(checked = checked, onCheckedChange = null, enabled = enabled, colors = pixelSwitchColors())
    }
}

private val previewState = ComputerDevicesUiState(
    visible = true,
    content = ComputerDevicesContent.Loaded(
        devices = listOf(
            ComputerDeviceRow("a", "Pixel 8", "Android", DeviceApprovalCopy.ADDED_BY_PAIRING, "Last seen just now", true),
            ComputerDeviceRow("b", "Firefox", "Browser", DeviceApprovalCopy.approvedBy("Pixel 8"), "Last seen 3 h ago", false),
        ),
        allowBrowsers = true,
    ),
)

@Preview(name = "Computer devices light", showBackground = true)
@Composable
private fun ComputerDevicesPreviewLight() {
    MobaideTheme(darkTheme = false) { ComputerDevicesSection(previewState, {}, {}, {}, {}, {}, {}) }
}

@Preview(name = "Computer devices dark", showBackground = true, backgroundColor = 0xFF121212)
@Composable
private fun ComputerDevicesPreviewDark() {
    MobaideTheme(darkTheme = true) { ComputerDevicesSection(previewState, {}, {}, {}, {}, {}, {}) }
}
