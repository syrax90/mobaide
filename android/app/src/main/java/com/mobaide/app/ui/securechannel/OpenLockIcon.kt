package com.mobaide.app.ui.securechannel

import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.graphics.vector.path
import androidx.compose.ui.unit.dp

/**
 * The open lock of a computer that is not encrypted, drawn on a 16-unit pixel
 * grid: the shackle is lifted to the right, as in the iOS `lock.open` symbol
 * and the web icon. The Material `LockOpen` read as closed at line size.
 */
val OpenLockIcon: ImageVector by lazy {
    ImageVector.Builder(
        name = "OpenLock",
        defaultWidth = 16.dp,
        defaultHeight = 16.dp,
        viewportWidth = 16f,
        viewportHeight = 16f,
    ).apply {
        path(fill = SolidColor(Color.Black)) {
            moveTo(7f, 1f)
            horizontalLineToRelative(7f)
            verticalLineToRelative(2f)
            horizontalLineToRelative(-7f)
            close()
            moveTo(7f, 3f)
            horizontalLineToRelative(2f)
            verticalLineToRelative(5f)
            horizontalLineToRelative(-2f)
            close()
            moveTo(12f, 3f)
            horizontalLineToRelative(2f)
            verticalLineToRelative(3f)
            horizontalLineToRelative(-2f)
            close()
            moveTo(1f, 8f)
            horizontalLineToRelative(10f)
            verticalLineToRelative(2f)
            horizontalLineToRelative(-10f)
            close()
            moveTo(1f, 10f)
            horizontalLineToRelative(4f)
            verticalLineToRelative(3f)
            horizontalLineToRelative(-4f)
            close()
            moveTo(7f, 10f)
            horizontalLineToRelative(4f)
            verticalLineToRelative(3f)
            horizontalLineToRelative(-4f)
            close()
            moveTo(1f, 13f)
            horizontalLineToRelative(10f)
            verticalLineToRelative(3f)
            horizontalLineToRelative(-10f)
            close()
        }
    }.build()
}
