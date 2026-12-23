package com.mobaide.app.data.chat

import com.mobaide.app.testing.ProtocolFixtures
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * [ChatCard.decode] (web `cardModel.test.ts`, iOS `ChatCardTests`): the client
 * checks the PC agent's card limits again. A card-level failure gives no card,
 * so the tool row keeps its text version; a bad component is left out with the
 * blocks under it, and a bad child reference leaves out only that child.
 */
class ChatCardTest {

    @Serializable
    private data class ServerCase(val name: String, val frame: JsonObject)

    @Serializable
    private data class Frames(val server: List<ServerCase>)

    /** A card as its top-level fields and its components, so a case can change one part. */
    private class RawCard(
        val fields: MutableMap<String, JsonElement>,
        val components: MutableList<MutableMap<String, JsonElement>>,
    ) {
        val json: JsonObject get() = JsonObject(fields + ("components" to JsonArray(components.map(::JsonObject))))

        fun change(id: String, update: (MutableMap<String, JsonElement>) -> Unit) {
            update(components.firstOrNull { it["id"] == JsonPrimitive(id) } ?: error("no component $id"))
        }

        /** Adds the components and names them as the last children of the root. */
        fun addToRoot(added: List<Map<String, JsonElement>>) {
            components += added.map { it.toMutableMap() }
            change(ChatCard.ROOT_ID) { root ->
                root["children"] = JsonArray(root.getValue("children").jsonArray + added.map { it.getValue("id") })
            }
        }
    }

    private fun component(vararg pairs: Pair<String, Any>): Map<String, JsonElement> = pairs.associate { (key, value) ->
        key to when (value) {
            is JsonElement -> value
            is String -> JsonPrimitive(value)
            is Number -> JsonPrimitive(value)
            is Boolean -> JsonPrimitive(value)
            is List<*> -> JsonArray(value.map { JsonPrimitive(it as String) })
            else -> error("no JSON for $value")
        }
    }

    private fun binding(name: String) = JsonObject(mapOf("@path" to JsonPrimitive("/$name")))

    private val goldenIds = listOf(
        "root", "head", "summary", "stats", "passed", "failed", "box", "docs_row", "docs_icon", "docs",
        "rule", "fails", "fail_login", "fail_upload", "next", "notify", "note", "go",
    )
    private val goldenMessage = "Continue\nNext step: Fix the failures\nTell the team: Yes"

    private fun without(vararg ids: String) = goldenIds.filterNot { it in ids }

    @Serializable
    private data class ActionCard(val name: String, val card: JsonObject)

    @Serializable
    private data class ActionCards(val cases: List<ActionCard>)

    private val frames: Frames by lazy { ProtocolFixtures.load("frames/chat_frames.json") }

    /** A fresh copy of the `events_card` golden card: the first 14 blocks of the catalog. */
    private fun goldenCard(name: String = "events_card"): RawCard = rawCard(
        frames.server.single { it.name == name }.frame.getValue("events").jsonArray
            .mapNotNull { (it.jsonObject["item"] as? JsonObject)?.get("card") as? JsonObject }
            .single(),
    )

    private fun rawCard(card: JsonObject): RawCard {
        val fields = card.toMutableMap()
        val components = fields.remove("components")!!.jsonArray.map { it.jsonObject.toMutableMap() }
        return RawCard(fields, components.toMutableList())
    }

    /** The golden card with the other five blocks and every option of a block, with one change. */
    private fun newerCard(update: RawCard.() -> Unit = {}): JsonObject = goldenCard("events_card_more_blocks").apply(update).json

    /** One component of the card with one field changed, or taken out when [value] is null. */
    private fun RawCard.set(id: String, field: String, value: JsonElement?) =
        change(id) { block -> if (value == null) block.remove(field) else block[field] = value }

    private val newerIds = listOf(
        "root", "ready", "compare", "plans", "canary", "canary_text", "canary_ready", "blue_green",
        "blue_green_text", "blue_green_go", "share", "start", "regions", "budget", "notes", "go",
    )
    private val tabsIds = newerIds.subList(3, 10)
    private val newerLines = listOf(
        "Start the rollout", "Share of users in %: 25", "Start: 2027-01-15T09:30", "Regions: US East, Frankfurt",
        "Notes: Watch the error rate. Stop at 1%.",
    )

