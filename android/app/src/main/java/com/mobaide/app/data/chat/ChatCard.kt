package com.mobaide.app.data.chat

import androidx.compose.runtime.Immutable
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.doubleOrNull

/**
 * A rich-answer card (PROTOCOL.md "Rich answers (cards)") decoded into the
 * tree the card view draws. The PC agent checked it; this is the client's own
 * guard with the same limits, as on web and iOS:
 *
 * - another `version` or `catalogId`, a block this client does not know, no
 *   `root`, or a card over a size, count or text limit: no card at all, and
 *   the item shows as a tool row with its text version;
 * - a component that does not parse on its own, a second component with an id
 *   already used, or a second input on a path already used: that component,
 *   with the blocks under it;
 * - a child that names no component, a second parent, a cycle or a node deeper
 *   than [MAX_DEPTH] levels: that child.
 *
 * Unknown keys are ignored everywhere. The card holds text only: nothing here
 * builds a link.
 */
@Immutable
data class ChatCard(
    val title: String,
    val root: ChatCardNode,
    /** The inputs that are drawn, in tree order: depth first from the root, children in order. */
    val inputs: List<ChatCardInput>,
    /** The drawn blocks by id. */
    val blocks: Map<String, ChatCardBlock>,
) {
    /** The start value of the input bound to [path], null for a path no drawn input has. */
    fun startValue(path: String): ChatCardValue? = inputs.firstOrNull { it.path == path }?.start

    /**
     * The text of the prompt a tap on the Button [buttonId] sends (PROTOCOL.md
     * "Action message rule"). An input that [values] does not name keeps its
     * start value. Null when no drawn Button has that id.
     */
    fun actionMessage(buttonId: String, values: Map<String, ChatCardValue>): String? {
        val button = blocks[buttonId] as? ChatCardBlock.Button ?: return null
        val lines = mutableListOf(button.label)
        for (input in inputs) {
            input.shown(values[input.path] ?: input.start)?.let { lines += "${input.label}: $it" }
        }
        return ChatCardText.prefix(lines.joinToString("\n"), MAX_MESSAGE)
    }

    companion object {
        const val VERSION = "1.0"
        const val CATALOG_ID = "mobaide.com:cards.v1"
        const val ROOT_ID = "root"

        /** The root is level 1. */
        const val MAX_DEPTH = 8

        /** Of the card as compact JSON in UTF-8. */
        const val MAX_BYTES = 32 * 1024
        const val MAX_COMPONENTS = 60
        const val MAX_CHILDREN = 20
        const val MAX_BUTTONS = 4
        const val MAX_TITLE = 80
        const val MAX_LABEL = 120

        /** The text of a Tag and of a Stat. */
        const val MAX_SHORT_TEXT = 40
        const val MAX_TEXT_BLOCK = 2000
        const val MAX_TOTAL_TEXT = 8000
        const val MIN_OPTIONS = 2
        const val MAX_OPTIONS = 12
        const val MAX_FIELD_VALUE = 500

        /** Of a component id, a path name and an option value, in UTF-16 units. */
        const val MAX_NAME = 64

        /** Of the message a tap sends, in code points. */
        const val MAX_MESSAGE = 4000

        private val BLOCK_NAMES = setOf(
            "Text", "Heading", "Row", "Column", "List", "Card", "Divider", "Icon",
            "Button", "ChoicePicker", "CheckBox", "TextField", "Stat", "Tag",
        )

        /** The `card` of a tool item, or null when it must not be drawn: the item then shows its text version. */
        fun decode(json: JsonElement?): ChatCard? {
            val raw = json as? JsonObject ?: return null
            if (raw.str("version") != VERSION || raw.str("catalogId") != CATALOG_ID) return null
            if (ChatCardText.jsonBytes(raw) > MAX_BYTES) return null
            val title = ChatCardText.shown(raw["title"], MAX_TITLE, oneLine = true) ?: return null
            val components = raw["components"] as? JsonArray ?: return null
            if (components.size !in 1..MAX_COMPONENTS) return null

            val parsed = HashMap<String, ChatCardBlock>()
            var buttons = 0
            var textSize = 0
            for (entry in components) {
                val name = (entry as? JsonObject)?.str("component")
                if (name != null && name !in BLOCK_NAMES) return null
                val block = parseBlock(entry) ?: continue
                if (block.id in parsed) continue
                parsed[block.id] = block
                if (block is ChatCardBlock.Button) buttons += 1
                textSize += block.textSize()
            }
            val dataModel = raw["dataModel"] as? JsonObject ?: JsonObject(emptyMap())
            for (value in dataModel.values) {
                val text = (value as? JsonPrimitive)?.takeIf { it.isString }?.content ?: continue
                textSize += ChatCardText.codePoints(text)
            }
            if (buttons > MAX_BUTTONS || textSize > MAX_TOTAL_TEXT) return null
            val rootBlock = parsed[ROOT_ID] ?: return null

            val drawn = LinkedHashMap<String, ChatCardBlock>()
            val inputs = ArrayList<ChatCardInput>()
            val paths = HashSet<String>()
            fun build(block: ChatCardBlock, depth: Int): ChatCardNode {
                drawn[block.id] = block
                startInput(block, dataModel)?.let { input ->
                    paths += input.path
                    inputs += input
                }
                val nodes = ArrayList<ChatCardNode>()
                if (depth < MAX_DEPTH) {
                    for (id in block.childIds) {
                        // Unknown or already drawn: a missing child, a second parent or a cycle.
                        val child = parsed[id]?.takeIf { id !in drawn } ?: continue
                        if (child.inputPath?.let { it in paths } == true) continue
                        nodes += build(child, depth + 1)
                    }
                }
                return ChatCardNode(block, nodes)
            }
            val root = build(rootBlock, 1)
            // A root whose every child was left out would draw an empty frame.
            if (root.children.isEmpty() && rootBlock.childIds.isNotEmpty()) return null
            return ChatCard(title = title, root = root, inputs = inputs, blocks = drawn)
        }

        /** Null for a component that does not parse on its own; an unknown variant, level or tone takes its default. */
        private fun parseBlock(json: JsonElement): ChatCardBlock? {
            val fields = json as? JsonObject ?: return null
            val id = ChatCardText.name(fields["id"]) ?: return null
            val a11y = accessibility(fields["@accessibility"])
            fun label() = ChatCardText.shown(fields["label"], MAX_LABEL, oneLine = true)
            fun children() = ChatCardText.children(fields["children"])
            fun binding() = ChatCardText.binding(fields["value"])
            return when (fields.str("component")) {
                "Text" -> ChatCardBlock.Text(
                    id = id,
                    accessibility = a11y,
                    text = ChatCardText.shown(fields["text"], MAX_TEXT_BLOCK, oneLine = false) ?: return null,
                    caption = fields.str("variant") == "caption",
                )
                "Heading" -> ChatCardBlock.Heading(
                    id = id,
                    accessibility = a11y,
                    text = ChatCardText.shown(fields["text"], MAX_LABEL, oneLine = true) ?: return null,
                    level = level(fields["level"]),
                )
                "Row" -> ChatCardBlock.Row(id, a11y, children() ?: return null)
                "Column" -> ChatCardBlock.Column(id, a11y, children() ?: return null)
                "List" -> ChatCardBlock.ListBlock(id, a11y, children() ?: return null)
                "Card" -> ChatCardBlock.Card(id, a11y, ChatCardText.name(fields["child"]) ?: return null)
                "Divider" -> ChatCardBlock.Divider(id, a11y)
                "Icon" -> {
                    val name = fields.str("name")?.takeIf { it.length <= MAX_NAME } ?: return null
                    ChatCardBlock.Icon(id, a11y, name)
                }
                "Button" -> ChatCardBlock.Button(id, a11y, label() ?: return null)
                "ChoicePicker" -> ChatCardBlock.ChoicePicker(
                    id = id,
                    accessibility = a11y,
                    label = label() ?: return null,
                    multiple = fields.str("variant") == "multipleSelection",
                    options = options(fields["options"]) ?: return null,
                    path = binding() ?: return null,
                )
                "CheckBox" -> ChatCardBlock.CheckBox(id, a11y, label() ?: return null, binding() ?: return null)
                "TextField" -> ChatCardBlock.TextField(id, a11y, label() ?: return null, binding() ?: return null)
                "Stat" -> ChatCardBlock.Stat(
                    id = id,
                    accessibility = a11y,
                    text = ChatCardText.shown(fields["text"], MAX_SHORT_TEXT, oneLine = true) ?: return null,
                    label = label() ?: return null,
                    tone = ChatCardTone.parse(fields["tone"]),
                )
                "Tag" -> ChatCardBlock.Tag(
                    id = id,
                    accessibility = a11y,
                    text = ChatCardText.shown(fields["text"], MAX_SHORT_TEXT, oneLine = true) ?: return null,
                    tone = ChatCardTone.parse(fields["tone"]),
                )
                else -> null
            }
        }

        /** A bad @accessibility is dropped, not the component it describes. */
        private fun accessibility(json: JsonElement?): ChatCardAccessibility? {
            val fields = json as? JsonObject ?: return null
            return ChatCardAccessibility(
                label = ChatCardText.shown(fields["label"], MAX_LABEL, oneLine = true),
                description = ChatCardText.shown(fields["description"], MAX_LABEL, oneLine = true),
            ).takeIf { it.label != null || it.description != null }
        }

        private fun level(json: JsonElement?): Int {
            val number = (json as? JsonPrimitive)?.takeIf { !it.isString }?.doubleOrNull ?: return 2
            return if (number == 1.0 || number == 2.0 || number == 3.0) number.toInt() else 2
        }

        /** Option values and labels must each be unique. */
        private fun options(json: JsonElement?): List<ChatCardOption>? {
            val entries = json as? JsonArray ?: return null
            if (entries.size !in MIN_OPTIONS..MAX_OPTIONS) return null
            val options = entries.map { entry ->
                val fields = entry as? JsonObject ?: return null
                ChatCardOption(
                    label = ChatCardText.shown(fields["label"], MAX_LABEL, oneLine = true) ?: return null,
                    value = ChatCardText.name(fields["value"]) ?: return null,
                )
            }
            if (options.distinctBy { it.value }.size != options.size) return null
            if (options.distinctBy { it.label }.size != options.size) return null
            return options
        }

        /** The start value from dataModel, or the empty value; null for a block that is no input. */
        private fun startInput(block: ChatCardBlock, dataModel: JsonObject): ChatCardInput? = when (block) {
            is ChatCardBlock.CheckBox -> {
                val start = (dataModel[block.path] as? JsonPrimitive)?.let { !it.isString && it.booleanOrNull == true } == true
                ChatCardInput(block.path, block.label, block, ChatCardValue.Flag(start))
            }
            is ChatCardBlock.TextField -> {
                val raw = (dataModel[block.path] as? JsonPrimitive)?.takeIf { it.isString }?.content
                val start = raw?.takeIf { ChatCardText.codePoints(it) <= MAX_FIELD_VALUE && ChatCardText.isSafe(it) }
                    ?.let(ChatCardText::oneLine)
                    .orEmpty()
                ChatCardInput(block.path, block.label, block, ChatCardValue.Text(start))
            }
            is ChatCardBlock.ChoicePicker -> {
                val known = block.options.mapTo(HashSet()) { it.value }
                val chosen = (dataModel[block.path] as? JsonArray).orEmpty()
                    .mapNotNull { value -> (value as? JsonPrimitive)?.takeIf { it.isString }?.content?.takeIf { it in known } }
                    .distinct()
                ChatCardInput(
                    block.path,
                    block.label,
                    block,
                    ChatCardValue.Choices(if (block.multiple) chosen else chosen.take(1)),
                )
            }
            else -> null
        }
    }
}

