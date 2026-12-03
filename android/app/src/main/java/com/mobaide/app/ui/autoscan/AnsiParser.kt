package com.mobaide.app.ui.autoscan

import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.withStyle
import com.mobaide.app.ui.theme.AnsiColors

/** Integer RGB (0-255 per channel), kept `Color`-free so golden tests can assert exact channels. */
data class AnsiRgb(val r: Int, val g: Int, val b: Int) {
    fun toColor(): Color = Color(red = r, green = g, blue = b)
}

/** A maximal run of text sharing one SGR style. */
data class AnsiRun(
    val text: String,
    val foreground: AnsiRgb? = null,
    val background: AnsiRgb? = null,
    val bold: Boolean = false,
    val italic: Boolean = false,
    val underline: Boolean = false,
)

/**
 * SGR (`ESC[…m`) → styled runs for the Auto Scan log, matching the iOS and web parsers.
 *
 * An extended colour (`38`/`48`) is consumed as one unit so its channels are never
 * re-read as codes. Other CSI sequences are dropped; an unterminated CSI drops
 * the rest of the line.
 */
object AnsiParser {
    private const val ESC = '\u001B'

    fun parse(input: String): AnnotatedString = buildAnnotatedString {
        for (run in parseRuns(input)) {
            val style = SpanStyle(
                color = run.foreground?.toColor() ?: Color.Unspecified,
                background = run.background?.toColor() ?: Color.Unspecified,
                fontWeight = if (run.bold) FontWeight.Bold else null,
                fontStyle = if (run.italic) FontStyle.Italic else null,
                textDecoration = if (run.underline) TextDecoration.Underline else null,
            )
            withStyle(style) { append(run.text) }
        }
    }

    fun parseRuns(input: String): List<AnsiRun> {
        val runs = mutableListOf<AnsiRun>()
        val buffer = StringBuilder()
        var style = Style()
        var i = 0

        fun flush() {
            if (buffer.isEmpty()) return
            runs += style.run(buffer.toString())
            buffer.clear()
        }

        while (i < input.length) {
            val c = input[i]
            if (c == ESC && i + 1 < input.length && input[i + 1] == '[') {
                var end = i + 2
                while (end < input.length && input[end] !in '\u0040'..'\u007E') end++
                if (end >= input.length) break
                flush()
                if (input[end] == 'm') style = applySgr(input.substring(i + 2, end), style)
                i = end + 1
            } else {
                buffer.append(c)
                i++
            }
        }
        flush()
        return runs
    }

    private fun applySgr(params: String, initial: Style): Style {
        val codes = if (params.isEmpty()) listOf(0) else params.split(';').map { it.toSgrCode() }
        var style = initial
        var j = 0
        while (j < codes.size) {
            when (val code = codes[j]) {
                0 -> style = Style()
                1 -> style = style.copy(bold = true)
                22 -> style = style.copy(bold = false)
                3 -> style = style.copy(italic = true)
                23 -> style = style.copy(italic = false)
                4 -> style = style.copy(underline = true)
                24 -> style = style.copy(underline = false)
                in 30..37 -> style = style.copy(foreground = base(code - 30))
                in 90..97 -> style = style.copy(foreground = base(8 + code - 90))
                39 -> style = style.copy(foreground = null)
                in 40..47 -> style = style.copy(background = base(code - 40))
                in 100..107 -> style = style.copy(background = base(8 + code - 100))
                49 -> style = style.copy(background = null)
                38, 48 -> {
                    val extended = extendedColor(codes, j)
                    if (extended != null) {
                        style = if (code == 38) {
                            style.copy(foreground = extended.first)
                        } else {
                            style.copy(background = extended.first)
                        }
                        j += extended.second
                    }
                }
            }
            j++
        }
        return style
    }

    /** The colour of a `38`/`48` selector at [index] and the parameters it consumes after it; null when malformed. */
    private fun extendedColor(codes: List<Int>, index: Int): Pair<AnsiRgb, Int>? = when {
        index + 2 < codes.size && codes[index + 1] == 5 -> color256(codes[index + 2]) to 2
        index + 4 < codes.size && codes[index + 1] == 2 -> AnsiRgb(
            r = codes[index + 2].coerceIn(0, 255),
            g = codes[index + 3].coerceIn(0, 255),
            b = codes[index + 4].coerceIn(0, 255),
        ) to 4
        else -> null
    }

    private fun color256(n: Int): AnsiRgb = when {
        n < 16 -> base(n)
        n < 232 -> {
            val c = n - 16
            AnsiRgb(cubeLevel(c / 36), cubeLevel((c / 6) % 6), cubeLevel(c % 6))
        }
        n < 256 -> {
            val gray = 8 + (n - 232) * 10
            AnsiRgb(gray, gray, gray)
        }
        else -> base(7)
    }

    /** Saturates past `Int` range, as the 64-bit iOS and web parses do, so a huge index still maps to `base(7)`. */
    private fun String.toSgrCode(): Int =
        toLongOrNull()?.coerceIn(Int.MIN_VALUE.toLong(), Int.MAX_VALUE.toLong())?.toInt() ?: 0

    private fun cubeLevel(level: Int): Int = if (level == 0) 0 else 55 + level * 40

    private val basePalette: List<AnsiRgb> = AnsiColors.map { color ->
        val argb = color.toArgb()
        AnsiRgb(r = (argb shr 16) and 0xFF, g = (argb shr 8) and 0xFF, b = argb and 0xFF)
    }

    private fun base(index: Int): AnsiRgb = basePalette[index.coerceIn(0, 15)]

    private data class Style(
        val foreground: AnsiRgb? = null,
        val background: AnsiRgb? = null,
        val bold: Boolean = false,
        val italic: Boolean = false,
        val underline: Boolean = false,
    ) {
        fun run(text: String) = AnsiRun(text, foreground, background, bold, italic, underline)
    }
}