    /** [depth] levels: the root, then Cards one inside the other, then a Divider. */
    private fun nested(depth: Int): RawCard = goldenCard().apply {
        val chain = (2 until depth).map { level ->
            component("id" to "level$level", "component" to "Card", "child" to "level${level + 1}")
        } + listOf(component("id" to "level$depth", "component" to "Divider"))
        addToRoot(chain.take(1))
        components += chain.drop(1).map { it.toMutableMap() }
    }

    /** The ids the card draws, depth first from the root: the order the view walks. */
    private fun drawnIds(card: ChatCard?): List<String> = buildList {
        fun walk(node: ChatCardNode) {
            add(node.block.id)
            node.children.forEach(::walk)
        }
        card?.root?.let(::walk)
    }

    /** A completed tool item that carries [card], decoded as the timeline decodes it. */
    private fun toolItem(card: JsonElement): ChatItem.Tool = ChatJson.item(
        JsonObject(
            mapOf(
                "id" to JsonPrimitive("toolu_1"),
                "type" to JsonPrimitive("tool"),
                "title" to JsonPrimitive("Release check"),
                "kind" to JsonPrimitive("other"),
                "status" to JsonPrimitive("completed"),
                "subtitle" to JsonNull,
                "locations" to JsonArray(emptyList()),
                "input" to JsonNull,
                "card" to card,
                "content" to JsonArray(
                    listOf(
                        JsonObject(
                            mapOf("type" to JsonPrimitive("text"), "text" to JsonPrimitive("Release check: 128 passed, 2 failed.")),
                        ),
                    ),
                ),
            ),
        ),
    ) as ChatItem.Tool

    @Test
    fun theGoldenCard_drawsEveryBlockInTreeOrder() {
        val card = ChatCard.decode(goldenCard().json)

        assertEquals(goldenIds, drawnIds(card))
        assertEquals(listOf("next", "notify", "note"), card?.inputs?.map { it.path })
        assertEquals(goldenMessage, card?.actionMessage("go", emptyMap()))
        val drawn = toolItem(goldenCard().json)
        assertTrue(drawn.hasCard)
        assertFalse(drawn.unreadCard)
        assertFalse("a tool item without a card", toolItem(JsonNull).hasCard)
    }

