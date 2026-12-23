package com.mobaide.app.ui.chat.cards

import android.text.format.DateFormat
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.AccessTime
import androidx.compose.material.icons.outlined.CalendarToday
import androidx.compose.material.icons.outlined.Check
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material3.DatePicker
import androidx.compose.material3.DatePickerDefaults
import androidx.compose.material3.DatePickerDialog
import androidx.compose.material3.DisplayMode
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilterChipDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Slider
import androidx.compose.material3.SliderDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.TimeInput
import androidx.compose.material3.TimePicker
import androidx.compose.material3.TimePickerDefaults
import androidx.compose.material3.rememberDatePickerState
import androidx.compose.material3.rememberTimePickerState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.RectangleShape
import androidx.compose.ui.layout.LocalPinnableContainer
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.setProgress
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.unit.dp
import com.mobaide.app.data.chat.ChatCardBlock
import com.mobaide.app.data.chat.ChatCardFieldVariant
import com.mobaide.app.data.chat.ChatCardOption
import com.mobaide.app.data.chat.ChatCardText
import com.mobaide.app.data.chat.ChatCardValue
import com.mobaide.app.ui.common.keepsKeyboardOnTap
import com.mobaide.app.ui.common.pixel.PixelAlertDialog
import com.mobaide.app.ui.common.pixel.PixelOptionRow
import com.mobaide.app.ui.common.pixel.PixelTextButton
import com.mobaide.app.ui.common.pixel.PixelTextFieldDefaults
import com.mobaide.app.ui.common.pixel.pixelChipBorder
import com.mobaide.app.ui.common.pixel.pixelFrame
import com.mobaide.app.ui.sessions.panel.keepsEdgeSwipe
import com.mobaide.app.ui.theme.pixel
import java.time.Instant
import java.time.LocalDate
import java.time.LocalTime
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter
import java.time.format.FormatStyle
import kotlin.math.roundToInt

const val CHAT_CARD_SLIDER_TAG = "chat_card_slider"
const val CHAT_CARD_DATE_TIME_TAG = "chat_card_date_time"
const val CHAT_CARD_PICKER_OK_TAG = "chat_card_picker_ok"
const val CHAT_CARD_FILTER_TAG = "chat_card_filter"

/** A calendar or a clock face needs about this height; a shorter screen starts with typed input. */
private const val PICKER_MIN_SCREEN_DP = 560

/** The visible label above an input. The input itself carries the name. */
@Composable
private fun CardFieldLabel(text: String) {
    Text(
        text = text,
        style = MaterialTheme.typography.bodyMedium,
        fontWeight = FontWeight.SemiBold,
        modifier = Modifier.clearAndSetSemantics {},
    )
}

/** A label with its figure at the end of the line; the control below it says both to TalkBack. */
@Composable
internal fun CardFigureLabel(label: String, figure: String, modifier: Modifier = Modifier) {
    Row(
        modifier = modifier.fillMaxWidth().clearAndSetSemantics {},
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text(
            text = label,
            style = MaterialTheme.typography.bodyMedium,
            fontWeight = FontWeight.SemiBold,
            modifier = Modifier.weight(1f),
        )
        Text(text = figure, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Bold)
    }
}

