package com.mobaide.app.ui.chat

import android.content.res.Configuration
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ArrowDropDown
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.minimumInteractiveComponentSize
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import com.mobaide.app.data.chat.ChatAgentInfo
import com.mobaide.app.data.chat.ChatConfigOption
import com.mobaide.app.data.chat.ChatConfigValue
import com.mobaide.app.data.chat.ChatPlanLevel
import com.mobaide.app.data.chat.ChatPlanMeter
import com.mobaide.app.data.chat.ChatUsage
import com.mobaide.app.ui.common.CopyableCodeBlock
import com.mobaide.app.ui.common.pixel.PixelAlertDialog
import com.mobaide.app.ui.common.pixel.PixelBottomSheet
import com.mobaide.app.ui.common.pixel.PixelRadio
import com.mobaide.app.ui.common.pixel.PixelTextButton
import com.mobaide.app.ui.common.pixel.pixelFrame
import com.mobaide.app.ui.common.pixel.pixelSwitchColors
import com.mobaide.app.ui.theme.MobaideTheme
import com.mobaide.app.ui.theme.chromeCaps
import com.mobaide.app.ui.theme.pixel
import kotlinx.coroutines.delay

/** How often the plan limits are checked against their reset time. */
private const val PLAN_CLOCK_MS = 15_000L

/** The values of one select option, grouped by `group`, the current one marked. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ChatConfigPickerSheet(
    option: ChatConfigOption,
    onPick: (String) -> Unit,
    onDismiss: () -> Unit,
) {
    PixelBottomSheet(
        onDismissRequest = onDismiss,
        sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
    ) {
        Column(modifier = Modifier.padding(horizontal = 16.dp)) {
            Text(text = option.name, style = MaterialTheme.typography.titleMedium)
            option.description?.takeIf { it.isNotBlank() }?.let {
                Text(text = it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            Spacer(modifier = Modifier.height(8.dp))
            val groups = remember(option.options) { option.options.groupBy { it.group } }
            LazyColumn(
                modifier = Modifier.heightIn(max = 520.dp),
                contentPadding = PaddingValues(bottom = 24.dp),
            ) {
                groups.forEach { (group, values) ->
                    if (group != null) {
                        item(key = "group-$group") {
                            Text(
                                text = group.chromeCaps(),
                                style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.padding(top = 12.dp, bottom = 4.dp),
                            )
                        }
                    }
                    items(values, key = { "value-${it.value}" }) { value ->
                        ConfigValueRow(
                            value = value,
                            selected = value.value == option.selectValue,
                            onClick = { onPick(value.value) },
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun ConfigValueRow(value: ChatConfigValue, selected: Boolean, onClick: () -> Unit) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .selectable(selected = selected, role = Role.RadioButton, onClick = onClick)
            .heightIn(min = 52.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        PixelRadio(selected = selected, onClick = null)
        Column(modifier = Modifier.weight(1f)) {
            Text(
                text = value.name,
                style = MaterialTheme.typography.bodyMedium,
                fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Normal,
            )
            value.description?.takeIf { it.isNotBlank() }?.let {
                Text(text = it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
    }
}

/** Every setting the chips row does not show: selects as pickers, booleans as switches. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ChatSettingsSheet(
    options: List<ChatConfigOption>,
    enabled: Boolean,
    onSelect: (ChatConfigOption, String) -> Unit,
    onToggle: (ChatConfigOption, Boolean) -> Unit,
    onDismiss: () -> Unit,
) {
    PixelBottomSheet(
        onDismissRequest = onDismiss,
        sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
    ) {
        Column(
            modifier = Modifier
                .padding(horizontal = 16.dp)
                .padding(bottom = 24.dp)
                .verticalScroll(rememberScrollState()),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            Text(text = "Settings", style = MaterialTheme.typography.titleMedium)
            Spacer(modifier = Modifier.height(4.dp))
            options.forEach { option ->
                if (option.isBoolean) {
                    BooleanSettingRow(option, enabled, onToggle)
                } else {
                    SelectSettingRow(option, enabled, onSelect)
                }
            }
        }
    }
}

@Composable
private fun BooleanSettingRow(
    option: ChatConfigOption,
    enabled: Boolean,
    onToggle: (ChatConfigOption, Boolean) -> Unit,
) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .toggleable(
                value = option.boolValue,
                enabled = enabled,
                role = Role.Switch,
                onValueChange = { onToggle(option, it) },
            )
            .heightIn(min = 56.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(modifier = Modifier.weight(1f)) {
            Text(text = option.name, style = MaterialTheme.typography.bodyMedium)
            option.description?.takeIf { it.isNotBlank() }?.let {
                Text(text = it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
        Switch(checked = option.boolValue, onCheckedChange = null, enabled = enabled, colors = pixelSwitchColors())
    }
}

@Composable
private fun SelectSettingRow(
    option: ChatConfigOption,
    enabled: Boolean,
    onSelect: (ChatConfigOption, String) -> Unit,
) {
    var open by remember { mutableStateOf(false) }
    Box {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .clickable(enabled = enabled, role = Role.DropdownList) { open = true }
                .heightIn(min = 56.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(modifier = Modifier.weight(1f)) {
                Text(text = option.name, style = MaterialTheme.typography.bodyMedium)
                option.description?.takeIf { it.isNotBlank() }?.let {
                    Text(
                        text = it,
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
            Text(
                text = option.currentName().orEmpty(),
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.primary,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            Icon(Icons.Default.ArrowDropDown, contentDescription = null)
        }
        DropdownMenu(expanded = open, onDismissRequest = { open = false }) {
            option.options.forEach { value ->
                DropdownMenuItem(
                    text = {
                        Column {
                            Text(value.name)
                            value.description?.takeIf { it.isNotBlank() }?.let {
                                Text(
                                    text = it,
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            }
                        }
                    },
                    leadingIcon = { PixelRadio(selected = value.value == option.selectValue, onClick = null) },
                    onClick = {
                        open = false
                        onSelect(option, value.value)
                    },
                )
            }
        }
    }
}

@Composable
fun ChatSessionInfoDialog(
    agent: ChatAgentInfo?,
    cwd: String?,
    acpSessionId: String?,
    onDismiss: () -> Unit,
) {
    PixelAlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Session info") },
        text = {
            Column(
                modifier = Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                val agentLine = listOfNotNull(agent?.title ?: agent?.name, agent?.version).joinToString(" ")
                if (agentLine.isNotBlank()) CopyableCodeBlock(label = "Agent", code = agentLine, singleLine = false)
                if (!cwd.isNullOrBlank()) CopyableCodeBlock(label = "Folder", code = cwd, singleLine = false)
                if (!acpSessionId.isNullOrBlank()) CopyableCodeBlock(label = "Session ID", code = acpSessionId, singleLine = false)
                if (agentLine.isBlank() && cwd.isNullOrBlank() && acpSessionId.isNullOrBlank()) {
                    Text("The agent has not reported its details yet.")
                }
            }
        },
        confirmButton = { PixelTextButton(onClick = onDismiss) { Text("Close") } },
    )
}

/**
 * Context use as a small bar, with a chip under it while a plan limit is close;
 * tapping it shows the numbers, the cost and every plan limit in [planUsage].
 */
