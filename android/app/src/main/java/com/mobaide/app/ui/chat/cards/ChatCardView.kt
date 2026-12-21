package com.mobaide.app.ui.chat.cards

import android.content.res.Configuration
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.ArrowForward
import androidx.compose.material.icons.automirrored.outlined.HelpOutline
import androidx.compose.material.icons.filled.ContentCopy
import androidx.compose.material.icons.outlined.Add
import androidx.compose.material.icons.outlined.AttachFile
import androidx.compose.material.icons.outlined.Check
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material.icons.outlined.Delete
import androidx.compose.material.icons.outlined.Download
import androidx.compose.material.icons.outlined.Edit
import androidx.compose.material.icons.outlined.ErrorOutline
import androidx.compose.material.icons.outlined.Folder
import androidx.compose.material.icons.outlined.Info
import androidx.compose.material.icons.outlined.Lock
import androidx.compose.material.icons.outlined.PlayArrow
import androidx.compose.material.icons.outlined.Refresh
import androidx.compose.material.icons.outlined.Search
import androidx.compose.material.icons.outlined.Settings
import androidx.compose.material.icons.outlined.StarOutline
import androidx.compose.material.icons.outlined.Stop
import androidx.compose.material.icons.outlined.WarningAmber
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.Immutable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.mobaide.app.data.chat.ChatCard
import com.mobaide.app.data.chat.ChatCardAccessibility
import com.mobaide.app.data.chat.ChatCardBlock
import com.mobaide.app.data.chat.ChatCardNode
import com.mobaide.app.data.chat.ChatCardTone
import com.mobaide.app.data.chat.ChatCardValue
import com.mobaide.app.data.chat.ChatCardViewState
import com.mobaide.app.ui.chat.copyWithFeedback
import com.mobaide.app.ui.chat.markdown.MarkdownText
import com.mobaide.app.ui.common.keepsKeyboardOnTap
import com.mobaide.app.ui.common.pixel.PixelButton
import com.mobaide.app.ui.common.pixel.PixelOptionRow
import com.mobaide.app.ui.common.pixel.PixelTextButton
import com.mobaide.app.ui.common.pixel.PixelTextFieldDefaults
import com.mobaide.app.ui.common.pixel.hardShadow
import com.mobaide.app.ui.common.pixel.pixelFrame
import com.mobaide.app.ui.theme.MobaideTheme
import com.mobaide.app.ui.theme.pixel
import kotlinx.serialization.json.Json

const val CHAT_CARD_TAG = "chat_card"
const val CHAT_CARD_TEXT_TOGGLE_TAG = "chat_card_text_toggle"
const val CHAT_CARD_COPY_TAG = "chat_card_copy"

/** What a card hands back to its screen, each with the id of the card's item. */
@Immutable
class ChatCardActions(
    val onValue: (itemId: String, path: String, value: ChatCardValue) -> Unit,
    val onShowText: (itemId: String, show: Boolean) -> Unit,
    val onPress: (itemId: String, buttonId: String) -> Unit,
)

