package com.mobaide.app.ui.chat

import com.mobaide.app.data.chat.ChatCard
import com.mobaide.app.data.chat.ChatCardBlock
import com.mobaide.app.data.chat.ChatCardNode
import com.mobaide.app.data.chat.ChatItem
import com.mobaide.app.data.chat.ChatJson
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * [chatTimelineRows] in focus view (web `focusView.test.ts`, iOS
 * `ChatFocusViewTests`): the work between a question and its answer folds into
 * one steps row per run; questions, answers, waiting tool calls and status
 * lines stay in place.
 */
class ChatFocusViewTest {

    private fun user(id: String) = ChatItem.User(id, "Fix the login bug", emptyList())

    private fun agent(id: String) = ChatItem.Agent(id, "Done")

    private fun thought(id: String) = ChatItem.Thought(id, "Reading the code")

    private fun tool(id: String, title: String = "Run tests") = ChatItem.Tool(
        id = id,
        title = title,
        kind = "execute",
        status = "in_progress",
        subtitle = null,
        locations = emptyList(),
        content = emptyList(),
        input = null,
    )

    private fun ownedTool(id: String, subagentId: String) = tool(id).copy(subagentId = subagentId)

    /** A completed `show_card` call whose card is drawn. */
    private fun cardTool(id: String) = tool(id, "Release check").copy(
        kind = "other",
        status = "completed",
        card = ChatCard(
            title = "Release check",
            root = ChatCardNode(ChatCardBlock.Divider(ChatCard.ROOT_ID, null), emptyList()),
            inputs = emptyList(),
            blocks = mapOf(ChatCard.ROOT_ID to ChatCardBlock.Divider(ChatCard.ROOT_ID, null)),
        ),
    )

    private fun card(subagentId: String, parent: String? = null, state: String = "running") = ChatItem.Subagent(
        id = "sa:$subagentId",
        subagentId = subagentId,
        parentSubagentId = parent,
        title = "Explore",
        description = null,
        task = null,
        state = state,
        stopReason = null,
        result = null,
        canCancel = false,
        plan = emptyList(),
    )

    /** A completed `show_card` call whose card this client cannot draw (a newer catalog), decoded from the wire. */
    private fun unreadCardTool(id: String) = ChatJson.item(
        Json.parseToJsonElement(
            """{"id":"$id","type":"tool","title":"Office map","kind":"other","status":"completed",""" +
                """"content":[{"type":"text","text":"A map of the office."}],""" +
                """"card":{"version":"2.0","catalogId":"mobaide.com:cards.v2","title":"Office map",""" +
                """"components":[{"id":"root","component":"Map"}],"dataModel":{}}}""",
        ).jsonObject,
    ) as ChatItem.Tool

    private fun notice(id: String) = ChatItem.Notice(id, "info", "Loaded", "")

    private fun compaction(id: String) = ChatItem.Compaction(id, "completed", "")

    private fun error(id: String) = ChatItem.Error(id, "The agent exited")

    private fun turnEnd(id: String) = ChatItem.TurnEnd(id, "end_turn", "")

    private fun rows(
        items: List<ChatItem>,
        focus: Boolean = true,
        running: Boolean = false,
        waiting: Set<String> = emptySet(),
        open: Set<String> = emptySet(),
    ) = chatTimelineRows(items, focus, running, waiting, open)

    /** Item rows by id (nested ones indented), steps rows as `<key> ×<count>`, groups as `<key> [<card ids>]`. */
    private fun outline(rows: List<ChatTimelineRow>): List<String> = rows.map { row ->
        when (row) {
            is ChatTimelineRow.Steps -> "${row.key} ×${row.count}"
            is ChatTimelineRow.Subagents -> "${row.key} [${row.cards.joinToString(" ") { it.id }}]"
            is ChatTimelineRow.Item -> if (row.nested) "  ${row.item.id}" else row.item.id
        }
    }

    private fun steps(rows: List<ChatTimelineRow>) = rows.filterIsInstance<ChatTimelineRow.Steps>()

    @Test
    fun focusOff_showsEveryItemInPlace() {
        val items = listOf(user("u:1"), thought("t:2"), tool("tool-3"), agent("m:4"))

        assertEquals(
            items.map { ChatTimelineRow.Item(it, nested = false) },
            rows(items, focus = false, running = true),
        )
    }

    @Test
    fun theWorkOfATurn_foldsIntoOneStepsRow_betweenTheQuestionAndTheAnswer() {
        val result = rows(listOf(user("u:1"), thought("t:2"), agent("m:3"), tool("tool-4"), agent("m:5"), turnEnd("end:6")))

        assertEquals(listOf("u:1", "steps:t:2 ×3", "m:5", "end:6"), outline(result))
    }

    @Test
    fun theAnswerOfATurn_staysInPlace_whenTheNextTurnDoesMoreWork() {
        val result = rows(listOf(user("u:1"), tool("tool-2"), agent("m:3"), user("u:4"), tool("tool-5"), agent("m:6")))

        assertEquals(listOf("u:1", "steps:tool-2 ×1", "m:3", "u:4", "steps:tool-5 ×1", "m:6"), outline(result))
    }

