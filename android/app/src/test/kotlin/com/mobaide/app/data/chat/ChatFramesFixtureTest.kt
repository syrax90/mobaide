package com.mobaide.app.data.chat

import com.mobaide.app.testing.ProtocolFixtures
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.add
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import kotlinx.serialization.json.putJsonArray
import okio.Buffer
import okio.ByteString
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The Android arm of `tests/protocol_fixtures/frames/chat_frames.json`: every
 * golden command rebuilt through [ChatProtocol]'s builders, and every golden
 * agent frame decoded by [ChatProtocol.decode] and applied with
 * [ChatTimelineReducer], as the web and iOS clients do with the same file.
 */
class ChatFramesFixtureTest {

    @Serializable
    private data class CommandCase(val name: String, val command: JsonObject)

    @Serializable
    private data class ServerCase(val name: String, val frame: JsonObject)

    @Serializable
    private data class Fixture(val commands: List<CommandCase>, val server: List<ServerCase>)

    private val fixture: Fixture = ProtocolFixtures.load("frames/chat_frames.json")

    private val epoch = "9f3a1c2b7d4e"

    private val builders: Map<String, (String) -> JsonObject> = mapOf(
        "sync_fresh" to { id -> sync(id, ChatTimelineReducer().onOpen()) },
        "sync_resume" to { id -> sync(id, loaded().onOpen()) },
        "prompt_text" to { id -> ChatProtocol.prompt(id, "Fix the failing test", emptyList()) },
        "prompt_with_image" to { id ->
            ChatProtocol.prompt(id, "What is on this screen?", listOf(ChatImagePayload("image/png", "iVBORw0KGgo=")))
        },
        "prompt_with_mentions" to { id ->
            ChatProtocol.prompt(id, "Explain @src/app.py and @docs/", emptyList(), listOf("src/app.py", "docs/"))
        },
        "cancel" to { id -> ChatProtocol.cancel(id) },
        "set_config_select" to { id -> ChatProtocol.setConfig(id, "model", JsonPrimitive("sonnet")) },
        "set_config_boolean" to { id -> ChatProtocol.setConfig(id, "fast", JsonPrimitive(true)) },
        "respond_permission" to { id -> ChatProtocol.respondPermission(id, "r:9", "allow") },
        "respond_form_accept" to { id ->
            ChatProtocol.respondForm(
                id,
                "r:12",
                "accept",
                buildJsonObject {
                    put("framework", "vue")
                    putJsonArray("extras") { add("lint") }
                    put("strict", false)
                },
            )
        },
        "respond_form_decline" to { id -> ChatProtocol.respondForm(id, "r:12", "decline", null) },
        "dequeue" to { id -> ChatProtocol.dequeue(id, "q:14") },
        "restart" to { id -> ChatProtocol.restart(id) },
        "steer" to { id -> ChatProtocol.steer(id, "q:14") },
        "sign_in_start" to { id -> ChatProtocol.signInStart(id, "claude_ai") },
        "sign_in_submit" to { id -> ChatProtocol.signInSubmit(id, "ab12-cd34") },
        "sign_in_cancel" to { id -> ChatProtocol.signInCancel(id) },
        "new_conversation" to { id -> ChatProtocol.newConversation(id) },
        "cancel_subagent" to { id -> ChatProtocol.cancelSubagent(id, "sess-7f2a-agent-1") },
        "fork_chat" to { id -> ChatProtocol.fork(id, null) },
        "fork_at_answer" to { id -> ChatProtocol.fork(id, "m:4") },
    )

    private fun sync(id: String, request: ChatSyncRequest): JsonObject = when (request) {
        ChatSyncRequest.Snapshot -> ChatProtocol.sync(id, null, null)
        is ChatSyncRequest.Resume -> ChatProtocol.sync(id, request.epoch, request.afterSeq)
    }

