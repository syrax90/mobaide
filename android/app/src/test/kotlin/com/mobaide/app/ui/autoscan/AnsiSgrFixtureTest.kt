package com.mobaide.app.ui.autoscan

import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.font.FontWeight
import com.mobaide.app.testing.ProtocolFixtures
import kotlinx.serialization.Serializable
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Test

/** The Android arm of `tests/protocol_fixtures/ansi/ansi_sgr.json`. */
class AnsiSgrFixtureTest {

    @Serializable
    private data class Fixture(val cases: List<Case>)

    @Serializable
    private data class Case(val name: String, val input: String, val runs: List<Run>)

    @Serializable
    private data class Run(
        val text: String,
        val fg: List<Int>? = null,
        val bg: List<Int>? = null,
        val bold: Boolean = false,
        val italic: Boolean = false,
        val underline: Boolean = false,
    )

    /**
     * Golden cases [AnsiParser] does not render yet: background colours,
     * italic, underline, the 256-colour cube and grayscale ramp, and 24-bit
     * colour. They are held to the text they keep, and must leave this set
     * once the parser renders them.
     */
    private val notRenderedYet = setOf(
        "bg_41",
        "bg_default_49_resets",
        "italic_underline",
        "cube_196_red",
        "cube_16_black",
        "cube_21_blue",
        "cube_51_cyan",
        "cube_231_white",
        "grayscale_232_min",
        "grayscale_244_mid",
        "grayscale_255_max",
        "index_256_bg",
        "truecolor_fg",
        "truecolor_bg",
        "truecolor_clamps_over_255",
    )

    private val fixture: Fixture = ProtocolFixtures.load("ansi/ansi_sgr.json")

    private fun runsOf(parsed: AnnotatedString): List<Run> = parsed.spanStyles.map { span ->
        val argb = span.item.color.takeIf { it != Color.Unspecified }?.toArgb()
        Run(
            text = parsed.text.substring(span.start, span.end),
            fg = argb?.let { listOf((it shr 16) and 0xFF, (it shr 8) and 0xFF, it and 0xFF) },
            bold = span.item.fontWeight == FontWeight.Bold,
        )
    }

    @Test
    fun renderedCases_parseToTheGoldenRuns() {
        val rendered = fixture.cases.filterNot { it.name in notRenderedYet }
        assertEquals(fixture.cases.size - notRenderedYet.size, rendered.size)
        for (case in rendered) {
            assertEquals(case.name, case.runs, runsOf(AnsiParser.parse(case.input)))
        }
    }

    @Test
    fun casesNotRenderedYet_keepTheirTextAndStillDiffer() {
        for (case in fixture.cases.filter { it.name in notRenderedYet }) {
            val parsed = AnsiParser.parse(case.input)
            assertEquals(case.name, case.runs.joinToString("") { it.text }, parsed.text)
            assertNotEquals(
                "${case.name} now matches the golden runs: remove it from notRenderedYet",
                case.runs,
                runsOf(parsed),
            )
        }
    }
}