    @Test
    fun aCardThatFailsAsAWhole_isNotDrawn_andTheToolRowKeepsItsTextVersion() {
        fun changed(update: RawCard.() -> Unit): JsonElement = goldenCard().apply(update).json
        val cases = listOf<Pair<String, JsonElement>>(
            "not an object" to JsonPrimitive("Release check"),
            "another version" to changed { fields["version"] = JsonPrimitive("1.1") },
            "another catalog" to changed { fields["catalogId"] = JsonPrimitive("example.com:cards.v1") },
            "a block this client does not know" to changed {
                addToRoot(listOf(component("id" to "map", "component" to "Map")))
            },
            // Unknown keys are ignored, but they still count against the size.
            "over 32 KB as JSON" to changed { fields["notes"] = JsonPrimitive("x".repeat(33 * 1024)) },
            "over 32 KB in UTF-8, under it in UTF-16 units" to changed {
                fields["notes"] = JsonPrimitive("\u00e9".repeat(17_000))
            },
            "a title on two lines" to changed { fields["title"] = JsonPrimitive("Release\ncheck") },
            "a title over 80 characters" to changed { fields["title"] = JsonPrimitive("x".repeat(81)) },
            "no root" to changed { change("root") { it["id"] = JsonPrimitive("top") } },
            "a root that does not parse" to changed { change("root") { it["children"] = JsonArray(emptyList()) } },
            // It would draw an empty frame.
            "a root whose every child is left out" to changed {
                components.clear()
                components += component("id" to "root", "component" to "Column", "children" to listOf("ghost", "bad")).toMutableMap()
                components += component("id" to "bad", "component" to "Tag", "text" to "x".repeat(41)).toMutableMap()
            },
            "more than 60 components" to changed {
                for (column in 0 until 3) {
                    val ids = (0 until 15).map { "d${column}_$it" }
                    addToRoot(listOf(component("id" to "col$column", "component" to "Column", "children" to ids)))
                    components += ids.map { component("id" to it, "component" to "Divider").toMutableMap() }
                }
            },
            "more than 4 buttons" to changed {
                addToRoot(listOf("b1", "b2", "b3", "b4").map { component("id" to it, "component" to "Button", "label" to it) })
            },
            "more than 8,000 characters of text" to changed {
                addToRoot(listOf("t1", "t2", "t3", "t4").map { component("id" to it, "component" to "Text", "text" to "a".repeat(2000)) })
            },
            // Its text is exactly at the limit, in each field of the newer blocks: one character more is over.
            "one character over the limit of a card with text in every newer field" to rawCard(
                ProtocolFixtures.load<ActionCards>("cards/actions.json").cases.single { it.name == "text_at_the_limit_of_8000" }.card,
            ).apply { set("send", "label", JsonPrimitive("Send!")) }.json,
            "a second primary button" to newerCard { set("blue_green_go", "variant", JsonPrimitive("primary")) },
        )

        for ((name, card) in cases) {
            assertNull(name, ChatCard.decode(card))
            val call = toolItem(card)
            assertNull(name, call.card)
            // A card object it cannot draw still makes the item part of the answer, not a step.
            assertEquals(name, card is JsonObject, call.unreadCard)
            assertEquals(name, card is JsonObject, call.hasCard)
            assertEquals(name, "Release check: 128 passed, 2 failed.", call.cardText)
        }
    }

    /** The size limit counts compact JSON in UTF-8, as the PC agent's json_size does. */
    @Test
    fun aCardOfExactly32KB_isDrawn_andOneByteMoreIsNot() {
        fun card(notes: String) = JsonObject(
            mapOf(
                "version" to JsonPrimitive("1.0"),
                "catalogId" to JsonPrimitive("mobaide.com:cards.v1"),
                "title" to JsonPrimitive("Notes"),
                "components" to JsonArray(listOf(JsonObject(component("id" to "root", "component" to "Divider")))),
                "dataModel" to JsonObject(emptyMap()),
                "notes" to JsonPrimitive(notes),
            ),
        )
        // Nothing in this card needs an escape, so its compact form is plain to count.
        val room = ChatCard.MAX_BYTES - card("").toString().encodeToByteArray().size
        val fits = "\u00e9".repeat(room / 2) + "x".repeat(room % 2)

        assertNotNull(ChatCard.decode(card(fits)))
        assertNull(ChatCard.decode(card(fits + "x")))
    }

    /** Characters are code points, and @accessibility and dataModel strings count too. */
    @Test
    fun theTextLimit_countsCodePoints_withAccessibilityAndStartValues() {
        fun card(update: RawCard.() -> Unit = {}): JsonElement = RawCard(
            fields = mutableMapOf(
                "version" to JsonPrimitive("1.0"),
                "catalogId" to JsonPrimitive("mobaide.com:cards.v1"),
                "title" to JsonPrimitive("Notes"),
                "dataModel" to JsonObject(emptyMap()),
            ),
            components = mutableListOf(
                component("id" to "root", "component" to "Column", "children" to listOf("e1", "e2", "e3", "plain")).toMutableMap(),
                // 2,000 code points each, 4,000 UTF-16 units.
                component("id" to "e1", "component" to "Text", "text" to "\uD83D\uDE00".repeat(2000)).toMutableMap(),
                component("id" to "e2", "component" to "Text", "text" to "\uD83D\uDE00".repeat(2000)).toMutableMap(),
                component("id" to "e3", "component" to "Text", "text" to "\uD83D\uDE00".repeat(2000)).toMutableMap(),
                component("id" to "plain", "component" to "Text", "text" to "a".repeat(2000)).toMutableMap(),
            ),
        ).apply(update).json

        assertEquals(listOf("root", "e1", "e2", "e3", "plain"), drawnIds(ChatCard.decode(card())))
        assertNull(
            "an @accessibility label",
            ChatCard.decode(card { change("plain") { it["@accessibility"] = JsonObject(mapOf("label" to JsonPrimitive("a"))) } }),
        )
        assertNull(
            "a string start value",
            ChatCard.decode(card { fields["dataModel"] = JsonObject(mapOf("note" to JsonPrimitive("a"))) }),
        )
    }