    private fun agentBytes(frame: JsonObject): ByteString =
        Buffer().writeByte(ChatProtocol.TYPE_FRAME.toInt()).writeUtf8(frame.toString()).readByteString()

    private fun server(name: String): ChatFrame {
        val case = fixture.server.firstOrNull { it.name == name } ?: error("no server case $name")
        return ChatProtocol.decode(agentBytes(case.frame)) ?: error("$name did not decode")
    }

    private fun snapshot(): ChatFrame.Snapshot = server("snapshot_full") as ChatFrame.Snapshot

    private fun batch(): ChatFrame.Events = server("events_batch") as ChatFrame.Events

    private fun loaded(): ChatTimelineReducer = ChatTimelineReducer().apply { apply(snapshot()) }

    @Test
    fun everyGoldenCommand_hasABuilder() {
        assertEquals(builders.keys.sorted(), fixture.commands.map { it.name }.sorted())
    }

    @Test
    fun everyGoldenCommand_isEncodedByTheBuilders() {
        for (case in fixture.commands) {
            val id = (case.command["id"] as JsonPrimitive).content
            val build = builders[case.name] ?: error("no builder for ${case.name}")
            val bytes = ChatProtocol.encode(build(id))

            assertEquals(case.name, ChatProtocol.TYPE_COMMAND, bytes[0])
            assertEquals(case.name, case.command, Json.parseToJsonElement(bytes.substring(1).utf8()))
        }
    }

    @Test
    fun everyServerFrame_decodes() {
        for (case in fixture.server) {
            assertNotNull(case.name, ChatProtocol.decode(agentBytes(case.frame)))
        }
    }

    @Test
    fun snapshot_decodesItemsAndState() {
        val frame = snapshot()
        assertEquals(epoch, frame.epoch)
        assertEquals(41L, frame.seq)
        assertFalse(frame.truncated)
        assertEquals(
            listOf(
                ChatItem.User::class,
                ChatItem.Thought::class,
                ChatItem.Agent::class,
                ChatItem.Tool::class,
                ChatItem.Tool::class,
                ChatItem.Notice::class,
                ChatItem.Compaction::class,
                ChatItem.TurnEnd::class,
                ChatItem.Error::class,
            ),
            frame.items.map { it::class },
        )
        assertEquals(listOf(ChatAttachment(isImage = true, label = "Image")), (frame.items[0] as ChatItem.User).attachments)
        val edit = frame.items[3] as ChatItem.Tool
        assertEquals("edit", edit.kind)
        assertEquals(listOf(ChatLocation("/home/user/proj/login.py", 12)), edit.locations)
        val diff = edit.content.single() as ChatContentPart.Diff
        assertEquals(1 to 1, diff.added to diff.removed)
        assertEquals(ChatItem.TurnEnd("end:6", "cancelled", "Stopped"), frame.items[7])

        val state = loaded().timeline!!.state
        assertEquals(ChatStatus.RUNNING, state.status)
        assertEquals("Claude Agent", state.agent?.title)
        assertEquals(
            listOf(Triple("mode", false, "default"), Triple("model", false, "opus"), Triple("fast", true, null)),
            state.config.map { Triple(it.id, it.isBoolean, it.selectValue) },
        )
        assertFalse(state.config.last().boolValue)
        assertEquals(listOf("review", "compact"), state.commands.map { it.name })
        assertEquals(ChatUsage(used = 53_000, size = 200_000, cost = ChatCost(0.045, "USD")), state.usage)
        assertEquals(listOf("completed", "in_progress", "pending"), state.plan.map { it.status })
        val permission = state.requests[0] as ChatRequest.Permission
        assertEquals("toolu_02", permission.toolCallId)
        assertEquals(listOf("allow", "always", "reject"), permission.options.map { it.id })
        val form = state.requests[1] as ChatRequest.Form
        assertNull(form.toolCallId)
        assertEquals(
            listOf(
                ChatFieldType.Select,
                ChatFieldType.MultiSelect,
                ChatFieldType.Text,
                ChatFieldType.Boolean,
                ChatFieldType.Integer,
            ),
            form.fields.map { it.type },
        )
        assertEquals(listOf(ChatQueuedMessage("q:14", "Also update the README", 0)), state.queue)
        assertTrue(state.promptImages)
        assertTrue(state.promptMentions)
        assertTrue(state.steering)
        assertTrue(state.newConversation)
    }