@Composable
internal fun CardTextField(block: ChatCardBlock.TextField, scope: CardScope, modifier: Modifier = Modifier) {
    // Typing lands here first: a hoisted value that comes back a frame later would lose keys.
    var field by remember(scope.itemId, block.path) {
        mutableStateOf(TextFieldValue((scope.value(block.path) as? ChatCardValue.Text)?.text.orEmpty()))
    }
    val name = spokenName(block.accessibility, block.label)
    val long = block.variant == ChatCardFieldVariant.LongText
    // The label above the field, as in the chat's forms: an agent's label can take more than one line.
    Column(modifier = modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        CardFieldLabel(block.label)
        OutlinedTextField(
            value = field,
            onValueChange = { next ->
                val old = field.text
                val caret = next.selection.end
                // Also inside a composition: keyboards compose every plain word, which would else show and then vanish.
                val excess = ChatCardText.excess(old, next.text, caret, block.limit)
                field = if (excess == null) {
                    next
                } else {
                    TextFieldValue(next.text.removeRange(excess), TextRange(caret - excess.count { it < caret }))
                }
                if (field.text != old) scope.set(block.path, ChatCardValue.Text(field.text))
            },
            enabled = !scope.locked,
            singleLine = !long,
            minLines = if (long) 3 else 1,
            maxLines = if (long) 10 else 1,
            placeholder = block.placeholder?.let { { Text(it) } },
            colors = PixelTextFieldDefaults.colors(),
            keyboardOptions = when (block.variant) {
                ChatCardFieldVariant.LongText -> KeyboardOptions.Default
                ChatCardFieldVariant.Number -> KeyboardOptions(keyboardType = KeyboardType.Decimal, imeAction = ImeAction.Done)
                ChatCardFieldVariant.ShortText -> KeyboardOptions(imeAction = ImeAction.Done)
            },
            modifier = Modifier
                .fillMaxWidth()
                .then(if (scope.locked) Modifier else Modifier.keepsKeyboardOnTap())
                .semantics { contentDescription = name },
        )
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun CardChoices(block: ChatCardBlock.ChoicePicker, scope: CardScope, modifier: Modifier = Modifier) {
    val chosen = (scope.value(block.path) as? ChatCardValue.Choices)?.values.orEmpty()
    var filter by rememberSaveable(scope.itemId, block.path) { mutableStateOf("") }
    val options = block.optionsMatching(filter)
    // The timeline holds its place from the bottom: a card that shrinks under
    // the filter would move the field, and what the user types, off the screen.
    var allOptionsHeight by remember(scope.itemId, block.path) { mutableIntStateOf(0) }
    val optionsHeight = if (filter.isBlank()) 0.dp else with(LocalDensity.current) { allOptionsHeight.toDp() }
    fun pick(option: ChatCardOption) {
        val next = when {
            !block.multiple -> listOf(option.value)
            option.value in chosen -> chosen - option.value
            else -> chosen + option.value
        }
        scope.set(block.path, ChatCardValue.Choices(next))
    }
    Column(modifier = modifier.fillMaxWidth()) {
        Text(
            text = block.label,
            style = MaterialTheme.typography.bodyMedium,
            fontWeight = FontWeight.SemiBold,
            modifier = Modifier
                .padding(bottom = 2.dp)
                .spoken(block.accessibility, block.label),
        )
        if (block.filterable) {
            OutlinedTextField(
                value = filter,
                onValueChange = { filter = it },
                singleLine = true,
                placeholder = { Text("Search") },
                colors = PixelTextFieldDefaults.colors(),
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done),
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(vertical = 4.dp)
                    .keepsKeyboardOnTap()
                    .testTag(CHAT_CARD_FILTER_TAG)
                    .semantics { contentDescription = "Search in ${block.label}" },
            )
        }
        Box(
            modifier = Modifier
                .heightIn(min = optionsHeight)
                .onSizeChanged { if (filter.isBlank()) allOptionsHeight = it.height },
        ) {
            when {
                options.isEmpty() -> Text(
                    text = "No option matches.",
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier
                        .padding(vertical = 12.dp)
                        .semantics { liveRegion = LiveRegionMode.Polite },
                )
                block.chips -> FlowRow(
                    modifier = Modifier.selectableGroup(),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    options.forEach { option ->
                        CardChip(
                            label = option.label,
                            selected = option.value in chosen,
                            multi = block.multiple,
                            enabled = !scope.locked,
                            onClick = { pick(option) },
                        )
                    }
                }
                else -> Column(modifier = Modifier.selectableGroup()) {
                    options.forEach { option ->
                        PixelOptionRow(
                            label = option.label,
                            selected = option.value in chosen,
                            multi = block.multiple,
                            enabled = !scope.locked,
                            onClick = { pick(option) },
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun CardChip(
    label: String,
    selected: Boolean,
    multi: Boolean,
    enabled: Boolean,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    FilterChip(
        selected = selected,
        onClick = onClick,
        label = { Text(text = label, style = MaterialTheme.typography.bodyMedium, modifier = Modifier.padding(vertical = 6.dp)) },
        enabled = enabled,
        // The border and the fill alone tell too little on the dark plate.
        leadingIcon = if (selected) {
            { Icon(Icons.Outlined.Check, contentDescription = null, modifier = Modifier.size(FilterChipDefaults.IconSize)) }
        } else {
            null
        },
        border = pixelChipBorder(selected = selected),
        modifier = modifier.semantics { role = if (multi) Role.Checkbox else Role.RadioButton },
    )
}

@Composable
internal fun CardSlider(block: ChatCardBlock.Slider, scope: CardScope, modifier: Modifier = Modifier) {
    val value = block.stop((scope.value(block.path) as? ChatCardValue.Number)?.number)
    // It moves over the numbers of the stops: a Float cannot hold every value of a wide range.
    val stop = ((value - block.min) / block.step).toFloat()
    fun moveTo(stop: Int) = scope.set(block.path, ChatCardValue.Number(block.min + stop * block.step))
    val name = spokenName(block.accessibility, block.label)
    Column(modifier = modifier.fillMaxWidth()) {
        CardFigureLabel(label = block.label, figure = value.toString())
        Slider(
            value = stop,
            onValueChange = { moveTo(it.roundToInt()) },
            valueRange = 0f..block.steps.toFloat(),
            // Compose counts only the stops between the two ends.
            steps = block.steps - 1,
            enabled = !scope.locked,
            colors = SliderDefaults.colors(
                thumbColor = MaterialTheme.colorScheme.primary,
                activeTrackColor = MaterialTheme.colorScheme.primary,
                inactiveTrackColor = MaterialTheme.colorScheme.outline,
                activeTickColor = Color.Transparent,
                inactiveTickColor = Color.Transparent,
                disabledActiveTickColor = Color.Transparent,
                disabledInactiveTickColor = Color.Transparent,
            ),
            modifier = Modifier
                .fillMaxWidth()
                // At its low end the thumb is in the reach of the drawer's edge swipe, and
                // without the padding also of the system's Back swipe.
                .then(if (scope.locked) Modifier else Modifier.keepsEdgeSwipe())
                .padding(horizontal = 12.dp)
                .testTag(CHAT_CARD_SLIDER_TAG)
                .semantics {
                    contentDescription = name
                    // The default is a share of the range in percent.
                    stateDescription = value.toString()
                    // Without a stop between the ends Compose takes the slider for a continuous
                    // one, and TalkBack moves it by a part that rounds back to the same end.
                    if (block.steps == 1 && !scope.locked) {
                        setProgress { target ->
                            if (target == stop) return@setProgress false
                            moveTo(if (target > stop) 1 else 0)
                            true
                        }
                    }
                },
        )
    }
}

private enum class PickerStep { Date, Time }

/** Shows the picked date and time; a tap opens the date picker, then the time picker. Cancel keeps the value. */
@Composable
internal fun CardDateTime(block: ChatCardBlock.DateTimeInput, scope: CardScope, modifier: Modifier = Modifier) {
    val value = (scope.value(block.path) as? ChatCardValue.Text)?.text?.let(block::valid)
    val date = value?.takeIf { block.hasDate }?.let { LocalDate.parse(it.substringBefore('T')) }
    val time = value?.takeIf { block.hasTime }?.let { LocalTime.parse(it.substringAfter('T')) }
    // Not saveable: after a rotation the picker would come back only once the user scrolls to this row.
    var step by remember(scope.itemId, block.path) { mutableStateOf<PickerStep?>(null) }
    var pickedDate by remember(scope.itemId, block.path) { mutableStateOf("") }
    val is24Hour = DateFormat.is24HourFormat(LocalContext.current)
    val name = spokenName(block.accessibility, block.label)
    val shown = when {
        value != null -> listOfNotNull(
            date?.format(DateTimeFormatter.ofLocalizedDate(FormatStyle.MEDIUM)),
            time?.format(DateTimeFormatter.ofPattern(if (is24Hour) "HH:mm" else "h:mm a")),
        ).joinToString(", ")
        block.hasDate && block.hasTime -> "Choose a date and time"
        block.hasDate -> "Choose a date"
        else -> "Choose a time"
    }
    val content = if (value == null || scope.locked) MaterialTheme.colorScheme.onSurfaceVariant else MaterialTheme.colorScheme.onSurface

    Column(modifier = modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        CardFieldLabel(block.label)
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .background(MaterialTheme.colorScheme.surfaceContainerHighest)
                .pixelFrame(if (scope.locked) MaterialTheme.pixel.rule else MaterialTheme.colorScheme.outline),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Row(
                modifier = Modifier
                    .weight(1f)
                    .testTag(CHAT_CARD_DATE_TIME_TAG)
                    .clickable(enabled = !scope.locked, role = Role.Button) {
                        step = if (block.hasDate) PickerStep.Date else PickerStep.Time
                    }
                    .semantics {
                        contentDescription = name
                        stateDescription = shown
                    }
                    .heightIn(min = 52.dp)
                    .padding(horizontal = 14.dp, vertical = 8.dp),
                horizontalArrangement = Arrangement.spacedBy(10.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Icon(
                    imageVector = if (block.hasDate) Icons.Outlined.CalendarToday else Icons.Outlined.AccessTime,
                    contentDescription = null,
                    tint = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.size(20.dp),
                )
                Text(
                    text = shown,
                    style = MaterialTheme.typography.bodyLarge,
                    color = content,
                    modifier = Modifier.clearAndSetSemantics {},
                )
            }
            if (value != null) {
                IconButton(onClick = { scope.set(block.path, ChatCardValue.Text("")) }, enabled = !scope.locked) {
                    Icon(
                        imageVector = Icons.Outlined.Close,
                        contentDescription = "Clear ${block.accessibility?.label ?: block.label}",
                        modifier = Modifier.size(20.dp),
                    )
                }
            }
        }
    }

    if (step == null) return
    // The picker lives in this row of a lazy list: an answer that pushes the row away would close it.
    val pinnable = LocalPinnableContainer.current
    DisposableEffect(pinnable) {
        val pin = pinnable?.pin()
        onDispose { pin?.release() }
    }
    if (scope.locked) {
        LaunchedEffect(Unit) { step = null }
        return
    }
    when (step) {
        PickerStep.Date -> CardDateDialog(
            title = block.label,
            start = date ?: LocalDate.now(),
            confirm = if (block.hasTime) "Next" else "OK",
            onPick = { picked ->
                if (block.hasTime) {
                    pickedDate = picked.toString()
                    step = PickerStep.Time
                } else {
                    scope.set(block.path, ChatCardValue.Text(picked.toString()))
                    step = null
                }
            },
            onDismiss = { step = null },
        )
        PickerStep.Time -> CardTimeDialog(
            title = block.label,
            start = time ?: LocalTime.now(),
            is24Hour = is24Hour,
            onPick = { picked ->
                // Without seconds a LocalTime prints as HH:mm.
                scope.set(block.path, ChatCardValue.Text(if (block.hasDate) "${pickedDate}T$picked" else "$picked"))
                step = null
            },
            onDismiss = { step = null },
        )
        null -> Unit
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun CardDateDialog(
    title: String,
    start: LocalDate,
    confirm: String,
    onPick: (LocalDate) -> Unit,
    onDismiss: () -> Unit,
) {
    val years = DatePickerDefaults.YearRange
    val state = rememberDatePickerState(
        // The picker counts in UTC days, whatever the zone of the device.
        initialSelectedDateMillis = start.atStartOfDay(ZoneOffset.UTC).toInstant().toEpochMilli(),
        // A start value outside the range would throw.
        yearRange = minOf(years.first, start.year)..maxOf(years.last, start.year),
        initialDisplayMode = if (shortScreen()) DisplayMode.Input else DisplayMode.Picker,
    )
    val picked = state.selectedDateMillis?.let { Instant.ofEpochMilli(it).atZone(ZoneOffset.UTC).toLocalDate() }
    val colors = DatePickerDefaults.colors(containerColor = MaterialTheme.colorScheme.surfaceContainerHigh)
    DatePickerDialog(
        onDismissRequest = onDismiss,
        confirmButton = {
            PixelTextButton(
                onClick = { picked?.let(onPick) },
                enabled = picked != null,
                modifier = Modifier.testTag(CHAT_CARD_PICKER_OK_TAG),
            ) { Text(confirm) }
        },
        modifier = Modifier.pixelFrame(MaterialTheme.pixel.surface2),
        dismissButton = { PixelTextButton(onClick = onDismiss) { Text("Cancel") } },
        shape = RectangleShape,
        colors = colors,
    ) {
        DatePicker(
            state = state,
            title = {
                Text(
                    text = title,
                    style = MaterialTheme.typography.titleSmall,
                    modifier = Modifier.padding(start = 24.dp, end = 12.dp, top = 16.dp),
                )
            },
            colors = colors,
        )
    }
}

/** Material 3 has a time picker but no dialog for it. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun CardTimeDialog(
    title: String,
    start: LocalTime,
    is24Hour: Boolean,
    onPick: (LocalTime) -> Unit,
    onDismiss: () -> Unit,
) {
    val typed = shortScreen()
    val state = rememberTimePickerState(
        initialHour = start.hour,
        initialMinute = start.minute,
        // TimeInput of Material 3 1.3 turns PM into AM when the user types an hour.
        is24Hour = is24Hour || typed,
    )
    PixelAlertDialog(
        onDismissRequest = onDismiss,
        confirmButton = {
            PixelTextButton(
                onClick = { onPick(LocalTime.of(state.hour, state.minute)) },
                modifier = Modifier.testTag(CHAT_CARD_PICKER_OK_TAG),
            ) { Text("OK") }
        },
        dismissButton = { PixelTextButton(onClick = onDismiss) { Text("Cancel") } },
        title = { Text(text = title, style = MaterialTheme.typography.titleSmall) },
        text = {
            Column(modifier = Modifier.fillMaxWidth(), horizontalAlignment = Alignment.CenterHorizontally) {
                // The default fill of the chosen half of the day is lost on the dark plate.
                val colors = TimePickerDefaults.colors(
                    periodSelectorSelectedContainerColor = MaterialTheme.colorScheme.primaryContainer,
                    periodSelectorSelectedContentColor = MaterialTheme.colorScheme.onPrimaryContainer,
                )
                if (typed) TimeInput(state = state, colors = colors) else TimePicker(state = state, colors = colors)
            }
        },
    )
}

@Composable
private fun shortScreen(): Boolean = LocalConfiguration.current.screenHeightDp < PICKER_MIN_SCREEN_DP