    @Test
    fun aToolWaitingForApproval_staysInPlace_andSplitsTheRun() {
        val result = rows(listOf(user("u:1"), thought("t:2"), tool("tool-3"), tool("tool-4")), waiting = setOf("tool-3"))

        assertEquals(listOf("u:1", "steps:t:2 ×1", "tool-3", "steps:tool-4 ×1"), outline(result))
    }

    @Test
    fun noticesCompactionAndErrors_stayInPlaceBetweenRuns() {
        val result = rows(
            listOf(user("u:1"), thought("t:2"), notice("n:3"), tool("tool-4"), compaction("cmp-5"), error("err:6")),
        )

        assertEquals(listOf("u:1", "steps:t:2 ×1", "n:3", "steps:tool-4 ×1", "cmp-5", "err:6"), outline(result))
    }

    @Test
    fun aNoticeEndsATurnLikeAUserMessage_soTheAnswerBeforeItStaysInPlace() {
        val fromAnotherApp = rows(listOf(user("u:1"), agent("m:2"), notice("n:3"), tool("call_1"), agent("m:4")))
        assertEquals(listOf("u:1", "m:2", "n:3", "steps:call_1 ×1", "m:4"), outline(fromAnotherApp))

        val midRun = rows(listOf(user("u:1"), thought("t:2"), agent("m:3"), notice("n:4"), tool("tool-5"), agent("m:6")))
        assertEquals(listOf("u:1", "steps:t:2 ×1", "m:3", "n:4", "steps:tool-5 ×1", "m:6"), outline(midRun))
    }

    @Test
    fun theRunThatEndsARunningTurn_namesItsNewestStep() {
        val items = listOf(user("u:1"), thought("t:2"), agent("m:3"), tool("tool-4"), thought("t:5"), tool("tool-6", "pytest -q"))

        assertEquals(
            ChatTimelineRow.Steps(key = stepsRowKey("t:2"), count = 5, live = true, current = "pytest -q", open = false),
            steps(rows(items, running = true)).single(),
        )
        assertEquals("Thinking", steps(rows(items.take(5), running = true)).single().current)
        assertEquals("Tool call", steps(rows(listOf(user("u:1"), tool("tool-2", "")), running = true)).single().current)
    }

    @Test
    fun noRunIsLive_whenTheTurnIsNotRunning_orTheRunIsNotTheNewestThing() {
        val working = listOf(user("u:1"), thought("t:2"), tool("tool-3"))

        val idle = steps(rows(working)).single()
        assertFalse(idle.live)
        assertNull(idle.current)

        val answered = steps(rows(working + agent("m:4"), running = true)).single()
        assertFalse(answered.live)
        assertNull(answered.current)

        val twoRuns = steps(rows(listOf(user("u:1"), thought("t:2"), notice("n:3"), tool("tool-4")), running = true))
        assertEquals(listOf(false, true), twoRuns.map { it.live })
    }

    @Test
    fun anOpenStepsRow_isFollowedByItsStepsNested() {
        val items = listOf(
            user("u:1"), thought("t:2"), agent("m:3"), tool("tool-4"), agent("m:5"),
            user("u:6"), tool("tool-7"), agent("m:8"),
        )

        val result = rows(items, open = setOf(stepsRowKey("t:2")))

        assertEquals(
            listOf("u:1", "steps:t:2 ×3", "  t:2", "  m:3", "  tool-4", "m:5", "u:6", "steps:tool-7 ×1", "m:8"),
            outline(result),
        )
        assertEquals(listOf(true, false), steps(result).map { it.open })
    }

    private fun ids(items: List<ChatItem>?): List<String>? = items?.map { it.id }

    @Test
    fun aCard_takesItsToolCallsAndTheCardsNestedInIt_outOfTheMainFlow() {
        val items = listOf(
            user("u:1"), card("c1"), ownedTool("c1:read", "c1"), card("c2", "c1"),
            ownedTool("c2:grep", "c2"), ownedTool("c9:run", "c9"), agent("m:2"),
        )

        val tree = chatSubagentTree(items)

        assertEquals(listOf("u:1", "sa:c1", "c9:run", "m:2"), outline(rows(items, focus = false)))
        assertEquals(listOf("c1:read"), ids(tree.tools["c1"]))
        assertEquals(listOf("c2:grep"), ids(tree.tools["c2"]))
        assertEquals(listOf("sa:c2"), ids(tree.children["c1"]))
        assertNull(tree.tools["c9"])
    }

    @Test
    fun aCard_staysInTheMainFlow_whenItsParentCardIsAbsentOrTheParentsLoop() {
        val orphan = listOf(card("c2", "gone"), ownedTool("c2:grep", "c2"))
        assertEquals(listOf("sa:c2"), outline(rows(orphan, focus = false)))
        assertEquals(listOf("c2:grep"), ids(chatSubagentTree(orphan).tools["c2"]))

        val loop = listOf(card("c1", "c2"), card("c2", "c1"), card("c3", "c1"))
        assertEquals(listOf("subagents:sa:c1 [sa:c1 sa:c2 sa:c3]"), outline(rows(loop, focus = false)))
        assertEquals(emptyMap<String, List<ChatItem.Subagent>>(), chatSubagentTree(loop).children)
    }

