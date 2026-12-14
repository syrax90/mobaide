package com.mobaide.app.ui.settings

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.verticalScroll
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
import com.mobaide.app.ui.common.pixel.PixelCheckbox
import com.mobaide.app.ui.common.pixel.PixelTextButton
import com.mobaide.app.ui.common.pixel.pixelSwitchColors
import com.mobaide.app.ui.securechannel.DeviceApprovalCopy
import com.mobaide.app.ui.theme.MobaideTheme

/**
 * The devices of the connected computer: who can use it with encryption,
 * the browser setting, strict mode, and "Approve a new device".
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
    onStrictModeChange: (Boolean) -> Unit,
    onStrictRefuseBrowsersChange: (Boolean) -> Unit,
    onConfirmStrictMode: () -> Unit,
    onDismissStrictMode: () -> Unit,
    modifier: Modifier = Modifier,
    computerName: String = "",
    onConfirmStrictModeOff: () -> Unit = {},
) {
    // While the computer still takes plaintext, a removal and the browser switch stop only the encrypted way in.
    val strict = (state.content as? ComputerDevicesContent.Loaded)?.strictMode == true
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
                SettingSwitchRow(
                    title = DeviceApprovalCopy.ALLOW_BROWSERS,
                    hint = if (strict) {
                        DeviceApprovalCopy.ALLOW_BROWSERS_HINT
                    } else {
                        DeviceApprovalCopy.ALLOW_BROWSERS_HINT_NOT_STRICT
                    },
                    checked = content.allowBrowsers,
                    enabled = !state.busy,
                    onCheckedChange = onAllowBrowsersChange,
                    modifier = Modifier.testTag("computer_devices_allow_browsers"),
                )
                content.strictMode?.let { strict ->
                    SettingSwitchRow(
                        title = DeviceApprovalCopy.STRICT_MODE,
                        hint = DeviceApprovalCopy.STRICT_MODE_HINT,
                        checked = strict,
                        enabled = !state.busy,
                        onCheckedChange = onStrictModeChange,
                        modifier = Modifier.testTag("computer_devices_strict_mode"),
                    )
                }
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
            text = {
                Text(
                    if (strict) {
                        DeviceApprovalCopy.REMOVE_TEXT
                    } else {
                        "${DeviceApprovalCopy.REMOVE_TEXT} ${DeviceApprovalCopy.REMOVE_TEXT_NOT_STRICT}"
                    },
                    modifier = Modifier.verticalScroll(rememberScrollState()),
                )
            },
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
    state.strictConfirm?.let { confirm ->
        StrictModeDialog(
            confirm = confirm,
            onRefuseBrowsersChange = onStrictRefuseBrowsersChange,
            onConfirm = onConfirmStrictMode,
            onDismiss = onDismissStrictMode,
        )
    }
    if (state.strictOffConfirm) {
        PixelAlertDialog(
            onDismissRequest = onDismissStrictMode,
            title = { Text(DeviceApprovalCopy.STRICT_OFF_TITLE) },
            text = {
                Text(
                    text = DeviceApprovalCopy.strictOffText(computerName.ifBlank { "This computer" }),
                    modifier = Modifier.verticalScroll(rememberScrollState()),
                )
            },
            confirmButton = {
                PixelButton(
                    text = DeviceApprovalCopy.STRICT_OFF_CONFIRM,
                    onClick = onConfirmStrictModeOff,
                    style = PixelButtonStyle.Danger,
                    modifier = Modifier.testTag("computer_devices_strict_off_confirm"),
                )
            },
            dismissButton = {
                PixelTextButton(onClick = onDismissStrictMode) { Text(DeviceApprovalCopy.CANCEL) }
            },
        )
    }
}

@Composable
private fun StrictModeDialog(
    confirm: StrictModeConfirm,
    onRefuseBrowsersChange: (Boolean) -> Unit,
    onConfirm: () -> Unit,
    onDismiss: () -> Unit,
) {
    PixelAlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(DeviceApprovalCopy.STRICT_CONFIRM_TITLE) },
        text = {
            Column(
                modifier = Modifier
                    .verticalScroll(rememberScrollState())
                    .testTag("computer_devices_strict_confirm"),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                when (confirm) {
                    StrictModeConfirm.Checking -> Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        PixelBlinkCursor()
                        Text(DeviceApprovalCopy.STRICT_CHECKING)
                    }
                    is StrictModeConfirm.Ready -> when {
                        confirm.devices == null -> Text(DeviceApprovalCopy.STRICT_DEVICES_FAILED)
                        confirm.devices.isEmpty() -> Text(DeviceApprovalCopy.STRICT_ALL_ENROLLED)
                        else -> {
                            Text(DeviceApprovalCopy.STRICT_LOSE_ACCESS)
                            DeviceApprovalCopy.countedNames(confirm.devices).forEach { name ->
                                Text(
                                    text = "• $name",
                                    style = MaterialTheme.typography.bodyMedium,
                                    fontWeight = FontWeight.SemiBold,
                                )
                            }
                        }
                    }
                }
                Text(DeviceApprovalCopy.STRICT_OLD_APPS)
                if (confirm is StrictModeConfirm.Ready) {
                    confirm.refuseBrowsers?.let { refuse ->
                        RefuseBrowsersRow(
                            checked = refuse,
                            browsersEnrolled = confirm.browsersEnrolled,
                            onCheckedChange = onRefuseBrowsersChange,
                        )
                    }
                }
            }
        },
        confirmButton = {
            PixelButton(
                text = DeviceApprovalCopy.STRICT_CONFIRM,
                onClick = onConfirm,
                style = PixelButtonStyle.Danger,
                enabled = confirm is StrictModeConfirm.Ready,
                modifier = Modifier.testTag("computer_devices_strict_confirm_button"),
            )
        },
        dismissButton = {
            PixelTextButton(onClick = onDismiss) { Text(DeviceApprovalCopy.CANCEL) }
        },
    )
}

@Composable
private fun RefuseBrowsersRow(checked: Boolean, browsersEnrolled: Boolean, onCheckedChange: (Boolean) -> Unit) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .heightIn(min = 48.dp)
            .toggleable(value = checked, role = Role.Checkbox, onValueChange = onCheckedChange)
            .testTag("computer_devices_strict_refuse_browsers"),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        PixelCheckbox(checked = checked, onCheckedChange = null)
        Spacer(modifier = Modifier.width(8.dp))
        Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text(DeviceApprovalCopy.STRICT_REFUSE_BROWSERS, style = MaterialTheme.typography.bodyMedium)
            Text(
                text = if (browsersEnrolled) {
                    "${DeviceApprovalCopy.STRICT_REFUSE_BROWSERS_HINT} ${DeviceApprovalCopy.STRICT_BROWSERS_LOSE_ACCESS}"
                } else {
                    DeviceApprovalCopy.STRICT_REFUSE_BROWSERS_HINT
                },
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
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
private fun SettingSwitchRow(
    title: String,
    hint: String,
    checked: Boolean,
    enabled: Boolean,
    onCheckedChange: (Boolean) -> Unit,
    modifier: Modifier = Modifier,
) {
    Row(
        modifier = modifier
            .fillMaxWidth()
            .heightIn(min = 48.dp)
            .toggleable(value = checked, enabled = enabled, role = Role.Switch, onValueChange = onCheckedChange),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(modifier = Modifier.weight(1f)) {
            Text(title, style = MaterialTheme.typography.bodyMedium)
            Text(
                text = hint,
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
        strictMode = false,
    ),
)

@Preview(name = "Computer devices light", showBackground = true)
@Composable
private fun ComputerDevicesPreviewLight() {
    MobaideTheme(darkTheme = false) { PreviewSection(previewState) }
}

@Preview(name = "Computer devices dark", showBackground = true, backgroundColor = 0xFF121212)
@Composable
private fun ComputerDevicesPreviewDark() {
    MobaideTheme(darkTheme = true) {
        PreviewSection(
            previewState.copy(
                strictConfirm = StrictModeConfirm.Ready(
                    devices = listOf("Pixel 6", "Chrome on Mac"),
                    refuseBrowsers = true,
                    browsersEnrolled = true,
                ),
            ),
        )
    }
}

@Composable
private fun PreviewSection(state: ComputerDevicesUiState) {
    ComputerDevicesSection(
        state = state,
        onRetry = {},
        onAskRemove = {},
        onConfirmRemove = {},
        onDismissRemove = {},
        onAllowBrowsersChange = {},
        onApprove = {},
        onStrictModeChange = {},
        onStrictRefuseBrowsersChange = {},
        onConfirmStrictMode = {},
        onDismissStrictMode = {},
    )
}