    @Test
    fun aBadPart_isLeftOut_andTheRestOfTheCardIsDrawn() {
        val secondParent = listOf("root", "head", "summary", "stats", "passed", "failed", "docs", "box", "docs_row", "docs_icon") +
            goldenIds.drop(10)
        data class Case(val name: String, val update: RawCard.() -> Unit, val drawn: List<String>, val message: String)
        val cases = listOf(
            Case("a Tag that does not parse", { change("docs") { it["text"] = JsonPrimitive("x".repeat(41)) } }, without("docs"), goldenMessage),
            Case("an id over 64 characters", { change("docs") { it["id"] = JsonPrimitive("d".repeat(65)) } }, without("docs"), goldenMessage),
            Case(
                "a container that does not parse, with the blocks under it",
                { change("docs_row") { it["children"] = JsonArray(emptyList()) } },
                without("docs_row", "docs_icon", "docs"),
                goldenMessage,
            ),
            Case(
                "a picker with 13 options, and its line in the message",
                {
                    change("next") { picker ->
                        picker["options"] = JsonArray(
                            (0 until 13).map { JsonObject(component("label" to "Option $it", "value" to "o$it")) },
                        )
                    }
                },
                without("next"),
                "Continue\nTell the team: Yes",
            ),
            Case(
                "a picker with two options of one label",
                {
                    change("next") { picker ->
                        picker["options"] = JsonArray(
                            listOf(
                                JsonObject(component("label" to "Fix", "value" to "fix")),
                                JsonObject(component("label" to "Fix", "value" to "ship")),
                            ),
                        )
                    }
                },
                without("next"),
                "Continue\nTell the team: Yes",
            ),
            Case(
                "a check box with a hidden character that reorders its label",
                { change("notify") { it["label"] = JsonPrimitive("Tell \u202Emaet eht") } },
                without("notify"),
                "Continue\nNext step: Fix the failures",
            ),
            Case(
                "a check box with a lone surrogate in its label",
                { change("notify") { it["label"] = JsonPrimitive("Tell the team \uD83D") } },
                without("notify"),
                "Continue\nNext step: Fix the failures",
            ),
            Case(
                "a second component with an id already used",
                { components += component("id" to "rule", "component" to "Text", "text" to "Not the divider").toMutableMap() },
                goldenIds,
                goldenMessage,
            ),
            Case(
                "a child that names no component",
                { change("root") { it["children"] = JsonArray(it.getValue("children").jsonArray + JsonPrimitive("ghost")) } },
                goldenIds,
                goldenMessage,
            ),
            Case(
                "a second parent: the first one in tree order keeps the child",
                { change("stats") { it["children"] = JsonArray(listOf("passed", "failed", "docs").map(::JsonPrimitive)) } },
                secondParent,
                goldenMessage,
            ),
            Case(
                "a cycle",
                { change("docs_row") { it["children"] = JsonArray(listOf("docs_icon", "docs", "box").map(::JsonPrimitive)) } },
                goldenIds,
                goldenMessage,
            ),
            Case(
                "a component that no container names",
                { components += component("id" to "lost", "component" to "Divider").toMutableMap() },
                goldenIds,
                goldenMessage,
            ),
            Case(
                "a second input on a path already used, and its line in the message",
                { change("notify") { it["value"] = binding("next") } },
                without("notify"),
                "Continue\nNext step: Fix the failures",
            ),
        )

        for (case in cases) {
            val card = ChatCard.decode(goldenCard().apply(case.update).json)

            assertEquals(case.name, case.drawn, drawnIds(card))
            assertEquals(case.name, case.drawn.toSet(), card?.blocks?.keys)
            assertEquals(case.name, case.message, card?.actionMessage("go", emptyMap()))
        }
    }