@Composable
fun ChatUsageIndicator(
    usage: ChatUsage?,
    modifier: Modifier = Modifier,
    planUsage: List<ChatPlanMeter> = emptyList(),
) {
    // A limit can reset while nothing else changes on the screen.
    val now by produceState(System.currentTimeMillis(), planUsage) {
        while (planUsage.isNotEmpty()) {
            value = System.currentTimeMillis()
            delay(PLAN_CLOCK_MS)
        }
    }
    val meters = currentPlanMeters(planUsage, now)
    val alert = planAlert(meters)
    if (usage == null && alert == null) return
    // After the return: a menu left open must not come back with the next usage.
    var open by remember { mutableStateOf(false) }
    val spoken = listOfNotNull(
        usage?.let { "Context used: ${usagePercent(it)} percent" },
        alert?.let { "${it.label}: ${it.percent} percent used" },
    ).joinToString(". ")
    Box(modifier = modifier) {
        Box(
            modifier = Modifier
                .minimumInteractiveComponentSize()
                .semantics { contentDescription = spoken }
                .clickable(role = Role.Button) { open = true },
            contentAlignment = Alignment.Center,
        ) {
            Column(
                verticalArrangement = Arrangement.spacedBy(3.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
                modifier = Modifier.clearAndSetSemantics { },
            ) {
                if (usage != null) {
                    val fraction = usageFraction(usage)
                    Row(
                        horizontalArrangement = Arrangement.spacedBy(4.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        UsageBar(
                            fraction = fraction.coerceAtLeast(0.04f),
                            tone = when {
                                fraction >= 0.95f -> MaterialTheme.pixel.danger
                                fraction >= 0.8f -> MaterialTheme.pixel.warning
                                else -> MaterialTheme.colorScheme.primary
                            },
                            modifier = Modifier.width(26.dp),
                        )
                        Text(text = "${usagePercent(usage)}%", style = MaterialTheme.typography.labelSmall)
                    }
                }
                if (alert != null) {
                    val tone = planTone(alert.level)
                    Text(
                        text = "${shortWindow(alert.windowMinutes)} ${alert.percent}%",
                        style = MaterialTheme.typography.labelSmall,
                        color = tone,
                        maxLines = 1,
                        softWrap = false,
                        modifier = Modifier
                            .pixelFrame(tone)
                            .padding(horizontal = 5.dp, vertical = 2.dp),
                    )
                }
            }
        }
        DropdownMenu(expanded = open, onDismissRequest = { open = false }) {
            Column(modifier = Modifier.padding(horizontal = 16.dp, vertical = 8.dp)) {
                if (usage != null) {
                    Text(text = formatUsage(usage), style = MaterialTheme.typography.bodyMedium)
                    usage.cost?.let {
                        Spacer(modifier = Modifier.height(4.dp))
                        Text(
                            text = formatCost(it),
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
                if (meters.isNotEmpty()) {
                    if (usage != null) Spacer(modifier = Modifier.height(12.dp))
                    PlanMeterRows(meters, now)
                }
            }
        }
    }
}

@Composable
private fun PlanMeterRows(meters: List<ChatPlanMeter>, nowMs: Long) {
    val context = LocalContext.current
    Column(
        modifier = Modifier.widthIn(min = 200.dp, max = 280.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Text(
            text = "Plan usage",
            style = MaterialTheme.typography.labelMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        meters.forEach { meter ->
            Column(
                modifier = Modifier.semantics(mergeDescendants = true) { },
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    Text(
                        text = meter.label,
                        style = MaterialTheme.typography.bodyMedium,
                        modifier = Modifier.weight(1f),
                    )
                    Text(text = "${meter.percent}% used", style = MaterialTheme.typography.bodyMedium)
                }
                UsageBar(
                    fraction = meter.percent / 100f,
                    tone = planTone(meter.level),
                    modifier = Modifier.fillMaxWidth(),
                )
                planResetText(meter, nowMs, context)?.let {
                    Text(
                        text = it,
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
        }
    }
}

@Composable
private fun UsageBar(fraction: Float, tone: Color, modifier: Modifier = Modifier) {
    Box(
        modifier = modifier
            .height(10.dp)
            .pixelFrame(MaterialTheme.colorScheme.outline, width = 2.dp)
            .padding(2.dp),
    ) {
        Box(
            modifier = Modifier
                .fillMaxHeight()
                .fillMaxWidth(fraction)
                .background(tone),
        )
    }
}

@Composable
private fun planTone(level: ChatPlanLevel): Color = when (level) {
    ChatPlanLevel.Ok -> MaterialTheme.colorScheme.primary
    ChatPlanLevel.Warning -> MaterialTheme.pixel.warning
    ChatPlanLevel.Danger -> MaterialTheme.pixel.danger
}

@Preview(name = "Usage light", showBackground = true)
@Preview(name = "Usage dark", showBackground = true, uiMode = Configuration.UI_MODE_NIGHT_YES)
@Composable
private fun ChatUsageIndicatorPreview() {
    MobaideTheme {
        Row(modifier = Modifier.padding(8.dp)) {
            ChatUsageIndicator(ChatUsage(53_000, 200_000, null))
            Spacer(modifier = Modifier.width(8.dp))
            ChatUsageIndicator(ChatUsage(170_000, 200_000, null))
            Spacer(modifier = Modifier.width(8.dp))
            ChatUsageIndicator(ChatUsage(195_000, 200_000, null))
            Spacer(modifier = Modifier.width(8.dp))
            ChatUsageIndicator(
                ChatUsage(53_000, 200_000, null),
                planUsage = listOf(ChatPlanMeter("5-hour limit", 91, 300, ChatPlanLevel.Warning, null)),
            )
        }
    }
}