    @Test
    fun eventsBatch_appliesOnTopOfTheSnapshot() {
        val reducer = loaded()

        val reduction = reducer.apply(batch())

        assertNull(reduction.sync)
        assertTrue(reduction.stateChanged)
        val timeline = reducer.timeline!!
        assertEquals(45L, timeline.seq)
        assertEquals(snapshot().items.size + 2, timeline.items.size)
        assertEquals(ChatItem.Agent("m:8", "Done: the tests pass."), timeline.items.single { it.id == "m:8" })
        assertEquals(ToolStatus.IN_PROGRESS, (timeline.items.last() as ChatItem.Tool).status)
        assertEquals(ChatStatus.READY, timeline.state.status)
        assertNull(timeline.state.turnStartedAt)
        assertEquals(emptyList<ChatRequest>(), timeline.state.requests)
        assertEquals(1, timeline.state.queue.size)

        val ack = reducer.apply(server("events_empty_ack") as ChatFrame.Events)

        assertEquals(ChatReduction.NONE, ack)
        assertSame(timeline, reducer.timeline)
    }

    @Test
    fun removeEvents_dropTheItemIgnoreAnUnknownIdAndKeepLaterEventsOnTheRightItem() {
        val reducer = loaded().apply { apply(batch()) }
        val before = reducer.timeline!!.items.size

        val reduction = reducer.apply(server("events_remove") as ChatFrame.Events)

        assertNull(reduction.sync)
        assertTrue(reduction.changed)
        val timeline = reducer.timeline!!
        assertEquals(48L, timeline.seq)
        assertEquals(before - 1, timeline.items.size)
        assertFalse(timeline.items.any { it.id == "n:5" })
        assertEquals(
            ChatItem.Agent("m:8", "Done: the tests pass. All green."),
            timeline.items.single { it.id == "m:8" },
        )
    }

    @Test
    fun syncRules_onTheGoldenFrames() {
        assertEquals(ChatSyncRequest.Resume(epoch, 41), loaded().onOpen())

        val replayed = loaded().apply { apply(batch()) }
        assertEquals(ChatReduction.NONE, replayed.apply(batch()))
        assertEquals(45L, replayed.timeline!!.seq)

        val gapped = loaded()
        val gap = gapped.apply(batch().copy(events = batch().events.drop(1)))
        assertEquals(ChatSyncRequest.Resume(epoch, 41), gap.sync)
        assertEquals(41L, gapped.timeline!!.seq)

        val otherEpoch = loaded()
        assertEquals(ChatSyncRequest.Snapshot, otherEpoch.apply(batch().copy(epoch = "other")).sync)
        assertEquals(snapshot().items, otherEpoch.timeline!!.items)
    }