    @Test
    fun aBadNewerBlock_isLeftOut_andTheRestOfTheCardIsDrawn() {
        data class Case(val name: String, val update: RawCard.() -> Unit, val out: List<String>, val lineOut: String? = null)
        fun json(text: String) = Json.parseToJsonElement(text)
        val cases = listOf(
            Case("the golden card", {}, emptyList()),
            Case("a slider whose steps do not divide its range", { set("share", "steps", json("7")) }, listOf("share"), "Share of users in %"),
            Case(
                "a slider over 100 wide without steps",
                {
                    set("share", "max", json("101"))
                    set("share", "steps", null)
                },
                listOf("share"),
                "Share of users in %",
            ),
            Case("a slider with an end that is no whole number", { set("share", "min", json("0.5")) }, listOf("share"), "Share of users in %"),
            Case(
                "an input for neither a date nor a time",
                {
                    set("start", "enableDate", json("false"))
                    set("start", "enableTime", json("false"))
                },
                listOf("start"),
                "Start",
            ),
            Case("more than 12 options without a search field", { set("regions", "filterable", json("false")) }, listOf("regions"), "Regions"),
            Case("a progress over 100", { set("ready", "percent", json("101")) }, listOf("ready")),
            Case(
                "a table row with a cell too few",
                { set("compare", "rows", json("""[["Canary","2 days","Low",""],["Blue-green"]]""")) },
                listOf("compare"),
            ),
            Case("a table with a blank header", { set("compare", "columns", json("""["Plan"," ","Risk","Rollback"]""")) }, listOf("compare")),
            Case("a Tabs with one tab, with the blocks under it", { set("plans", "tabs", json("""[{"title":"Canary","child":"canary"}]""")) }, tabsIds),
            Case("a tab whose block is left out", { set("canary", "children", json("[]")) }, listOf("canary", "canary_text", "canary_ready")),
        )

        for (case in cases) {
            val card = ChatCard.decode(newerCard(case.update))

            assertEquals(case.name, newerIds - case.out.toSet(), drawnIds(card))
            val lines = newerLines.filterNot { line -> case.lineOut?.let { line.startsWith("$it:") } == true }
            assertEquals(case.name, lines.joinToString("\n"), card?.actionMessage("go", emptyMap()))
        }
    }

    /** A tap would send a value from a tab the user does not see. */
    @Test
    fun anInputAndATabs_underATab_areLeftOutAtAnyDepth() {
        val card = ChatCard.decode(
            newerCard {
                set("canary", "children", JsonArray(listOf("canary_text", "canary_ready", "box", "inner").map(::JsonPrimitive)))
                components += listOf(
                    component("id" to "box", "component" to "Card", "child" to "ask"),
                    component("id" to "ask", "component" to "CheckBox", "label" to "Hidden", "value" to binding("ask")),
                    component(
                        "id" to "inner",
                        "component" to "Tabs",
                        "tabs" to Json.parseToJsonElement("""[{"title":"A","child":"line"},{"title":"B","child":"line2"}]"""),
                    ),
                    component("id" to "line", "component" to "Divider"),
                    component("id" to "line2", "component" to "Divider"),
                ).map { it.toMutableMap() }
            },
        )

        assertEquals(newerIds.take(7) + "box" + newerIds.drop(7), drawnIds(card))
        assertEquals(newerLines.joinToString("\n"), card?.actionMessage("go", emptyMap()))
    }

