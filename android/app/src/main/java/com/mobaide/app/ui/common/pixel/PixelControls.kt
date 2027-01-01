package com.mobaide.app.ui.common.pixel

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsPressedAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.toggleable
import androidx.compose.material3.FloatingActionButton
import androidx.compose.material3.FloatingActionButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.SwitchColors
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.minimumInteractiveComponentSize
import androidx.compose.material3.ripple
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.RectangleShape
import androidx.compose.ui.graphics.compositeOver
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import com.mobaide.app.ui.theme.MobaideTheme
import com.mobaide.app.ui.theme.pixel

private const val DISABLED_ALPHA = 0.55f

/**
 * The web checkbox: an 18dp square, no checkmark glyph — checked is a solid
 * brand fill ringed in brand-2.
 */
@Composable
fun PixelCheckbox(
    checked: Boolean,
    onCheckedChange: ((Boolean) -> Unit)?,
    modifier: Modifier = Modifier,
    enabled: Boolean = true,
) {
    val fill =
        if (checked) MaterialTheme.pixel.brand
        else MaterialTheme.colorScheme.surfaceContainerHighest
    val ring = if (checked) MaterialTheme.pixel.brand2 else MaterialTheme.colorScheme.outline
    Box(
        modifier = modifier
            .minimumInteractiveComponentSize()
            .then(
                if (onCheckedChange != null) {
                    Modifier.toggleable(
                        value = checked,
                        interactionSource = remember { MutableInteractionSource() },
                        indication = ripple(bounded = false, radius = 20.dp),
                        enabled = enabled,
                        role = Role.Checkbox,
                        onValueChange = onCheckedChange,
                    )
                } else {
                    Modifier
                },
            ),
        contentAlignment = Alignment.Center,
    ) {
        Box(
            modifier = Modifier
                .size(18.dp)
                .alpha(if (enabled) 1f else DISABLED_ALPHA)
                .background(fill)
                .pixelFrame(ring),
        )
    }
}

/** The box of a [PixelCheckbox] or [PixelRadio] whose row is the touch target: as tall as the first line of its label. */
val PixelRowControlSize = 20.dp