    @Test
    fun signInEvents_decodeBothStages() {
        val reducer = loaded().apply {
            apply(batch())
            apply(server("events_remove") as ChatFrame.Events)
        }
        val frame = server("events_sign_in") as ChatFrame.Events

        assertNull(reducer.apply(frame.copy(seq = 49, events = frame.events.take(1))).sync)
        val choose = reducer.timeline!!.state.requests.single() as ChatRequest.SignIn
        assertEquals("Sign in to Claude Code", choose.title)
        assertEquals("choose", choose.stage)
        assertFalse(choose.waiting)
        assertEquals(listOf("claude_ai", "console"), choose.methods.map { it.id })
        assertNull(choose.url)
        assertNull(choose.userCode)
        assertNull(choose.input)
        assertFalse(choose.busy)
        assertNull(choose.error)

        val reduction = reducer.apply(frame)

        assertNull(reduction.sync)
        assertEquals(50L, reducer.timeline!!.seq)
        val waiting = reducer.timeline!!.state.requests.single() as ChatRequest.SignIn
        assertEquals(
            ChatRequest.SignIn(
                id = "sign-in",
                toolCallId = null,
                title = "Sign in to Codex",
                text = "Open the sign-in page, sign in to ChatGPT and enter the code below. " +
                    "The chat continues when you are done.",
                stage = "waiting",
                methods = listOf(
                    ChatSignInMethod("chatgpt", "ChatGPT account", "Plus, Pro, Business or Enterprise plan"),
                    ChatSignInMethod("api_key", "OpenAI API key", "API usage billing"),
                ),
                url = "https://auth.openai.com/codex/device",
                userCode = "CIQN-Y66ME",
                input = ChatSignInInput("Code from the sign-in page", secret = false),
                busy = true,
                error = "That code did not work. Try again.",
            ),
            waiting,
        )
        assertTrue(waiting.waiting)
    }

    @Test
    fun backgroundWork_staysUntilAPatchClearsIt() {
        val reducer = loaded().apply {
            apply(batch())
            apply(server("events_remove") as ChatFrame.Events)
            apply(server("events_sign_in") as ChatFrame.Events)
        }
        assertEquals(ChatBackgroundWork.WORKING, reducer.timeline!!.state.background)

        val reduction = reducer.apply(server("events_background_cleared") as ChatFrame.Events)

        assertNull(reduction.sync)
        val timeline = reducer.timeline!!
        assertEquals(51L, timeline.seq)
        assertEquals(ChatStatus.RUNNING, timeline.state.status)
        assertNull(timeline.state.background)
    }

    @Test
    fun limitWait_staysUntilAPatchClearsIt() {
        val reducer = loaded().apply {
            apply(batch())
            apply(server("events_remove") as ChatFrame.Events)
            apply(server("events_sign_in") as ChatFrame.Events)
            apply(server("events_background_cleared") as ChatFrame.Events)
        }

        val reduction = reducer.apply(server("events_limit_wait") as ChatFrame.Events)

        assertNull(reduction.sync)
        val waiting = reducer.timeline!!
        assertEquals(53L, waiting.seq)
        assertEquals(
            listOf(ChatQueuedMessage("q:20", "Continue from where you stopped. The usage limit has reset.", 0)),
            waiting.state.queue,
        )
        assertEquals(
            ChatLimitWait("q:20", "2026-11-07T17:00:00+00:00", "2026-11-07T17:01:00+00:00", "five_hour"),
            waiting.state.limitWait,
        )

        reducer.apply(server("events_limit_wait_cleared") as ChatFrame.Events)

        val cleared = reducer.timeline!!
        assertEquals(54L, cleared.seq)
        assertEquals(emptyList<ChatQueuedMessage>(), cleared.state.queue)
        assertNull(cleared.state.limitWait)
    }