    @Test
    fun everyNewerTextField_takesOnlyOneLineOfPlainText() {
        for (text in listOf("See https://example.com", "Cancel \u202EteleD", "Two\nlines").map(::JsonPrimitive)) {
            val fields = listOf<Triple<String, RawCard.() -> Unit, List<String>>>(
                Triple("Slider label", { set("share", "label", text) }, listOf("share")),
                Triple("DateTimeInput label", { set("start", "label", text) }, listOf("start")),
                Triple("Progress label", { set("ready", "label", text) }, listOf("ready")),
                Triple("header", { set("compare", "columns", Json.parseToJsonElement("""["Plan",$text,"Risk","Rollback"]""")) }, listOf("compare")),
                Triple("cell", { set("compare", "rows", Json.parseToJsonElement("""[["Canary","2 days","Low",$text]]""")) }, listOf("compare")),
                Triple(
                    "tab title",
                    { set("plans", "tabs", Json.parseToJsonElement("""[{"title":"Canary","child":"canary"},{"title":$text,"child":"blue_green"}]""")) },
                    tabsIds,
                ),
            )
            for ((name, update, out) in fields) {
                assertEquals("$name: $text", newerIds - out.toSet(), drawnIds(ChatCard.decode(newerCard(update))))
            }
            // A hint is not worth the field: only the hint goes.
            val card = ChatCard.decode(newerCard { set("budget", "placeholder", text) })
            assertEquals(newerIds, drawnIds(card))
            val budget = card!!.blocks["budget"] as ChatCardBlock.TextField
            assertNull(budget.placeholder)
            assertEquals(ChatCardFieldVariant.Number, budget.variant)
        }
    }

    @Test
    fun theNewerInputs_startOnlyFromValuesTheyCanHold() {
        val none = ChatCardValue.Choices(emptyList())
        val cases = listOf(
            Triple(
                "values that fit",
                """{"share":100,"start":"2028-02-29T00:00","budget":"-2.50","notes":"One\ntwo"}""",
                listOf(
                    ChatCardValue.Number(100),
                    ChatCardValue.Text("2028-02-29T00:00"),
                    none,
                    ChatCardValue.Text("-2.50"),
                    ChatCardValue.Text("One\ntwo"),
                ),
            ),
            Triple(
                "a number between two stops, a day that does not exist, no decimal number and a URL",
                """{"share":27,"start":"2027-02-29T09:30","budget":"2,5","notes":"One\nhttps://example.com"}""",
                listOf(ChatCardValue.Number(0), ChatCardValue.Text(""), none, ChatCardValue.Text(""), ChatCardValue.Text("")),
            ),
            Triple(
                "a number past the end, a date with no time, a number that is no text",
                """{"share":105,"start":"2027-01-15","budget":5,"notes":"${"x".repeat(2001)}"}""",
                listOf(ChatCardValue.Number(0), ChatCardValue.Text(""), none, ChatCardValue.Text(""), ChatCardValue.Text("")),
            ),
        )

        for ((name, dataModel, starts) in cases) {
            val card = ChatCard.decode(newerCard { fields["dataModel"] = Json.parseToJsonElement(dataModel) })
            assertEquals(name, starts, card?.inputs?.map { it.start })
        }
    }

    /** Typing and pasting stop at the limit of a field, counted in code points as the PC agent counts them. */
    @Test
    fun anEditOverTheLimit_losesItsEnd_andTheTextAroundItStays() {
        fun cut(old: String, next: String, caret: Int, limit: Int): String =
            ChatCardText.excess(old, next, caret, limit)?.let { next.removeRange(it) } ?: next

        assertEquals("ab\uD83D\uDE0012z", cut("ab\uD83D\uDE00z", "ab\uD83D\uDE001234z", caret = 8, limit = 6))
        assertEquals("a full field takes nothing more", "abcdef", cut("abcdef", "abcxdef", caret = 4, limit = 6))
        assertEquals("xyzdef", cut("abcdef", "xyzdef", caret = 3, limit = 6))
        assertEquals("a paste that begins like the text after it", "aaazz", cut("aazz", "abaazz", caret = 2, limit = 5))
    }

    @Test
    fun theLevelsPast8_areLeftOut() {
        assertEquals(
            listOf("level2", "level3", "level4", "level5", "level6", "level7", "level8"),
            drawnIds(ChatCard.decode(nested(8).json)).takeLast(7),
        )
        assertEquals(
            goldenIds + listOf("level2", "level3", "level4", "level5", "level6", "level7", "level8"),
            drawnIds(ChatCard.decode(nested(9).json)),
        )
    }