@Immutable
data class ChatCardNode(
    val block: ChatCardBlock,
    /** The children that are drawn, in order; empty for a block that holds none. */
    val children: List<ChatCardNode>,
)

/** The @accessibility of a component: [label] replaces its visible text for TalkBack. */
@Immutable
data class ChatCardAccessibility(val label: String?, val description: String?)

enum class ChatCardTone {
    Neutral, Ok, Warn, Bad;

    companion object {
        fun parse(json: JsonElement?): ChatCardTone = when ((json as? JsonPrimitive)?.takeIf { it.isString }?.content) {
            "ok" -> Ok
            "warn" -> Warn
            "bad" -> Bad
            else -> Neutral
        }
    }
}

@Immutable
data class ChatCardOption(val label: String, val value: String)

/** One block of the card catalog; containers name their children by id. */
@Immutable
sealed interface ChatCardBlock {
    val id: String
    val accessibility: ChatCardAccessibility?

    data class Text(
        override val id: String,
        override val accessibility: ChatCardAccessibility?,
        val text: String,
        val caption: Boolean,
    ) : ChatCardBlock

    data class Heading(
        override val id: String,
        override val accessibility: ChatCardAccessibility?,
        val text: String,
        val level: Int,
    ) : ChatCardBlock

    data class Row(
        override val id: String,
        override val accessibility: ChatCardAccessibility?,
        val children: List<String>,
    ) : ChatCardBlock