    @Test
    fun subagentEvents_addACardItsToolCallAndANestedCard_thenEndTheCard() {
        val reducer = loaded().apply {
            apply(batch())
            for (name in listOf(
                "events_remove",
                "events_sign_in",
                "events_background_cleared",
                "events_limit_wait",
                "events_limit_wait_cleared",
            )) {
                apply(server(name) as ChatFrame.Events)
            }
        }

        val reduction = reducer.apply(server("events_subagent_running") as ChatFrame.Events)

        assertNull(reduction.sync)
        val running = reducer.timeline!!
        assertEquals(57L, running.seq)
        assertEquals(
            ChatItem.Subagent(
                id = "sa:sess-7f2a-agent-1",
                subagentId = "sess-7f2a-agent-1",
                parentSubagentId = null,
                title = "Find the login code",
                description = "Explore",
                task = "Find where the login handler checks the user.",
                state = SubagentState.RUNNING,
                stopReason = null,
                result = null,
                canCancel = true,
                plan = listOf(
                    ChatPlanEntry("Find the handler", "completed", "medium"),
                    ChatPlanEntry("Check the user test", "in_progress", "medium"),
                ),
            ),
            running.items.single { it.id == "sa:sess-7f2a-agent-1" },
        )
        val tool = running.items.single { it.id == "sess-7f2a-agent-1:toolu_07" } as ChatItem.Tool
        assertEquals("sess-7f2a-agent-1", tool.subagentId)
        val nested = running.items.single { it.id == "sa:sess-7f2a-agent-2" } as ChatItem.Subagent
        assertEquals("sess-7f2a-agent-1", nested.parentSubagentId)
        assertEquals(SubagentState.REQUIRES_ACTION, nested.state)
        assertFalse(nested.canCancel)

        reducer.apply(server("events_subagent_done") as ChatFrame.Events)

        val done = reducer.timeline!!
        assertEquals(58L, done.seq)
        assertEquals(running.items.size, done.items.size)
        val card = done.items.single { it.id == "sa:sess-7f2a-agent-1" } as ChatItem.Subagent
        assertEquals(SubagentState.IDLE, card.state)
        assertEquals("end_turn", card.stopReason)
        assertEquals("The login handler checks the user in login.py, line 12.", card.result)
        assertFalse(card.canCancel)
        assertEquals(emptyList<ChatPlanEntry>(), card.plan)
    }

    @Test
    fun promptSuggestions_decode_andTheTurnStartWithdrawsThem() {
        val reducer = loaded().apply {
            apply(batch())
            for (name in listOf(
                "events_remove",
                "events_sign_in",
                "events_background_cleared",
                "events_limit_wait",
                "events_limit_wait_cleared",
                "events_subagent_running",
                "events_subagent_done",
            )) {
                apply(server(name) as ChatFrame.Events)
            }
        }
        val frame = server("events_prompt_suggestions") as ChatFrame.Events

        val offered = frame.events.first() as ChatEvent.StatePatch
        assertEquals(listOf("Run the tests and fix what breaks"), ChatJson.state(offered.patch).promptSuggestions)
        val reduction = reducer.apply(frame)

        assertNull(reduction.sync)
        val started = reducer.timeline!!
        assertEquals(60L, started.seq)
        assertEquals(ChatStatus.RUNNING, started.state.status)
        assertEquals(emptyList<String>(), started.state.promptSuggestions)
    }

    @Test
    fun forkEvents_offerTheForksAndMarkTheAnswer_andTheResultNamesTheNewSession() {
        val reducer = loaded()
        // The snapshot is from an agent without fork: it offers none.
        assertFalse(reducer.timeline!!.state.forkChat)
        assertFalse(reducer.timeline!!.state.forkAtAnswer)
        assertFalse((reducer.timeline!!.items.single { it.id == "m:3" } as ChatItem.Agent).forkPoint)
        reducer.apply(batch())
        for (name in listOf(
            "events_remove",
            "events_sign_in",
            "events_background_cleared",
            "events_limit_wait",
            "events_limit_wait_cleared",
            "events_subagent_running",
            "events_subagent_done",
            "events_prompt_suggestions",
        )) {
            reducer.apply(server(name) as ChatFrame.Events)
        }

        val reduction = reducer.apply(server("events_fork") as ChatFrame.Events)

        assertNull(reduction.sync)
        val timeline = reducer.timeline!!
        assertEquals(62L, timeline.seq)
        assertTrue(timeline.state.forkChat)
        assertTrue(timeline.state.forkAtAnswer)
        assertEquals(
            ChatItem.Agent("m:4", "Fixed: the token is now checked before the redirect.", forkPoint = true),
            timeline.items.single { it.id == "m:4" },
        )

        val data = (server("result_fork") as ChatFrame.Result).data!!
        val forked = ChatProtocol.forkResult(data)!!
        assertEquals("5e0c7a9b21f4", forked.sessionId)
        assertEquals("5e0c7a9b21f4", forked.session?.session_id)
        assertTrue(forked.session!!.isChat)
        // A row of another session is not the new one's: the client opens the id alone.
        val row = data["session"] as JsonObject
        val otherRow = JsonObject(data + ("session" to JsonObject(row + ("session_id" to JsonPrimitive("other")))))
        assertEquals(ChatForkResult("5e0c7a9b21f4", null), ChatProtocol.forkResult(otherRow))
        assertNull(ChatProtocol.forkResult(JsonObject(mapOf("session" to row))))
    }

