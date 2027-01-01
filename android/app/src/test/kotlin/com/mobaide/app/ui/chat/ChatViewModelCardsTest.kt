package com.mobaide.app.ui.chat

import androidx.lifecycle.SavedStateHandle
import androidx.lifecycle.ViewModelStore
import app.cash.turbine.test
import com.mobaide.app.data.auth.SessionManager
import com.mobaide.app.data.chat.ChatCardValue
import com.mobaide.app.data.chat.ChatCardViewState
import com.mobaide.app.data.chat.ChatItem
import com.mobaide.app.data.chat.ChatProtocol
import com.mobaide.app.data.chat.ChatSessionCache
import com.mobaide.app.data.network.WebSocketConnection
import com.mobaide.app.data.network.WsEvent
import com.mobaide.app.data.network.dto.SessionResponse
import com.mobaide.app.data.repository.SessionRepository
import com.mobaide.app.notifications.AppForegroundTracker
import com.mobaide.app.notifications.ForegroundSessionTracker
import com.mobaide.app.testing.MainDispatcherRule
import io.mockk.coEvery
import io.mockk.every
import io.mockk.mockk
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okio.ByteString
import okio.ByteString.Companion.toByteString
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * Taps on a rich-answer card in [ChatViewModel] (iOS `ChatSessionModelCardTests`):
 * a tap sends one normal `prompt` with the card's action message and turns
 * the card off in this view; a refused or lost tap, or a queued tap that this
 * client removes, turns it on again. The socket is a fake that records `'c'`
 * commands and pushes `'a'` frames.
 */
