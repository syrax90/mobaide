package com.mobaide.app.ui.chat.cards

import androidx.activity.ComponentActivity
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.test.assert
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performSemanticsAction
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.test.performTextReplacement
import androidx.compose.ui.test.performTouchInput
import androidx.compose.ui.test.swipeRight
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.unit.dp
import com.mobaide.app.data.chat.ChatCard
import com.mobaide.app.data.chat.ChatCardValue
import com.mobaide.app.data.chat.ChatCardViewState
import com.mobaide.app.testing.ProtocolFixtures
import com.mobaide.app.ui.sessions.panel.edgeSwipeToOpen
import com.mobaide.app.ui.theme.MobaideTheme
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * [ChatRichCard]: taps on its inputs give the values the action message sends
 * (one choice replaces the other, a multiple choice adds and removes, a slider
 * goes to a stop, the date and time pickers keep the wall-clock time), a drag
 * of the slider does not open the sessions drawer, only one tab is drawn, and a card whose tap was sent takes no more taps in this
 * view.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33], qualifiers = "w360dp-h800dp-xxhdpi")
class ChatRichCardTest {

    @get:Rule
    val composeRule = createAndroidComposeRule<ComponentActivity>()

    private var card = ChatCard.decode(
        Json.parseToJsonElement(
            """
            {"version":"1.0","catalogId":"mobaide.com:cards.v1","title":"Test run","components":[
              {"id":"root","component":"Column","children":["branch","tests","dry","go"]},
              {"id":"branch","component":"ChoicePicker","label":"Branch","variant":"mutuallyExclusive",
               "options":[{"label":"main","value":"main"},{"label":"dev","value":"dev"}],"value":{"@path":"/branch"}},
              {"id":"tests","component":"ChoicePicker","label":"Tests to run","variant":"multipleSelection",
               "options":[{"label":"Unit","value":"unit"},{"label":"End to end","value":"e2e"},{"label":"Lint","value":"lint"}],
               "value":{"@path":"/tests"}},
              {"id":"dry","component":"CheckBox","label":"Dry run","value":{"@path":"/dry"}},
              {"id":"go","component":"Button","label":"Run"}
            ],"dataModel":{"branch":["main"],"tests":["unit"]}}
            """,
        ),
    )!!

    @Serializable
    private data class ServerCase(val name: String, val frame: JsonObject)

    @Serializable
    private data class Frames(val server: List<ServerCase>)

    /** The golden card with the other five blocks and every option of a block. */
    private val newerCard: ChatCard by lazy {
        val frame = ProtocolFixtures.load<Frames>("frames/chat_frames.json").server.single { it.name == "events_card_more_blocks" }.frame
        val item = frame.getValue("events").jsonArray.single().jsonObject.getValue("item").jsonObject
        ChatCard.decode(item.getValue("card"))!!
    }

    private var state by mutableStateOf(ChatCardViewState.EMPTY)
    private val pressed = mutableListOf<String>()
    private var drawerOpened = 0

    private fun setContent() {
        composeRule.setContent {
            MobaideTheme(darkTheme = true) {
                Column(
                    modifier = Modifier
                        // The width it has with the inset of the gesture navigation.
                        .edgeSwipeToOpen(enabled = true, onOpen = { drawerOpened++ }, extra = 56.dp)
                        .verticalScroll(rememberScrollState()),
                ) {
                    ChatRichCard(
                        itemId = "toolu_1",
                        card = card,
                        text = "Run the unit tests on main.",
                        state = state,
                        enabled = true,
                        actions = ChatCardActions(
                            onValue = { _, path, value -> state = state.copy(values = state.values + (path to value)) },
                            onTab = { _, tabsId, childId -> state = state.copy(shownTabs = state.shownTabs + (tabsId to childId)) },
                            onFilter = { _, path, text -> state = state.copy(filters = state.filters + (path to text)) },
                            onShowText = { _, show -> state = state.copy(showsText = show) },
                            onPress = { _, buttonId -> pressed += buttonId },
                        ),
                    )
                }
            }
        }
    }