    @Test
    fun retry_staysUntilAPatchClearsIt() {
        val reducer = loaded().apply {
            apply(batch())
            for (name in listOf(
                "events_remove",
                "events_sign_in",
                "events_background_cleared",
                "events_limit_wait",
                "events_limit_wait_cleared",
                "events_subagent_running",
                "events_subagent_done",
                "events_prompt_suggestions",
                "events_fork",
            )) {
                apply(server(name) as ChatFrame.Events)
            }
        }

        val reduction = reducer.apply(server("events_retry") as ChatFrame.Events)

        assertNull(reduction.sync)
        val waiting = reducer.timeline!!
        assertEquals(63L, waiting.seq)
        assertEquals(
            ChatRetry(2, "2026-11-07T17:05:00+00:00", ChatRetry.RATE_LIMIT, "Rate limit exceeded"),
            waiting.state.retry,
        )

        reducer.apply(server("events_retry_cleared") as ChatFrame.Events)

        val cleared = reducer.timeline!!
        assertEquals(64L, cleared.seq)
        assertNull(cleared.state.retry)
    }

    @Test
    fun planUsage_staysUntilAPatchClearsIt() {
        val reducer = loaded().apply {
            apply(batch())
            for (name in listOf(
                "events_remove",
                "events_sign_in",
                "events_background_cleared",
                "events_limit_wait",
                "events_limit_wait_cleared",
                "events_subagent_running",
                "events_subagent_done",
                "events_prompt_suggestions",
                "events_fork",
                "events_retry",
                "events_retry_cleared",
            )) {
                apply(server(name) as ChatFrame.Events)
            }
        }
        assertEquals(emptyList<ChatPlanMeter>(), reducer.timeline!!.state.planUsage)

        val reduction = reducer.apply(server("events_plan_usage") as ChatFrame.Events)

        assertNull(reduction.sync)
        val shown = reducer.timeline!!
        assertEquals(65L, shown.seq)
        assertEquals(
            listOf(
                ChatPlanMeter("5-hour limit", 91, 300, ChatPlanLevel.Warning, "2026-11-07T17:00:00+00:00"),
                ChatPlanMeter("Weekly limit", 64, 10_080, ChatPlanLevel.Ok, "2026-11-10T09:00:00+00:00"),
                ChatPlanMeter("Opus weekly", 0, 10_080, ChatPlanLevel.Ok, null),
            ),
            shown.state.planUsage,
        )

        reducer.apply(server("events_plan_usage_cleared") as ChatFrame.Events)

        val cleared = reducer.timeline!!
        assertEquals(66L, cleared.seq)
        assertEquals(emptyList<ChatPlanMeter>(), cleared.state.planUsage)
    }

