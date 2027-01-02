package com.mobaide.app.ui.chat

import androidx.activity.ComponentActivity
import androidx.compose.foundation.layout.requiredHeight
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.SemanticsNodeInteraction
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.getUnclippedBoundsInRoot
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.test.performTextReplacement
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import com.mobaide.app.data.chat.ChatCard
import com.mobaide.app.data.chat.ChatCardViewState
import com.mobaide.app.data.chat.ChatItem
import com.mobaide.app.ui.chat.cards.CHAT_CARD_FILTER_TAG
import com.mobaide.app.ui.chat.cards.CHAT_CARD_TEXT_TOGGLE_TAG
import com.mobaide.app.ui.chat.cards.ChatCardActions
import com.mobaide.app.ui.theme.MobaideTheme
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * A card in the [ChatTimeline] that changes its height: the control the user
 * touches stays in its place (the timeline is laid out from the bottom), and
 * a filtered list leaves no empty space above the button.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33], qualifiers = "w360dp-h800dp-xxhdpi")
class ChatTimelineCardTest {

    @get:Rule
    val composeRule = createAndroidComposeRule<ComponentActivity>()

    private val listState = LazyListState()
    private var ui by mutableStateOf(ChatUiState(loaded = true, live = true))

    /** The height of the timeline; null: the whole screen. The keyboard makes it smaller, step by step. */
    private var height by mutableStateOf<Dp?>(null)

    /** Changes that the test makes one by one, each right after a layout. */
    private val steps = ArrayDeque<() -> Unit>()

    private fun setFilter(text: String) = update { it.copy(filters = mapOf("country" to text)) }

    private fun update(change: (ChatCardViewState) -> ChatCardViewState) {
        ui = ui.copy(cards = mapOf(CARD to change(ui.cards[CARD] ?: ChatCardViewState.EMPTY)))
    }

    private fun show(card: String, before: Int = 1, after: Int = 1) {
        val tool = ChatItem.Tool(
            CARD, "Card", "other", "completed", null, emptyList(), emptyList(), null,
            card = ChatCard.decode(Json.parseToJsonElement(card))!!,
        )
        ui = ui.copy(
            items = List(before) { ChatItem.User("before$it", "Question $it", emptyList()) } + tool +
                List(after) { ChatItem.Agent("after$it", "Answer $it") },
        )
        composeRule.setContent {
            LaunchedEffect(Unit) {
                snapshotFlow { listState.layoutInfo }.collect { steps.removeFirstOrNull()?.invoke() }
            }
            MobaideTheme {
                ChatTimeline(
                    ui = ui,
                    listState = listState,
                    onRestart = {},
                    modifier = height?.let { Modifier.requiredHeight(it) } ?: Modifier,
                    cardActions = ChatCardActions(
                        onValue = { _, path, value -> update { it.copy(values = it.values + (path to value)) } },
                        onTab = { _, tabsId, childId -> update { it.copy(shownTabs = it.shownTabs + (tabsId to childId)) } },
                        onFilter = { _, path, text -> update { it.copy(filters = it.filters + (path to text)) } },
                        onShowText = { _, show -> update { it.copy(showsText = show) } },
                        onPress = { _, _ -> },
                    ),
                )
            }
        }
    }

    private fun top(node: SemanticsNodeInteraction): Float = node.getUnclippedBoundsInRoot().top.value

    private fun assertStays(node: SemanticsNodeInteraction, what: String, act: () -> Unit) {
        val before = top(node)
        act()
        composeRule.waitForIdle()
        assertEquals(what, before, top(node), 1f)
    }

    /** Space that the card no longer needs is after the newest message, not under the card. */
    private fun assertAnswerIsRightBelow(button: String) {
        val card = composeRule.onNodeWithText(button).getUnclippedBoundsInRoot()
        val answer = composeRule.onNodeWithText("Answer 0").getUnclippedBoundsInRoot()
        assertTrue("the answer is right below the card", answer.top - card.bottom < 48.dp)
    }

    private fun switchTabs() {
        val short = composeRule.onNodeWithText("Short")
        val long = composeRule.onNodeWithText("Long")
        assertStays(long, "a taller tab") { long.performClick() }
        assertStays(short, "a shorter tab") { short.performClick() }
        assertAnswerIsRightBelow("Pick")
        assertStays(long, "the taller tab again") { long.performClick() }
        val toggle = composeRule.onNodeWithTag(CHAT_CARD_TEXT_TOGGLE_TAG)
        assertStays(toggle, "the text version") { toggle.performClick() }
        assertStays(toggle, "the card again") { toggle.performClick() }
    }