    data class Column(
        override val id: String,
        override val accessibility: ChatCardAccessibility?,
        val children: List<String>,
    ) : ChatCardBlock

    /** The catalog's `List`: its children as bullet points. */
    data class ListBlock(
        override val id: String,
        override val accessibility: ChatCardAccessibility?,
        val children: List<String>,
    ) : ChatCardBlock

    data class Card(
        override val id: String,
        override val accessibility: ChatCardAccessibility?,
        val child: String,
    ) : ChatCardBlock

    data class Divider(
        override val id: String,
        override val accessibility: ChatCardAccessibility?,
    ) : ChatCardBlock

    /** Any name: one the client has no icon for draws nothing. `svgPath` is never read. */
    data class Icon(
        override val id: String,
        override val accessibility: ChatCardAccessibility?,
        val name: String,
    ) : ChatCardBlock

    data class Button(
        override val id: String,
        override val accessibility: ChatCardAccessibility?,
        val label: String,
    ) : ChatCardBlock

    data class ChoicePicker(
        override val id: String,
        override val accessibility: ChatCardAccessibility?,
        val label: String,
        val multiple: Boolean,
        val options: List<ChatCardOption>,
        val path: String,
    ) : ChatCardBlock

    data class CheckBox(
        override val id: String,
        override val accessibility: ChatCardAccessibility?,
        val label: String,
        val path: String,
    ) : ChatCardBlock