    @Test
    fun theFirstOfTwoComponentsWithOneId_isKept_andARootNeedsNoChildrenOfItsOwn() {
        val duplicate = goldenCard().apply {
            components += component("id" to "rule", "component" to "Text", "text" to "Not the divider").toMutableMap()
        }
        assertEquals(ChatCardBlock.Divider("rule", null), ChatCard.decode(duplicate.json)?.blocks?.get("rule"))

        val single = JsonObject(
            mapOf(
                "version" to JsonPrimitive("1.0"),
                "catalogId" to JsonPrimitive("mobaide.com:cards.v1"),
                "title" to JsonPrimitive("Tests"),
                "components" to JsonArray(
                    listOf(JsonObject(component("id" to "root", "component" to "Text", "text" to "All 128 tests pass."))),
                ),
            ),
        )
        assertEquals(listOf("root"), drawnIds(ChatCard.decode(single)))
    }

    @Test
    fun anUnknownVariantToneOrLevel_takesItsDefault_andABadDescriptionIsDropped() {
        val raw = goldenCard().apply {
            change("head") { it["level"] = JsonPrimitive(7) }
            change("summary") { it["variant"] = JsonPrimitive("huge") }
            change("passed") { it["tone"] = JsonPrimitive("great") }
            change("next") { it["variant"] = JsonPrimitive("dropdown") }
            change("notify") {
                it["@accessibility"] = JsonObject(
                    mapOf("label" to JsonPrimitive("Tell them"), "description" to JsonPrimitive("x".repeat(200))),
                )
            }
        }

        val card = ChatCard.decode(raw.json)!!

        assertEquals(ChatCardBlock.Heading("head", null, "Release check", level = 2), card.blocks["head"])
        assertEquals(
            ChatCardBlock.Text("summary", null, "The build is **green**, but two tests fail.", caption = false),
            card.blocks["summary"],
        )
        assertEquals(ChatCardBlock.Stat("passed", null, "128", "Passed", ChatCardTone.Neutral), card.blocks["passed"])
        assertFalse((card.blocks["next"] as ChatCardBlock.ChoicePicker).multiple)
        assertEquals(ChatCardAccessibility(label = "Tell them", description = null), card.blocks["notify"]?.accessibility)
    }

    @Test
    fun onlyStartValuesTheInputsCanHold_areTaken() {
        val cases = listOf(
            Triple(
                "one known option of a single choice, a non-boolean check and a field on one line",
                JsonObject(
                    mapOf(
                        "next" to JsonArray(listOf("nope", "ship", "fix").map(::JsonPrimitive)),
                        "notify" to JsonPrimitive("yes"),
                        "note" to JsonPrimitive("Ship it\nnow"),
                    ),
                ),
                "Continue\nNext step: Ship anyway\nTell the team: No\nNote: Ship it now",
            ),
            Triple(
                "no start value for a field with a hidden character",
                JsonObject(mapOf("next" to JsonPrimitive("fix"), "notify" to JsonPrimitive(true), "note" to JsonPrimitive("Ship \u202Eit"))),
                "Continue\nNext step: None\nTell the team: Yes",
            ),
            Triple(
                "a field start of 500 characters",
                JsonObject(mapOf("note" to JsonPrimitive("n".repeat(500)))),
                "Continue\nNext step: None\nTell the team: No\nNote: ${"n".repeat(500)}",
            ),
            Triple(
                "no start value for a field over 500 characters",
                JsonObject(mapOf("note" to JsonPrimitive("n".repeat(501)))),
                "Continue\nNext step: None\nTell the team: No",
            ),
        )

        for ((name, dataModel, text) in cases) {
            val raw = goldenCard().apply { fields["dataModel"] = dataModel }
            assertEquals(name, text, ChatCard.decode(raw.json)?.actionMessage("go", emptyMap()))
        }
    }
}