    @Test
    fun theTabsStay_atTheEndOfALongChat() {
        show(TABS, before = 30)
        switchTabs()
    }

    @Test
    fun theTabsStay_inAChatThatDoesNotFillTheScreen() {
        show(TABS)
        switchTabs()
    }

    @Test
    fun theTabsStay_withNewerMessagesBelow() {
        show(TABS, before = 30, after = 30)
        runBlocking { listState.scrollToItem(27) }
        switchTabs()
    }

    @Test
    fun theFilterFieldStays_andTheButtonIsRightBelowTheOptionsThatMatch() {
        show(COUNTRIES, before = 30)
        // The field is near the top of the view, the end of the card far below it.
        runBlocking { listState.scrollToItem(OLDER_ROW, -CARD_TOP) }
        val field = composeRule.onNodeWithTag(CHAT_CARD_FILTER_TAG)
        field.assertIsDisplayed()

        assertStays(field, "fewer options") { field.performTextInput("country 1") }
        assertStays(field, "one option") { field.performTextReplacement("country 17") }

        val option = composeRule.onNodeWithText("Country 17").getUnclippedBoundsInRoot()
        val button = composeRule.onNodeWithText("Choose")
        button.assertIsDisplayed()
        assertTrue("the button is right below", button.getUnclippedBoundsInRoot().top - option.bottom < 48.dp)
        assertAnswerIsRightBelow("Choose")
        assertStays(field, "all options again") { field.performTextReplacement("") }
    }

    @Test
    fun theFilterFieldStays_whenEachKeyComesRightAfterALayout() {
        show(COUNTRIES, before = 30)
        runBlocking { listState.scrollToItem(OLDER_ROW, -CARD_TOP) }
        val field = composeRule.onNodeWithTag(CHAT_CARD_FILTER_TAG)

        assertStays(field, "fast typing") {
            composeRule.runOnUiThread {
                listOf("country", "country 1", "country 17", "country 1", "", "country 2", "country 21")
                    .mapTo(steps) { { setFilter(it) } }
                setFilter("c")
            }
        }
        assertTrue("every key came", steps.isEmpty())
        assertAnswerIsRightBelow("Choose")
    }

    @Test
    fun theFilterFieldStaysInView_whenTheKeyboardOpensWhileTheUserTypes() {
        show(COUNTRIES, before = 30)
        runBlocking { listState.scrollToItem(OLDER_ROW, -1_000) }
        height = FULL_HEIGHT
        composeRule.waitForIdle()
        val field = composeRule.onNodeWithTag(CHAT_CARD_FILTER_TAG)
        val before = field.getUnclippedBoundsInRoot().top

        composeRule.runOnUiThread {
            // The view gets smaller in the same layout as a new text, and right before one.
            listOf("co" to 260.dp, "country 1" to 220.dp, "country 17" to 180.dp).forEach { (text, left) ->
                steps += { height = FULL_HEIGHT - left; setFilter(text) }
                steps += { height = FULL_HEIGHT - left + 20.dp }
                steps += { setFilter(text + " ") }
            }
            setFilter("c")
        }
        composeRule.waitForIdle()

        assertTrue("every step came", steps.isEmpty())
        field.assertIsDisplayed()
        assertTrue("the field moves no more than the view", before - field.getUnclippedBoundsInRoot().top in 0.dp..260.dp)
    }

    private companion object {
        const val CARD = "toolu_1"

        /** The row above a card with one answer below it. */
        const val OLDER_ROW = 2

        /** From the bottom of the view to the top of the card, in pixels. */
        const val CARD_TOP = 2_000

        val FULL_HEIGHT = 800.dp

        val TABS = """
            {"version":"1.0","catalogId":"mobaide.com:cards.v1","title":"Databases","components":[
              {"id":"root","component":"Column","children":["tabs","go"]},
              {"id":"tabs","component":"Tabs","tabs":[{"title":"Short","child":"short"},{"title":"Long","child":"long"}]},
              {"id":"short","component":"Text","text":"One line."},
              {"id":"long","component":"Text","text":"${List(8) { "- Point $it" }.joinToString("\\n")}"},
              {"id":"go","component":"Button","label":"Pick"}
            ]}
        """

        val COUNTRIES = """
            {"version":"1.0","catalogId":"mobaide.com:cards.v1","title":"Trip","components":[
              {"id":"root","component":"Column","children":["country","go"]},
              {"id":"country","component":"ChoicePicker","label":"Country","filterable":true,"value":{"@path":"/country"},
               "options":[${List(27) { """{"label":"Country ${it + 1}","value":"c$it"}""" }.joinToString(",")}]},
              {"id":"go","component":"Button","label":"Choose"}
            ]}
        """
    }
}