    @Test
    fun taps_setTheValuesTheActionMessageSends() {
        setContent()

        composeRule.onNodeWithText("dev").performClick()
        composeRule.onNodeWithText("Lint").performClick()
        composeRule.onNodeWithText("Unit").performClick()
        composeRule.onNodeWithText("Dry run").performClick()
        composeRule.onNodeWithText("Run").performClick()

        assertEquals(listOf("go"), pressed)
        assertEquals("Run\nBranch: dev\nTests to run: Lint\nDry run: Yes", card.actionMessage("go", state.values))
    }

    @Test
    fun theNewerInputs_setTheValuesTheActionMessageSends_andTheFilterOnlyHides() {
        card = newerCard
        setContent()

        composeRule.onNodeWithTag(CHAT_CARD_SLIDER_TAG).performScrollTo()
            .performSemanticsAction(SemanticsActions.SetProgress) { it(10f) }
        composeRule.onNodeWithTag(CHAT_CARD_DATE_TIME_TAG).performScrollTo().performClick()
        composeRule.onNodeWithTag(CHAT_CARD_PICKER_OK_TAG).performClick()
        composeRule.onNodeWithTag(CHAT_CARD_PICKER_OK_TAG).performClick()
        composeRule.onNodeWithText("US East").performScrollTo().performClick()
        composeRule.onNodeWithTag(CHAT_CARD_FILTER_TAG).performScrollTo().performTextInput(" TO ")
        composeRule.onNodeWithText("Frankfurt").assertDoesNotExist()
        composeRule.onNodeWithText("Stockholm").assertExists()
        composeRule.onNodeWithText("Tokyo").performScrollTo().performClick()
        composeRule.onNodeWithContentDescription("Budget in $").performScrollTo().performTextInput("250.75")
        composeRule.onNodeWithContentDescription("Notes").performScrollTo().performTextReplacement("Tell support first.\nThen start.")
        composeRule.onNodeWithText("Start the rollout").performScrollTo().performClick()

        assertEquals(listOf("go"), pressed)
        // The two pickers were left at the start value, so the text is the same.
        assertEquals(ChatCardValue.Text("2027-01-15T09:30"), state.values["start"])
        assertEquals(
            "Start the rollout\nShare of users in %: 50\nStart: 2027-01-15T09:30\nRegions: Frankfurt, Tokyo\n" +
                "Budget in $: 250.75\nNotes: Tell support first. Then start.",
            card.actionMessage("go", state.values),
        )
    }

    @Test
    fun aPasteOverTheLimit_losesItsEnd_andTheCaretIsAfterTheRest() {
        val old = "aa" + "z".repeat(497)
        card = ChatCard.decode(
            Json.parseToJsonElement(
                """
                {"version":"1.0","catalogId":"mobaide.com:cards.v1","title":"Deploy","components":[
                  {"id":"root","component":"Column","children":["note","go"]},
                  {"id":"note","component":"TextField","label":"Note","value":{"@path":"/note"}},
                  {"id":"go","component":"Button","label":"Run"}
                ],"dataModel":{"note":"$old"}}
                """,
            ),
        )!!
        setContent()
        val field = composeRule.onNodeWithContentDescription("Note")

        field.performSemanticsAction(SemanticsActions.SetSelection) { it(0, 0, false) }
        // It begins like the text after it.
        field.performTextInput("ab")

        assertEquals(ChatCardValue.Text("a$old"), state.values["note"])
        field.assert(SemanticsMatcher.expectValue(SemanticsProperties.TextSelectionRange, TextRange(1)))
    }

    @Test
    fun aSliderWithTwoStops_movesBothWaysWithTalkBack() {
        card = ChatCard.decode(
            Json.parseToJsonElement(
                """
                {"version":"1.0","catalogId":"mobaide.com:cards.v1","title":"Deploy","components":[
                  {"id":"root","component":"Column","children":["copies","go"]},
                  {"id":"copies","component":"Slider","label":"Copies","min":2,"max":12,"steps":1,"value":{"@path":"/copies"}},
                  {"id":"go","component":"Button","label":"Run"}
                ],"dataModel":{"copies":2}}
                """,
            ),
        )!!
        setContent()
        val slider = composeRule.onNodeWithTag(CHAT_CARD_SLIDER_TAG)

        // TalkBack moves a slider without a stop between its ends by a twentieth of the range.
        slider.performSemanticsAction(SemanticsActions.SetProgress) { it(0.05f) }
        assertEquals(ChatCardValue.Number(12), state.values["copies"])

        composeRule.waitForIdle()
        slider.performSemanticsAction(SemanticsActions.SetProgress) { it(0.95f) }
        assertEquals(ChatCardValue.Number(2), state.values["copies"])
    }

