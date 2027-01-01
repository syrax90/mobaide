package com.mobaide.app.ui.sessions

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.size
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import com.mobaide.app.ui.theme.MobaideTheme
import com.mobaide.app.ui.theme.pixel

/**
 * What a rich answer looks like: a pie chart, bars and text in one picture.
 * The same drawing, on the same 24-unit grid, is on iOS and the web
 * (`RichAnswersIcon`). Decorative: the toggle has its own label.
 */
@Composable
internal fun RichAnswersIcon(modifier: Modifier = Modifier) {
    val colors = MaterialTheme.pixel
    Canvas(modifier = modifier.size(28.dp)) {
        val unit = size.width / 24f

        fun sector(color: Color, centerX: Float, centerY: Float, start: Float, sweep: Float) = drawArc(
            color = color,
            startAngle = start,
            sweepAngle = sweep,
            useCenter = true,
            topLeft = Offset((centerX - 7f) * unit, (centerY - 7f) * unit),
            size = Size(14f * unit, 14f * unit),
        )

        fun block(color: Color, x: Float, y: Float, width: Float, height: Float) =
            drawRect(color, Offset(x * unit, y * unit), Size(width * unit, height * unit))

        sector(colors.accent, centerX = 8f, centerY = 9f, start = 0f, sweep = 270f)
        sector(colors.warning, centerX = 9.5f, centerY = 7.5f, start = 270f, sweep = 90f)
        block(colors.ok, 13f, 18f, 3f, 5f)
        block(colors.ok, 17f, 14f, 3f, 9f)
        block(colors.ok, 21f, 10f, 3f, 13f)
        block(colors.gray, 1f, 18f, 10f, 2f)
        block(colors.gray, 1f, 21f, 7f, 2f)
    }
}

@Preview(showBackground = true)
@Composable
private fun RichAnswersIconPreview() {
    MobaideTheme(darkTheme = false) { RichAnswersIcon() }
}
