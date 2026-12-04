package com.mobaide.app.ui.autoscan

import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextDecoration
import com.mobaide.app.testing.ProtocolFixtures
import kotlinx.serialization.Serializable
import org.junit.Assert.assertEquals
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

    private val fixture: Fixture = ProtocolFixtures.load("ansi/ansi_sgr.json")

    private fun AnsiRgb.channels() = listOf(r, g, b)

    private fun Color.channels(): List<Int>? = takeIf { it != Color.Unspecified }?.toArgb()?.let {
        listOf((it shr 16) and 0xFF, (it shr 8) and 0xFF, it and 0xFF)
    }

    private fun runsOf(runs: List<AnsiRun>): List<Run> = runs.map {
        Run(it.text, it.foreground?.channels(), it.background?.channels(), it.bold, it.italic, it.underline)
    }

    private fun runsOf(parsed: AnnotatedString): List<Run> = parsed.spanStyles.map { span ->
        Run(
            text = parsed.text.substring(span.start, span.end),
            fg = span.item.color.channels(),
            bg = span.item.background.channels(),
            bold = span.item.fontWeight == FontWeight.Bold,
            italic = span.item.fontStyle == FontStyle.Italic,
            underline = span.item.textDecoration == TextDecoration.Underline,
        )
    }

    @Test
    fun everyCase_parsesToTheGoldenRuns() {
        assertEquals(27, fixture.cases.size)
        for (case in fixture.cases) {
            assertEquals(case.name, case.runs, runsOf(AnsiParser.parseRuns(case.input)))
        }
    }

    @Test
    fun everyCase_rendersTheGoldenRunsAsSpans() {
        for (case in fixture.cases) {
            assertEquals(case.name, case.runs, runsOf(AnsiParser.parse(case.input)))
        }
    }
}