    @Test
    fun aSidewaysDragFromTheLeftEdge_movesTheSlider_andOpensTheDrawerElsewhere() {
        card = newerCard
        setContent()

        // The slider has a padding of 12 dp on each side.
        composeRule.onNodeWithTag(CHAT_CARD_SLIDER_TAG).performScrollTo()
            .performTouchInput { swipeRight(startX = 14.dp.toPx()) }

        assertEquals(ChatCardValue.Number(100), state.values["share"])
        assertEquals(0, drawerOpened)

        composeRule.onNodeWithContentDescription("Checks done").performScrollTo().performTouchInput { swipeRight() }

        assertEquals(1, drawerOpened)
    }

    @Test
    @Config(qualifiers = "w800dp-h360dp-xxhdpi")
    fun anHourTypedOnAShortScreen_staysInTheAfternoon() {
        card = newerCard
        state = ChatCardViewState(values = mapOf("start" to ChatCardValue.Text("2027-01-15T15:30")))
        setContent()

        composeRule.onNodeWithTag(CHAT_CARD_DATE_TIME_TAG).performScrollTo().performClick()
        composeRule.onNodeWithTag(CHAT_CARD_PICKER_OK_TAG).performClick()
        composeRule.onNodeWithContentDescription("for hour").performTextReplacement("16")
        composeRule.onNodeWithTag(CHAT_CARD_PICKER_OK_TAG).performClick()

        assertEquals(ChatCardValue.Text("2027-01-15T16:30"), state.values["start"])
    }

    @Test
    fun oneTabIsDrawn_andTheTabsStayOnAfterTheCardWasSent() {
        card = newerCard
        setContent()
        val tab = SemanticsMatcher.expectValue(SemanticsProperties.Role, Role.Tab)

        composeRule.onNodeWithContentDescription("Canary hosts ready").assertExists()
        composeRule.onNodeWithText("Use blue-green").assertDoesNotExist()

        composeRule.onNode(tab and hasText("Blue-green")).performScrollTo().performClick()

        composeRule.onNodeWithContentDescription("Canary hosts ready").assertDoesNotExist()
        composeRule.onNodeWithText("Use blue-green").performScrollTo().performClick()
        assertEquals(listOf("blue_green_go"), pressed)
        composeRule.onNodeWithTag(CHAT_CARD_DATE_TIME_TAG).performScrollTo().performClick()
        composeRule.onNodeWithTag(CHAT_CARD_PICKER_OK_TAG).assertExists()

        state = state.copy(sent = true)

        composeRule.onNodeWithTag(CHAT_CARD_PICKER_OK_TAG).assertDoesNotExist()
        composeRule.onNodeWithText("Use blue-green").assertIsNotEnabled()
        composeRule.onNodeWithTag(CHAT_CARD_SLIDER_TAG).assertIsNotEnabled()
        composeRule.onNodeWithTag(CHAT_CARD_DATE_TIME_TAG).assertIsNotEnabled()
        composeRule.onNodeWithContentDescription("Notes").assertIsNotEnabled()
        composeRule.onNodeWithTag(CHAT_CARD_FILTER_TAG).assertIsEnabled()
        composeRule.onNode(tab and hasText("Canary")).performScrollTo().performClick()
        composeRule.onNodeWithContentDescription("Canary hosts ready").assertExists()
        assertEquals(emptyMap<String, ChatCardValue>(), state.values)
    }

    @Test
    fun aSentCard_takesNoTaps_andStillShowsItsTextVersion() {
        state = ChatCardViewState(sent = true)
        setContent()

        composeRule.onNodeWithText("Run").assertIsNotEnabled()
        composeRule.onNodeWithText("Run").performClick()
        composeRule.onNodeWithText("dev").performClick()
        composeRule.onNodeWithText("Dry run").performClick()

        assertEquals(emptyList<String>(), pressed)
        assertEquals(ChatCardViewState(sent = true), state)

        composeRule.onNodeWithTag(CHAT_CARD_TEXT_TOGGLE_TAG).performClick()

        composeRule.onNodeWithText("Run the unit tests on main.").assertExists()
    }
}