    @Test
    fun aToolCallWithACard_showsInPlace_andTheMessageBeforeItFoldsOnlyWhenWorkFollows() {
        val last = rows(listOf(user("u:1"), thought("t:2"), agent("m:3"), cardTool("card-4"), agent("m:5")))
        assertEquals(listOf("u:1", "steps:t:2 ×1", "m:3", "card-4", "m:5"), outline(last))

        val workAfter = rows(listOf(user("u:1"), agent("m:2"), cardTool("card-3"), tool("tool-4"), agent("m:5")))
        assertEquals(listOf("u:1", "steps:m:2 ×1", "card-3", "steps:tool-4 ×1", "m:5"), outline(workAfter))

        // A card this client cannot draw shows as a tool row, but it is still no step.
        val unread = rows(listOf(user("u:1"), thought("t:2"), agent("m:3"), unreadCardTool("card-4"), agent("m:5")))
        assertEquals(listOf("u:1", "steps:t:2 ×1", "m:3", "card-4", "m:5"), outline(unread))
    }

    @Test
    fun aToolCallWithACard_isNoWork_andEndsARunOfSubagentCards() {
        for (show in listOf(cardTool("show-2"), unreadCardTool("show-2"))) {
            val items = listOf(user("u:1"), card("c1"), show, card("c3"), agent("m:4"))

            assertEquals(listOf("u:1", "sa:c1", "show-2", "sa:c3", "m:4"), outline(rows(items, focus = false)))
            assertEquals(listOf("u:1", "sa:c1", "show-2", "sa:c3", "m:4"), outline(rows(items)))
        }
    }

    @Test
    fun aCard_neverFolds_andTheAgentMessageBeforeItFoldsAsWork() {
        val items = listOf(user("u:1"), agent("m:2"), card("c1"), ownedTool("c1:read", "c1"), agent("m:3"))

        assertEquals(listOf("u:1", "steps:m:2 ×1", "sa:c1", "m:3"), outline(rows(items)))
    }

    @Test
    fun cardsWithOnlyWorkBetweenThem_formOneGroupAtTheFirstCard() {
        val items = listOf(
            user("u:1"), card("c1"), tool("tool-2"), card("c2"), thought("t:3"), card("c3"), agent("m:4"), card("c4"),
        )

        assertEquals(
            listOf("u:1", "subagents:sa:c1 [sa:c1 sa:c2 sa:c3]", "tool-2", "t:3", "m:4", "sa:c4"),
            outline(rows(items, focus = false)),
        )
        // The agent message folds: the card after it counts as work.
        assertEquals(
            listOf("u:1", "subagents:sa:c1 [sa:c1 sa:c2 sa:c3]", "steps:tool-2 ×3", "sa:c4"),
            outline(rows(items)),
        )
    }

    @Test
    fun aCardThatNeedsTheUser_staysOutOfItsGroup_andAGroupOpensOnlyOnRequest() {
        val items = listOf(
            card("c1"), card("c2", state = "requires_action"), card("c3"), card("c4"), ownedTool("c4:run", "c4"),
        )
        val group = subagentGroupKey("sa:c1")

        val opened = rows(items, waiting = setOf("c4:run"), open = setOf(group))

        assertEquals(listOf("$group [sa:c1 sa:c3]", "sa:c2", "sa:c4"), outline(opened))
        assertEquals(true, (opened.first() as ChatTimelineRow.Subagents).open)
        assertEquals(false, (rows(items, waiting = setOf("c4:run")).first() as ChatTimelineRow.Subagents).open)
    }

    @Test
    fun cardsShowOnTheirOwn_whenFewerThanTwoAreCalm_countingANestedRequest() {
        val items = listOf(card("c1"), card("c2"), card("c3", "c2"), ownedTool("c3:run", "c3"))

        assertEquals(listOf("sa:c1", "sa:c2"), outline(rows(items, waiting = setOf("c3:run"))))
    }

    @Test
    fun aGroup_listsTheCardsStillWorkingFirst_andTheFinishedOnesLast_eachInLaunchOrder() {
        val items = listOf(card("c1", state = "idle"), card("c2"), card("c3", state = "idle"), card("c4"))

        assertEquals(listOf("subagents:sa:c1 [sa:c2 sa:c4 sa:c1 sa:c3]"), outline(rows(items)))
    }

    @Test
    fun resultPreview_isTheFirstTextLineWithoutMarkdownMarks() {
        assertEquals("Found the login handler", subagentResultPreview("\n## **Found** the `login` handler\nmore"))
        assertEquals("one item", subagentResultPreview("---\n- one item"))
        assertNull(subagentResultPreview("  \n"))
        assertNull(subagentResultPreview(null))
    }
}