    data class TextField(
        override val id: String,
        override val accessibility: ChatCardAccessibility?,
        val label: String,
        val path: String,
    ) : ChatCardBlock

    data class Stat(
        override val id: String,
        override val accessibility: ChatCardAccessibility?,
        val text: String,
        val label: String,
        val tone: ChatCardTone,
    ) : ChatCardBlock

    data class Tag(
        override val id: String,
        override val accessibility: ChatCardAccessibility?,
        val text: String,
        val tone: ChatCardTone,
    ) : ChatCardBlock
}

private val ChatCardBlock.childIds: List<String>
    get() = when (this) {
        is ChatCardBlock.Row -> children
        is ChatCardBlock.Column -> children
        is ChatCardBlock.ListBlock -> children
        is ChatCardBlock.Card -> listOf(child)
        else -> emptyList()
    }

/** The path an input is bound to; null for a block that is no input. */
private val ChatCardBlock.inputPath: String?
    get() = when (this) {
        is ChatCardBlock.CheckBox -> path
        is ChatCardBlock.TextField -> path
        is ChatCardBlock.ChoicePicker -> path
        else -> null
    }

/** Characters of text the card shows, counted as the PC agent's checker counts them. */
private fun ChatCardBlock.textSize(): Int {
    fun count(text: String?) = text?.let(ChatCardText::codePoints) ?: 0
    val size = when (this) {
        is ChatCardBlock.Text -> count(text)
        is ChatCardBlock.Heading -> count(text)
        is ChatCardBlock.Tag -> count(text)
        is ChatCardBlock.Stat -> count(text) + count(label)
        is ChatCardBlock.Button -> count(label)
        is ChatCardBlock.CheckBox -> count(label)
        is ChatCardBlock.TextField -> count(label)
        is ChatCardBlock.ChoicePicker -> count(label) + options.sumOf { count(it.label) }
        else -> 0
    }
    return size + count(accessibility?.label) + count(accessibility?.description)
}

/**
 * What the user set on one input: a CheckBox flag, a TextField's text, or the
 * chosen option values of a ChoicePicker.
 */
@Immutable
sealed interface ChatCardValue {
    data class Flag(val on: Boolean) : ChatCardValue
    data class Text(val text: String) : ChatCardValue
    data class Choices(val values: List<String>) : ChatCardValue
}

/**
 * What the user did with one card in this app: kept in memory for the app
 * process ([ChatSessionCache]), so a card that scrolls out of the list or a
 * chat opened again shows the card as it was left, and a sent card stays off.
 * It is never sent or written to disk: inputs reach the agent only in the
 * message of a tap.
 */
@Immutable
data class ChatCardViewState(
    /** What the user changed, by path name; an input it does not name keeps its start value. */
    val values: Map<String, ChatCardValue> = emptyMap(),
    val showsText: Boolean = false,
    /** A tap is on its way or was sent: the card takes no more taps in this view. */
    val sent: Boolean = false,
    /** The queue id of a tap the agent queued: removing that message undoes the tap. */
    val queueId: String? = null,
) {
    companion object {
        val EMPTY = ChatCardViewState()
    }
}

