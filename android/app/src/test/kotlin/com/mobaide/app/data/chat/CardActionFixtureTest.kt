package com.mobaide.app.data.chat

import com.mobaide.app.testing.ProtocolFixtures
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.int
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * The Android arm of `tests/protocol_fixtures/cards/actions.json`: the prompt
 * text a tap on a card's Button sends, built by [ChatCard.actionMessage], as
 * the web and iOS clients build it from the same file.
 */
class CardActionFixtureTest {

    @Serializable
    private data class ActionCase(
        val name: String,
        val card: JsonObject,
        val values: Map<String, JsonElement>,
        val button: String,
        val text: String,
    )

    @Serializable
    private data class Fixture(val cases: List<ActionCase>)

    private val fixture: Fixture = ProtocolFixtures.load("cards/actions.json")

    /** What the card view keeps for an input the user changed. */
    private fun inputValue(json: JsonElement): ChatCardValue = when (json) {
        is JsonArray -> ChatCardValue.Choices(json.map { (it as JsonPrimitive).content })
        is JsonPrimitive -> when {
            json.isString -> ChatCardValue.Text(json.content)
            json.booleanOrNull != null -> ChatCardValue.Flag(json.boolean)
            else -> ChatCardValue.Number(json.int)
        }
        else -> error("no input value for $json")
    }

    @Test
    fun everyGoldenActionMessage() {
        assertFalse(fixture.cases.isEmpty())
        for (case in fixture.cases) {
            val card = ChatCard.decode(case.card)
            assertNotNull("${case.name}: the card is not drawn", card)

            val text = card!!.actionMessage(case.button, case.values.mapValues { (_, value) -> inputValue(value) })

            assertEquals(case.name, case.text, text)
        }
    }

    @Test
    fun anIdThatNamesNoDrawnButton_sendsNothing() {
        val card = ChatCard.decode(fixture.cases.first().card)!!

        assertNull(card.actionMessage("head", emptyMap()))
        assertNull(card.actionMessage("missing", emptyMap()))
    }
}