    @Test
    fun cardEvents_drawTheGoldenCard_ignoreUnknownKeys_andKeepTheTextVersionOfARefusedCall() {
        val reducer = loaded().apply {
            apply(batch())
            for (name in listOf(
                "events_remove",
                "events_sign_in",
                "events_background_cleared",
                "events_limit_wait",
                "events_limit_wait_cleared",
                "events_subagent_running",
                "events_subagent_done",
                "events_prompt_suggestions",
                "events_fork",
                "events_retry",
                "events_retry_cleared",
            )) {
                apply(server(name) as ChatFrame.Events)
            }
        }

        val reduction = reducer.apply(server("events_card") as ChatFrame.Events)

        assertNull(reduction.sync)
        assertEquals(66L, reducer.timeline!!.seq)
        val call = reducer.timeline!!.items.single { it.id == "toolu_c1" } as ChatItem.Tool
        val card = call.card
        assertNotNull("the golden card is drawn", card)
        assertEquals("Release check", card!!.title)
        assertEquals(
            listOf("head", "summary", "stats", "box", "rule", "fails", "next", "notify", "note", "go"),
            card.root.children.map { it.block.id },
        )
        assertEquals("the first 14 blocks of the catalog are drawn", 18, card.blocks.size)
        assertEquals(
            14,
            card.blocks.values.map { it::class }.toSet().size,
        )
        assertEquals(ChatCardBlock.Stat("passed", null, "128", "Passed", ChatCardTone.Ok), card.blocks["passed"])
        assertEquals(ChatCardAccessibility(label = "Warning", description = null), card.blocks["docs_icon"]?.accessibility)
        assertEquals(ChatCardValue.Choices(listOf("fix")), card.startValue("next"))
        assertEquals(ChatCardValue.Text(""), card.startValue("note"))
        assertEquals(
            "Release check: 128 tests passed, 2 failed (test_login on Windows, test_upload).\n" +
                "The docs are out of date.\nNext step: fix the failures or ship anyway.",
            call.cardText,
        )

        reducer.apply(server("events_card_unknown_fields") as ChatFrame.Events)

        assertEquals(67L, reducer.timeline!!.seq)
        val planet = (reducer.timeline!!.items.single { it.id == "toolu_c4" } as ChatItem.Tool).card
        assertNotNull("unknown keys are ignored", planet)
        assertEquals(ChatCardAccessibility(label = "Show the moons", description = null), planet!!.blocks["moons"]?.accessibility)
        assertEquals("Pick\nPlanet: None\nShow moons: Yes", planet.actionMessage("pick", emptyMap()))

        reducer.apply(server("events_card_failed") as ChatFrame.Events)

        assertEquals(68L, reducer.timeline!!.seq)
        val refused = reducer.timeline!!.items.single { it.id == "toolu_c2" } as ChatItem.Tool
        assertNull(refused.card)
        assertEquals(ToolStatus.FAILED, refused.status)
        assertEquals("A map of the office.", refused.cardText)
    }

    @Test
    fun aReplayedSnapshot_drawsTheCardOfItsHistory() {
        val reducer = ChatTimelineReducer().apply { apply(server("snapshot_card_replayed") as ChatFrame.Snapshot) }

        val items = reducer.timeline!!.items
        assertEquals(listOf("u:1", "toolu_c3", "m:2"), items.map { it.id })
        val card = (items[1] as ChatItem.Tool).card
        assertNotNull(card)
        assertEquals("Pick a planet", card!!.title)
        assertEquals("Pick\nPlanet: None\nShow moons: No", card.actionMessage("pick", emptyMap()))
    }

    @Test
    fun results_decode() {
        assertEquals(
            ChatFrame.Result(
                id = "c-3",
                ok = true,
                data = buildJsonObject {
                    put("queued", true)
                    put("queue_id", "q:14")
                },
                error = null,
            ),
            server("result_ok"),
        )
        assertEquals(
            ChatFrame.Result(id = "c-8", ok = false, data = null, error = "This request was already answered"),
            server("result_error"),
        )
    }

    @Test
    fun ptyReplayFramesForOlderClients_areNotChatFrames() {
        for (type in listOf('b', 'o', 'e')) {
            assertNull(ChatProtocol.decode(Buffer().writeByte(type.code).writeUtf8("A").readByteString()))
        }
    }
}