/** A checkbox with its label and [hint], the whole row one target. */
@Composable
fun PixelCheckboxRow(
    label: String,
    checked: Boolean,
    onCheckedChange: (Boolean) -> Unit,
    modifier: Modifier = Modifier,
    hint: String? = null,
    enabled: Boolean = true,
) {
    Row(
        modifier = modifier
            .fillMaxWidth()
            .toggleable(value = checked, enabled = enabled, role = Role.Checkbox, onValueChange = onCheckedChange)
            .heightIn(min = 48.dp)
            .padding(vertical = 4.dp),
        horizontalArrangement = Arrangement.spacedBy(10.dp),
        verticalAlignment = if (hint == null) Alignment.CenterVertically else Alignment.Top,
    ) {
        PixelCheckbox(
            checked = checked,
            onCheckedChange = null,
            modifier = Modifier.size(PixelRowControlSize),
            enabled = enabled,
        )
        Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text(
                text = label,
                style = MaterialTheme.typography.bodyMedium,
                color = if (enabled) MaterialTheme.colorScheme.onSurface else MaterialTheme.colorScheme.onSurfaceVariant,
            )
            hint?.let {
                Text(
                    text = it,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
    }
}

/**
 * The web radio: a 16dp square — selected is a brand-2 ring, a surface gap,
 * and a brand core.
 */
@Composable
fun PixelRadio(
    selected: Boolean,
    onClick: (() -> Unit)?,
    modifier: Modifier = Modifier,
    enabled: Boolean = true,
) {
    val ring = if (selected) MaterialTheme.pixel.brand2 else MaterialTheme.colorScheme.outline
    Box(
        modifier = modifier
            .minimumInteractiveComponentSize()
            .then(
                if (onClick != null) {
                    Modifier.selectable(
                        selected = selected,
                        interactionSource = remember { MutableInteractionSource() },
                        indication = ripple(bounded = false, radius = 20.dp),
                        enabled = enabled,
                        role = Role.RadioButton,
                        onClick = onClick,
                    )
                } else {
                    Modifier
                },
            ),
        contentAlignment = Alignment.Center,
    ) {
        Box(
            modifier = Modifier
                .size(16.dp)
                .alpha(if (enabled) 1f else DISABLED_ALPHA)
                .background(MaterialTheme.colorScheme.surfaceContainerHighest)
                .pixelFrame(ring),
            contentAlignment = Alignment.Center,
        ) {
            if (selected) {
                Box(
                    modifier = Modifier
                        .size(6.dp)
                        .background(MaterialTheme.pixel.brand),
                )
            }
        }
    }
}

/**
 * One choice of a chat form or a card: the whole row toggles (a check box,
 * [multi]) or selects (a radio button), so the label is a tap target too.
 * [labelModifier] goes on the label only: semantics set there keep the row's
 * role and state.
 */
@Composable
fun PixelOptionRow(
    label: String,
    selected: Boolean,
    multi: Boolean,
    enabled: Boolean,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    description: String? = null,
    labelModifier: Modifier = Modifier,
) {
    val pick = if (multi) {
        Modifier.toggleable(value = selected, enabled = enabled, role = Role.Checkbox, onValueChange = { onClick() })
    } else {
        Modifier.selectable(selected = selected, enabled = enabled, role = Role.RadioButton, onClick = onClick)
    }
    Row(
        modifier = modifier
            .fillMaxWidth()
            .then(pick)
            .heightIn(min = 48.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        if (multi) {
            PixelCheckbox(checked = selected, onCheckedChange = null, enabled = enabled)
        } else {
            PixelRadio(selected = selected, onClick = null, enabled = enabled)
        }
        Column(modifier = Modifier.weight(1f)) {
            Text(
                text = label,
                style = MaterialTheme.typography.bodyMedium,
                color = if (enabled) Color.Unspecified else MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = labelModifier,
            )
            description?.takeIf { it.isNotBlank() }?.let {
                Text(text = it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
    }
}

/** Web has no switches; the M3 Switch stays, recolored into the system. */
@Composable
fun pixelSwitchColors(): SwitchColors {
    val surface = MaterialTheme.colorScheme.surface
    fun disabled(color: Color) = color.copy(alpha = DISABLED_ALPHA).compositeOver(surface)
    return SwitchDefaults.colors(
        checkedThumbColor = Color.White,
        checkedTrackColor = MaterialTheme.pixel.brand,
        checkedBorderColor = MaterialTheme.pixel.brand2,
        uncheckedThumbColor = MaterialTheme.colorScheme.outline,
        uncheckedTrackColor = MaterialTheme.colorScheme.surfaceContainerHighest,
        uncheckedBorderColor = MaterialTheme.colorScheme.outline,
        // The M3 default is grey, which reads as off.
        disabledCheckedThumbColor = disabled(Color.White),
        disabledCheckedTrackColor = disabled(MaterialTheme.pixel.brand),
        disabledCheckedBorderColor = disabled(MaterialTheme.pixel.brand2),
    )
}

/**
 * Drop-in for M3 [FloatingActionButton]: square brand plate with the hard
 * shadow + press travel (the web terminal's jump button).
 */
@Composable
fun PixelFab(
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    content: @Composable () -> Unit,
) {
    val source = remember { MutableInteractionSource() }
    val pressed by source.collectIsPressedAsState()
    FloatingActionButton(
        onClick = onClick,
        modifier = modifier
            .hardShadow(MaterialTheme.pixel.btnShadow, visible = !pressed)
            .pressTravel(pressed),
        shape = RectangleShape,
        containerColor = MaterialTheme.colorScheme.primaryContainer,
        contentColor = MaterialTheme.colorScheme.onPrimaryContainer,
        elevation = FloatingActionButtonDefaults.elevation(0.dp, 0.dp, 0.dp, 0.dp),
        interactionSource = source,
        content = content,
    )
}

/** Chip ring per the web grammar: rule = decorative, brand-2 = selected. */
@Composable
fun pixelChipBorder(selected: Boolean = false, tone: Color? = null): BorderStroke =
    BorderStroke(
        2.dp,
        tone ?: if (selected) MaterialTheme.pixel.brand2 else MaterialTheme.pixel.rule,
    )

@Preview(name = "Controls dark", showBackground = true, backgroundColor = 0xFF121212)
@Composable
private fun PixelControlsPreviewDark() {
    MobaideTheme(darkTheme = true) { PixelControlsPreviewContent() }
}

@Preview(name = "Controls light", showBackground = true, backgroundColor = 0xFFF4F4F4)
@Composable
private fun PixelControlsPreviewLight() {
    MobaideTheme(darkTheme = false) { PixelControlsPreviewContent() }
}

@Composable
private fun PixelControlsPreviewContent() {
    Column(modifier = Modifier.padding(8.dp)) {
        Row(
            horizontalArrangement = Arrangement.spacedBy(4.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            PixelCheckbox(checked = true, onCheckedChange = {})
            PixelCheckbox(checked = false, onCheckedChange = {})
            PixelRadio(selected = true, onClick = {})
            PixelRadio(selected = false, onClick = {})
            PixelFab(onClick = {}) { PixelStatusDot(Color.White) }
        }
        PixelCheckboxRow(label = "Keep MacBook awake", hint = "One line of hint.", checked = true, onCheckedChange = {})
    }
}

/** Web `.theme-seg`: square segments, selected = surface fill + brand-2 ring. */
@OptIn(androidx.compose.material3.ExperimentalMaterial3Api::class)
@Composable
fun pixelSegmentedButtonColors(): androidx.compose.material3.SegmentedButtonColors =
    androidx.compose.material3.SegmentedButtonDefaults.colors(
        activeContainerColor = MaterialTheme.colorScheme.surfaceContainerHighest,
        activeContentColor = MaterialTheme.colorScheme.primary,
        activeBorderColor = MaterialTheme.pixel.brand2,
        inactiveContainerColor = Color.Transparent,
        inactiveContentColor = MaterialTheme.colorScheme.onSurfaceVariant,
        inactiveBorderColor = MaterialTheme.colorScheme.outline,
        disabledActiveContainerColor = MaterialTheme.pixel.surface2,
        disabledActiveContentColor = MaterialTheme.pixel.gray,
        disabledActiveBorderColor = MaterialTheme.pixel.rule,
        disabledInactiveContainerColor = Color.Transparent,
        disabledInactiveContentColor = MaterialTheme.pixel.gray,
        disabledInactiveBorderColor = MaterialTheme.pixel.rule,
    )