/** A drawn input: a CheckBox, a TextField or a ChoicePicker [block], and its start value. */
@Immutable
data class ChatCardInput(
    val path: String,
    val label: String,
    val block: ChatCardBlock,
    val start: ChatCardValue,
) {
    /** The value as the action message shows it; null leaves the line out. A value of another kind reads as the empty value. */
    fun shown(value: ChatCardValue): String? = when (block) {
        is ChatCardBlock.CheckBox -> if (value == ChatCardValue.Flag(true)) "Yes" else "No"
        is ChatCardBlock.TextField ->
            (value as? ChatCardValue.Text)?.text?.let { ChatCardText.oneLine(it).trim() }?.takeIf { it.isNotEmpty() }
        is ChatCardBlock.ChoicePicker -> {
            val chosen = (value as? ChatCardValue.Choices)?.values.orEmpty().toSet()
            block.options.filter { it.value in chosen }.joinToString(", ") { it.label }.ifEmpty { "None" }
        }
        else -> null
    }
}

/**
 * The item has a `card` on the wire, drawn or not: part of the answer, so no
 * step (PROTOCOL.md "Rich answers", Steps).
 */
val ChatItem.Tool.hasCard: Boolean get() = card != null || unreadCard

/** The card's text version: the item's text parts, as the tool row shows them. */
val ChatItem.Tool.cardText: String
    get() = content.mapNotNull { (it as? ChatContentPart.Text)?.text }.joinToString("\n\n")

/** The string checks of the PC agent's card checker. */
internal object ChatCardText {
    fun codePoints(text: String): Int = text.codePointCount(0, text.length)

    /**
     * Visible text of at most [max] code points, not blank, with none of the
     * unsafe characters; [oneLine] also refuses line breaks.
     */
    fun shown(json: JsonElement?, max: Int, oneLine: Boolean): String? {
        val text = (json as? JsonPrimitive)?.takeIf { it.isString }?.content ?: return null
        // The unit bound first: it keeps the count below cheap on any input.
        if (text.length > max * 2 || codePoints(text) > max || text.isBlank() || !isSafe(text)) return null
        if (oneLine && (text.contains('\n') || text.contains('\r'))) return null
        return text
    }

    /** A component id, a path name or an option value: 1 to 64 UTF-16 units. */
    fun name(json: JsonElement?): String? =
        (json as? JsonPrimitive)?.takeIf { it.isString }?.content?.takeIf { it.length in 1..ChatCard.MAX_NAME }

    fun children(json: JsonElement?): List<String>? {
        val entries = json as? JsonArray ?: return null
        if (entries.size !in 1..ChatCard.MAX_CHILDREN) return null
        return entries.map { name(it) ?: return null }
    }

    /** `{"@path": "/name"}` → `name`: where an input keeps its value. */
    fun binding(json: JsonElement?): String? {
        val path = (json as? JsonObject)?.str("@path") ?: return null
        if (path.length > ChatCard.MAX_NAME + 1 || !path.startsWith("/")) return null
        return name(JsonPrimitive(path.substring(1)))
    }

    /**
     * No control character but tab and line breaks, no Unicode line separator,
     * bidi override or isolate (they can reorder the words on a button), no
     * lone surrogate and no invisible tag character.
     */
    fun isSafe(text: String): Boolean {
        var i = 0
        while (i < text.length) {
            val point = text.codePointAt(i)
            val unsafe = point in 0x00..0x08 || point == 0x0B || point == 0x0C || point in 0x0E..0x1F ||
                point in 0x7F..0x9F || point in 0x2028..0x202E || point in 0x2066..0x2069 ||
                point in 0xD800..0xDFFF || point in 0xE0000..0xE007F
            if (unsafe) return false
            i += Character.charCount(point)
        }
        return true
    }

    /** Each line break (CRLF, CR or LF) made a space. */
    fun oneLine(text: String): String = text.replace("\r\n", " ").replace('\r', ' ').replace('\n', ' ')

    fun prefix(text: String, codePoints: Int): String =
        if (codePoints(text) <= codePoints) text else text.substring(0, text.offsetByCodePoints(0, codePoints))

    /** Bytes of [json] as compact JSON in UTF-8, the measure of the card size limit (the PC agent's json_size). */
    fun jsonBytes(json: JsonElement): Int {
        val compact = json.toString()
        // UTF-8 never takes fewer bytes than UTF-16 units: a long text is over without encoding it.
        if (compact.length > ChatCard.MAX_BYTES) return compact.length
        return compact.encodeToByteArray().size
    }
}
