package com.mobaide.app.ui.chat.cards

import androidx.activity.ComponentActivity
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import com.mobaide.app.data.chat.ChatCard
import com.mobaide.app.data.chat.ChatCardViewState
import com.mobaide.app.ui.theme.MobaideTheme
import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * [ChatRichCard]: taps on its inputs give the values the action message sends
 * (one choice replaces the other, a multiple choice adds and removes), and a
 * card whose tap was sent takes no more taps in this view.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33], qualifiers = "w360dp-h800dp-xxhdpi")
class ChatRichCardTest {

    @get:Rule
    val composeRule = createAndroidComposeRule<ComponentActivity>()

    private val card = ChatCard.decode(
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

    private var state by mutableStateOf(ChatCardViewState.EMPTY)
    private val pressed = mutableListOf<String>()

    private fun setContent() {
        composeRule.setContent {
            MobaideTheme(darkTheme = true) {
                ChatRichCard(
                    itemId = "toolu_1",
                    card = card,
                    text = "Run the unit tests on main.",
                    state = state,
                    enabled = true,
                    actions = ChatCardActions(
                        onValue = { _, path, value -> state = state.copy(values = state.values + (path to value)) },
                        onShowText = { _, show -> state = state.copy(showsText = show) },
                        onPress = { _, buttonId -> pressed += buttonId },
                    ),
                )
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