/**
 * A rich-answer card on a chat tool item (PROTOCOL.md "Rich answers"). Its
 * inputs stay in this app until a Button is tapped; the tap sends one normal
 * message, and the card then takes no more taps in this view. Text only: no
 * link opens and no image loads. Card text uses the normal fonts.
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun ChatRichCard(
    itemId: String,
    card: ChatCard,
    /** The card's text version: the item's text parts. */
    text: String,
    state: ChatCardViewState,
    /** The chat can send now. */
    enabled: Boolean,
    actions: ChatCardActions,
    modifier: Modifier = Modifier,
) {
    Column(
        modifier = modifier
            .fillMaxWidth()
            .testTag(CHAT_CARD_TAG)
            .padding(end = 4.dp, bottom = 4.dp)
            .hardShadow(MaterialTheme.pixel.btnShadow)
            .background(MaterialTheme.colorScheme.surfaceContainerLow)
            .pixelFrame(MaterialTheme.pixel.brand2)
            .padding(start = 14.dp, end = 6.dp, bottom = 14.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        // A title too long for the toggle beside it takes the line, and the toggle goes below.
        FlowRow(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            Text(
                text = card.title,
                style = MaterialTheme.typography.titleSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier
                    .align(Alignment.CenterVertically)
                    .padding(vertical = 8.dp)
                    .semantics { heading() },
            )
            PixelTextButton(
                onClick = { actions.onShowText(itemId, !state.showsText) },
                modifier = Modifier
                    .align(Alignment.CenterVertically)
                    .testTag(CHAT_CARD_TEXT_TOGGLE_TAG),
            ) {
                Text(
                    text = if (state.showsText) "Show card" else "Show as text",
                    style = MaterialTheme.typography.bodyMedium,
                    fontWeight = FontWeight.SemiBold,
                )
            }
        }
        Column(modifier = Modifier.padding(end = 8.dp)) {
            if (state.showsText) {
                CardTextVersion(text)
            } else {
                CardBlockView(
                    node = card.root,
                    scope = CardScope(itemId, card, state, locked = state.sent || !enabled, actions),
                )
            }
        }
    }
}

/** What every block of one card shares. */
private class CardScope(
    val itemId: String,
    val card: ChatCard,
    val state: ChatCardViewState,
    val locked: Boolean,
    val actions: ChatCardActions,
) {
    fun value(path: String): ChatCardValue? = state.values[path] ?: card.startValue(path)

    fun set(path: String, value: ChatCardValue) = actions.onValue(itemId, path, value)

    fun press(buttonId: String) = actions.onPress(itemId, buttonId)
}

@Composable
private fun CardTextVersion(text: String) {
    if (text.isBlank()) {
        Text(
            text = "No text version.",
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        return
    }
    val context = LocalContext.current
    val haptic = LocalHapticFeedback.current
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        SelectionContainer {
            MarkdownText(text = text, style = MaterialTheme.typography.bodyMedium, links = false)
        }
        PixelTextButton(
            onClick = { copyWithFeedback(context, haptic, "Card", text) },
            modifier = Modifier.testTag(CHAT_CARD_COPY_TAG),
        ) {
            Icon(Icons.Filled.ContentCopy, contentDescription = null, modifier = Modifier.size(16.dp))
            Spacer(modifier = Modifier.width(6.dp))
            Text(
                text = "Copy",
                style = MaterialTheme.typography.bodyMedium,
                fontWeight = FontWeight.SemiBold,
                modifier = Modifier.clearAndSetSemantics { contentDescription = "Copy the text version" },
            )
        }
    }
}

/** One block and the blocks under it; [modifier] goes on the block's own outer layout. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun CardBlockView(node: ChatCardNode, scope: CardScope, modifier: Modifier = Modifier) {
    val pixel = MaterialTheme.pixel
    when (val block = node.block) {
        is ChatCardBlock.Column -> Column(
            modifier = modifier.fillMaxWidth().cardGroup(block.accessibility),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            node.children.forEach { CardBlockView(it, scope) }
        }
        is ChatCardBlock.Row -> FlowRow(
            modifier = modifier.cardGroup(block.accessibility),
            horizontalArrangement = Arrangement.spacedBy(10.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            node.children.forEach { CardBlockView(it, scope, Modifier.align(Alignment.CenterVertically)) }
        }
        is ChatCardBlock.ListBlock -> Column(
            modifier = modifier.fillMaxWidth().cardGroup(block.accessibility),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            node.children.forEach { child ->
                Row {
                    Text(
                        text = "•",
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier
                            .alignByBaseline()
                            .padding(end = 8.dp)
                            .clearAndSetSemantics {},
                    )
                    CardBlockView(child, scope, Modifier.weight(1f).alignByBaseline())
                }
            }
        }
        is ChatCardBlock.Card -> Column(
            modifier = modifier
                .fillMaxWidth()
                .background(MaterialTheme.colorScheme.surfaceContainerHighest)
                .pixelFrame(pixel.surface2)
                .padding(horizontal = 12.dp, vertical = 10.dp)
                .cardGroup(block.accessibility),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            node.children.forEach { CardBlockView(it, scope) }
        }
        is ChatCardBlock.Divider -> Box(
            modifier = modifier
                .fillMaxWidth()
                .padding(vertical = 2.dp)
                .height(2.dp)
                .background(MaterialTheme.colorScheme.outlineVariant)
                .clearAndSetSemantics {},
        )
        is ChatCardBlock.Heading -> Text(
            text = block.text,
            style = headingStyle(block.level),
            color = MaterialTheme.colorScheme.primary,
            modifier = modifier
                .semantics { heading() }
                .spoken(block.accessibility, block.text, heading = true),
        )
        is ChatCardBlock.Text -> MarkdownText(
            text = block.text,
            style = if (block.caption) MaterialTheme.typography.bodySmall else MaterialTheme.typography.bodyMedium,
            color = if (block.caption) MaterialTheme.colorScheme.onSurfaceVariant else MaterialTheme.colorScheme.onSurface,
            links = false,
            modifier = modifier.spoken(block.accessibility, block.text),
        )
        is ChatCardBlock.Stat -> Column(
            modifier = modifier
                .widthIn(min = 104.dp)
                .background(MaterialTheme.colorScheme.surfaceContainerHighest)
                .pixelFrame(toneRing(block.tone))
                .padding(horizontal = 12.dp, vertical = 8.dp)
                .semantics(mergeDescendants = true) {}
                .spoken(block.accessibility, "${block.text} ${block.label}"),
            verticalArrangement = Arrangement.spacedBy(2.dp),
        ) {
            Text(
                text = block.text,
                style = MaterialTheme.typography.bodyLarge.copy(fontSize = 22.sp, lineHeight = 28.sp),
                fontWeight = FontWeight.Bold,
                color = toneText(block.tone),
            )
            Text(
                text = block.label,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        is ChatCardBlock.Tag -> Text(
            text = block.text,
            style = MaterialTheme.typography.bodySmall,
            fontWeight = FontWeight.SemiBold,
            color = toneText(block.tone),
            modifier = modifier
                .pixelFrame(toneRing(block.tone))
                .padding(horizontal = 9.dp, vertical = 3.dp)
                .spoken(block.accessibility, block.text),
        )
        is ChatCardBlock.Icon -> cardIcon(block.name)?.let { icon ->
            val label = block.accessibility?.label
            Icon(
                imageVector = icon,
                contentDescription = null,
                tint = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = modifier
                    .size(20.dp)
                    // An icon with no label is decoration and says nothing.
                    .then(if (label == null) Modifier.clearAndSetSemantics {} else Modifier.spoken(block.accessibility, label)),
            )
        }
        is ChatCardBlock.Button -> PixelButton(
            onClick = { scope.press(block.id) },
            enabled = !scope.locked,
            modifier = modifier,
        ) {
            Text(text = block.label, modifier = Modifier.spoken(block.accessibility, block.label))
        }
        is ChatCardBlock.CheckBox -> {
            val checked = scope.value(block.path) == ChatCardValue.Flag(true)
            PixelOptionRow(
                label = block.label,
                selected = checked,
                multi = true,
                enabled = !scope.locked,
                onClick = { scope.set(block.path, ChatCardValue.Flag(!checked)) },
                modifier = modifier,
                labelModifier = Modifier.spoken(block.accessibility, block.label),
            )
        }
        is ChatCardBlock.TextField -> CardTextField(block, scope, modifier)
        is ChatCardBlock.ChoicePicker -> CardChoices(block, scope, modifier)
    }
}

@Composable
private fun CardTextField(block: ChatCardBlock.TextField, scope: CardScope, modifier: Modifier) {
    // Typing lands here first: a hoisted value that comes back a frame later would lose keys.
    var text by remember(scope.itemId, block.path) {
        mutableStateOf((scope.value(block.path) as? ChatCardValue.Text)?.text.orEmpty())
    }
    val name = block.accessibility?.let { spokenText(it, block.label) } ?: block.label
    // The label above the field, as in the chat's forms: an agent's label can take more than one line.
    Column(modifier = modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Text(
            text = block.label,
            style = MaterialTheme.typography.bodyMedium,
            fontWeight = FontWeight.SemiBold,
            modifier = Modifier.clearAndSetSemantics {},
        )
        OutlinedTextField(
            value = text,
            onValueChange = {
                text = it
                scope.set(block.path, ChatCardValue.Text(it))
            },
            enabled = !scope.locked,
            singleLine = true,
            colors = PixelTextFieldDefaults.colors(),
            keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done),
            modifier = Modifier
                .fillMaxWidth()
                .then(if (scope.locked) Modifier else Modifier.keepsKeyboardOnTap())
                .semantics { contentDescription = name },
        )
    }
}

@Composable
private fun CardChoices(block: ChatCardBlock.ChoicePicker, scope: CardScope, modifier: Modifier) {
    val chosen = (scope.value(block.path) as? ChatCardValue.Choices)?.values.orEmpty()
    Column(modifier = modifier.fillMaxWidth().selectableGroup()) {
        Text(
            text = block.label,
            style = MaterialTheme.typography.bodyMedium,
            fontWeight = FontWeight.SemiBold,
            modifier = Modifier
                .padding(bottom = 2.dp)
                .spoken(block.accessibility, block.label),
        )
        block.options.forEach { option ->
            val selected = option.value in chosen
            PixelOptionRow(
                label = option.label,
                selected = selected,
                multi = block.multiple,
                enabled = !scope.locked,
                onClick = {
                    val next = when {
                        !block.multiple -> listOf(option.value)
                        selected -> chosen - option.value
                        else -> chosen + option.value
                    }
                    scope.set(block.path, ChatCardValue.Choices(next))
                },
            )
        }
    }
}

/**
 * An @accessibility label replaces the visible text for TalkBack, and a
 * description follows it; [visible] is what TalkBack reads without a label.
 */
private fun Modifier.spoken(spoken: ChatCardAccessibility?, visible: String, heading: Boolean = false): Modifier =
    if (spoken == null) {
        this
    } else {
        clearAndSetSemantics {
            contentDescription = spokenText(spoken, visible)
            if (heading) heading()
        }
    }

/** A container with an @accessibility label is a named group; its blocks still read one by one. */
private fun Modifier.cardGroup(spoken: ChatCardAccessibility?): Modifier {
    val label = spoken?.label ?: return this
    return semantics { contentDescription = listOfNotNull(label, spoken.description).joinToString(". ") }
}

private fun spokenText(spoken: ChatCardAccessibility, visible: String): String =
    listOfNotNull(spoken.label ?: visible, spoken.description).joinToString(". ")

/** Below the chat's own headings, in the normal font. */
@Composable
private fun headingStyle(level: Int): TextStyle = when (level) {
    1 -> MaterialTheme.typography.titleMedium.copy(fontSize = 18.sp, lineHeight = 24.sp)
    2 -> MaterialTheme.typography.titleMedium
    else -> MaterialTheme.typography.titleSmall
}

@Composable
private fun toneText(tone: ChatCardTone): Color = when (tone) {
    ChatCardTone.Neutral -> MaterialTheme.colorScheme.onSurface
    ChatCardTone.Ok -> MaterialTheme.pixel.ok
    ChatCardTone.Warn -> MaterialTheme.pixel.warning
    ChatCardTone.Bad -> MaterialTheme.pixel.danger
}

@Composable
private fun toneRing(tone: ChatCardTone): Color = when (tone) {
    ChatCardTone.Neutral -> MaterialTheme.pixel.gray
    ChatCardTone.Ok -> MaterialTheme.pixel.ok
    ChatCardTone.Warn -> MaterialTheme.pixel.warning
    ChatCardTone.Bad -> MaterialTheme.pixel.danger
}

/** The fixed icon set of the card catalog. A name with no icon draws nothing. */
private fun cardIcon(name: String): ImageVector? = when (name) {
    "add" -> Icons.Outlined.Add
    "arrowForward" -> Icons.AutoMirrored.Outlined.ArrowForward
    "attachFile" -> Icons.Outlined.AttachFile
    "check" -> Icons.Outlined.Check
    "close" -> Icons.Outlined.Close
    "delete" -> Icons.Outlined.Delete
    "download" -> Icons.Outlined.Download
    "edit" -> Icons.Outlined.Edit
    "error" -> Icons.Outlined.ErrorOutline
    "folder" -> Icons.Outlined.Folder
    "help" -> Icons.AutoMirrored.Outlined.HelpOutline
    "info" -> Icons.Outlined.Info
    "lock" -> Icons.Outlined.Lock
    "play" -> Icons.Outlined.PlayArrow
    "refresh" -> Icons.Outlined.Refresh
    "search" -> Icons.Outlined.Search
    "settings" -> Icons.Outlined.Settings
    "star" -> Icons.Outlined.StarOutline
    "stop" -> Icons.Outlined.Stop
    "warning" -> Icons.Outlined.WarningAmber
    else -> null
}

private const val PREVIEW_CARD = """{
  "version": "1.0",
  "catalogId": "mobaide.com:cards.v1",
  "title": "Release check",
  "components": [
    {"id": "root", "component": "Column", "children": ["head", "summary", "stats", "box", "rule", "fails", "next", "notify", "note", "go"]},
    {"id": "head", "component": "Heading", "text": "Release check", "level": 1},
    {"id": "summary", "component": "Text", "text": "The build is **green**, but two tests fail.", "variant": "body"},
    {"id": "stats", "component": "Row", "children": ["passed", "failed"]},
    {"id": "passed", "component": "Stat", "text": "128", "label": "Passed", "tone": "ok"},
    {"id": "failed", "component": "Stat", "text": "2", "label": "Failed", "tone": "bad"},
    {"id": "box", "component": "Card", "child": "docs_row"},
    {"id": "docs_row", "component": "Row", "children": ["docs_icon", "docs"]},
    {"id": "docs_icon", "@accessibility": {"label": "Warning"}, "component": "Icon", "name": "warning"},
    {"id": "docs", "component": "Tag", "text": "Docs out of date", "tone": "warn"},
    {"id": "rule", "component": "Divider"},
    {"id": "fails", "component": "List", "children": ["fail_login", "fail_upload"]},
    {"id": "fail_login", "component": "Text", "text": "`test_login` fails on Windows", "variant": "caption"},
    {"id": "fail_upload", "component": "Text", "text": "`test_upload` times out", "variant": "caption"},
    {"id": "next", "component": "ChoicePicker", "label": "Next step", "variant": "mutuallyExclusive",
     "options": [{"label": "Fix the failures", "value": "fix"}, {"label": "Ship anyway", "value": "ship"}],
     "value": {"@path": "/next"}},
    {"id": "notify", "component": "CheckBox", "label": "Tell the team", "value": {"@path": "/notify"}},
    {"id": "note", "component": "TextField", "label": "Note", "value": {"@path": "/note"}},
    {"id": "go", "component": "Button", "label": "Continue"}
  ],
  "dataModel": {"next": ["fix"], "notify": true}
}"""

@Preview(name = "Card light", showBackground = true)
@Preview(name = "Card dark", showBackground = true, uiMode = Configuration.UI_MODE_NIGHT_YES)
@Composable
private fun ChatRichCardPreview() {
    val card = remember { ChatCard.decode(Json.parseToJsonElement(PREVIEW_CARD)) } ?: return
    MobaideTheme {
        Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(16.dp)) {
            ChatRichCard(
                itemId = "toolu_c1",
                card = card,
                text = "Release check: 128 tests passed, 2 failed.",
                state = ChatCardViewState.EMPTY,
                enabled = true,
                actions = ChatCardActions(onValue = { _, _, _ -> }, onShowText = { _, _ -> }, onPress = { _, _ -> }),
            )
            ChatRichCard(
                itemId = "toolu_c2",
                card = card,
                text = "Release check: 128 tests passed, 2 failed.",
                state = ChatCardViewState(showsText = true),
                enabled = true,
                actions = ChatCardActions(onValue = { _, _, _ -> }, onShowText = { _, _ -> }, onPress = { _, _ -> }),
            )
        }
    }
}