@OptIn(ExperimentalCoroutinesApi::class)
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class ChatViewModelCardsTest {

    @get:Rule
    val mainDispatcherRule = MainDispatcherRule()

    private val socketEvents = MutableSharedFlow<WsEvent>(replay = 1, extraBufferCapacity = 100)
    private val sent = mutableListOf<JsonObject>()

    private val connection = mockk<WebSocketConnection>(relaxed = true) {
        every { events } returns socketEvents
        every { sendBinary(any()) } answers {
            sent += Json.parseToJsonElement(firstArg<ByteString>().substring(1).utf8()).jsonObject
            true
        }
    }

    private val session = SessionResponse(session_id = "chat-1", state = "running", created_at = "2026-12-21T00:00:00Z")

    private val sessionRepository = mockk<SessionRepository> {
        every { createSessionIoConnection("chat-1") } returns connection
        every { observeSessionList() } returns MutableStateFlow(listOf(session))
        every { observeSessionsSynced() } returns MutableStateFlow(true)
        coEvery { listSessions() } returns listOf(session)
    }

    private val chatCache = mockk<ChatSessionCache>(relaxed = true).also { cache ->
        every { cache.get(any()) } returns null
    }

    private fun createViewModel(cache: ChatSessionCache = chatCache): ChatViewModel =
        ChatViewModel(
            savedStateHandle = SavedStateHandle(mapOf("sessionId" to "chat-1")),
            forkWatcher = mockk(relaxed = true),
            sessionRepository = sessionRepository,
            customAgentTypesRepository = mockk { every { observeTypes() } returns MutableStateFlow(emptyList()) },
            templatesRepository = mockk(relaxed = true),
            foregroundSessionTracker = ForegroundSessionTracker(),
            appForegroundTracker = AppForegroundTracker(),
            attentionNotifier = mockk(relaxed = true),
            chatCache = cache,
            imageEncoder = mockk(relaxed = true),
            reviewPromptCoordinator = mockk(relaxed = true),
            preferencesStore = mockk { every { chatFocusView } returns flowOf(true) },
        )

    private suspend fun emitFrame(json: String) {
        socketEvents.emit(
            WsEvent.Binary(byteArrayOf(ChatProtocol.TYPE_FRAME).plus(json.toByteArray(Charsets.UTF_8)).toByteString()),
        )
    }

    private fun snapshot(epoch: String, state: String): String =
        """{"t":"snapshot","epoch":"$epoch","seq":1,"truncated":false,"state":{$state},"items":[$CARD_ITEM]}"""

    /** A live chat whose snapshot holds the card item and the state [state] (without braces). */
    private suspend fun openWithCard(state: String, cache: ChatSessionCache = chatCache): ChatViewModel {
        val vm = createViewModel(cache)
        socketEvents.emit(WsEvent.Connected)
        emitFrame(snapshot("e1", state))
        vm.uiState.first { ui -> ui.live && ui.items.any { (it as? ChatItem.Tool)?.card != null } }
        return vm
    }

    private fun commands(op: String): List<JsonObject> = sent.filter { it["op"]?.jsonPrimitive?.content == op }

    private suspend fun answerLast(op: String, ok: Boolean, rest: String = "") {
        val id = commands(op).last()["id"]!!.jsonPrimitive.content
        emitFrame("""{"t":"result","id":"$id","ok":$ok$rest}""")
    }

    private fun ChatViewModel.card(): ChatCardViewState = uiState.value.cards[ITEM] ?: ChatCardViewState.EMPTY

    /** Leaves the screen the way navigation does: the store clears its view model. */
    private fun ChatViewModel.leave() = ViewModelStore().also { it.put("chat", this) }.clear()

    /** The app-wide cache, with the app on the connected agent. */
    private fun connectedCache() = ChatSessionCache(
        mockk<SessionManager> { every { authState } returns MutableStateFlow(SessionManager.AuthState.FullyConnected) },
    )

    @Test
    fun aChatOpenedAgain_keepsItsSentCardAndTheUsersValues_untilTheCacheIsCleared() = runTest {
        val cache = connectedCache()
        val first = openWithCard(""""status":"ready"""", cache)
        first.setCardValue(ITEM, "planet", ChatCardValue.Choices(listOf("mars")))
        assertTrue(first.sendCardAction(ITEM, "pick"))
        answerLast("prompt", ok = true)
        runCurrent()
        first.leave()

        val second = createViewModel(cache)

        val restored = second.card()
        assertTrue("a sent card stays off", restored.sent)
        assertEquals(ChatCardValue.Choices(listOf("mars")), restored.values["planet"])
        socketEvents.emit(WsEvent.Connected)
        emitFrame(snapshot("e1", """"status":"ready""""))
        second.uiState.first { it.live }
        assertFalse(second.sendCardAction(ITEM, "pick"))
        assertTrue(second.card().sent)
        assertEquals(1, commands("prompt").size)
        second.leave()

        cache.clear()

        assertEquals(emptyMap<String, ChatCardViewState>(), cache.cards("chat-1"))
        assertEquals(emptyMap<String, ChatCardViewState>(), createViewModel(cache).uiState.value.cards)
    }

    @Test
    fun aTap_sendsTheCardsMessageOnce_andARefusedTapTurnsTheCardOnAgain() = runTest {
        val vm = openWithCard(""""status":"ready"""")
        vm.setCardValue(ITEM, "planet", ChatCardValue.Choices(listOf("mars")))
        vm.setCardValue(ITEM, "moons", ChatCardValue.Flag(true))

        vm.messages.test {
            assertTrue(vm.sendCardAction(ITEM, "pick"))
            assertFalse("a second tap sends nothing", vm.sendCardAction(ITEM, "pick"))
            vm.setCardValue(ITEM, "moons", ChatCardValue.Flag(false))

            assertTrue(vm.card().sent)
            assertEquals(listOf("Pick\nPlanet: Mars\nShow moons: Yes"), commands("prompt").map { it["text"]!!.jsonPrimitive.content })

            answerLast("prompt", ok = false, rest = ""","error":"The agent is busy"""")

            assertEquals("The agent is busy", awaitItem())
        }
        val card = vm.uiState.first { it.cards[ITEM]?.sent == false }.cards.getValue(ITEM)
        assertEquals("the inputs stay as the user left them", ChatCardValue.Choices(listOf("mars")), card.values["planet"])
        assertEquals("a sent card takes no edits", ChatCardValue.Flag(true), card.values["moons"])
        assertEquals(1, commands("prompt").size)
    }

    @Test
    fun aQueuedTap_turnsTheCardOnAgainWhenThisClientRemovesIt_butNotAfterTheAgentRestarted() = runTest {
        val vm = openWithCard(""""status":"running"""")

        assertTrue(vm.sendCardAction(ITEM, "pick"))
        answerLast("prompt", ok = true, rest = ""","data":{"queued":true,"queue_id":"q:3"}""")
        vm.uiState.first { it.cards[ITEM]?.queueId == "q:3" }
        emitFrame(
            """{"t":"events","epoch":"e1","seq":2,"events":[{"type":"state","seq":2,""" +
                """"patch":{"queue":[{"id":"q:3","text":"Pick","images":0}]}}]}""",
        )
        vm.uiState.first { ui -> ui.state.queue.map { it.id } == listOf("q:3") }
        assertTrue(vm.card().sent)

        vm.dequeue("q:3")
        answerLast("dequeue", ok = true)

        val reopened = vm.uiState.first { it.cards[ITEM]?.sent == false }.cards.getValue(ITEM)
        assertNull(reopened.queueId)

        assertTrue(vm.sendCardAction(ITEM, "pick"))
        answerLast("prompt", ok = true, rest = ""","data":{"queued":true,"queue_id":"q:1"}""")
        vm.uiState.first { it.cards[ITEM]?.queueId == "q:1" }
        // A restarted agent counts its queue ids from q:1 again: this q:1 is another message.
        emitFrame(snapshot("e2", """"status":"running","queue":[{"id":"q:1","text":"Other","images":0}]"""))
        vm.uiState.first { it.cards[ITEM]?.queueId == null }
        vm.dequeue("q:1")
        answerLast("dequeue", ok = true)
        vm.uiState.first { "q:1" !in it.queueBusy }

        assertTrue("removing another message keeps the card off", vm.card().sent)
    }

    @Test
    fun aLostTap_turnsTheCardOnAgain_andAChatThatCannotReachTheAgentTakesNoTap() = runTest {
        val vm = openWithCard(""""status":"ready"""")

        vm.messages.test {
            assertTrue(vm.sendCardAction(ITEM, "pick"))
            socketEvents.emit(WsEvent.Disconnected)

            assertEquals("The connection dropped. Check that the message was sent.", awaitItem())
        }
        vm.uiState.first { !it.live }
        assertFalse(vm.card().sent)

        assertFalse(vm.sendCardAction(ITEM, "pick"))

        assertFalse(vm.card().sent)
        assertEquals(1, commands("prompt").size)
    }

    private companion object {
        const val ITEM = "toolu_c3"

        val CARD_ITEM = """{"id":"toolu_c3","type":"tool","title":"Pick a planet","kind":"other",""" +
            """"status":"completed","subtitle":null,"locations":[],"input":null,""" +
            """"content":[{"type":"text","text":"Pick a planet: Mercury, Venus or Mars."}],""" +
            """"card":{"version":"1.0","catalogId":"mobaide.com:cards.v1","title":"Pick a planet","components":[""" +
            """{"id":"root","component":"Column","children":["planet","moons","pick"]},""" +
            """{"id":"planet","component":"ChoicePicker","label":"Planet","variant":"mutuallyExclusive","options":[""" +
            """{"label":"Mercury","value":"mercury"},{"label":"Venus","value":"venus"},{"label":"Mars","value":"mars"}],""" +
            """"value":{"@path":"/planet"}},""" +
            """{"id":"moons","component":"CheckBox","label":"Show moons","value":{"@path":"/moons"}},""" +
            """{"id":"pick","component":"Button","label":"Pick"}],"dataModel":{}}}"""
    }
}
