package com.mobaide.app.ui.common

import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.ui.input.pointer.PointerId
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.LocalSoftwareKeyboardController

/**
 * Hides the keyboard on a tap anywhere inside, as chat apps do outside the
 * text field. It watches the initial pass and never consumes, so the rows'
 * own clicks, text selection and list scrolling still get every touch; a
 * drag past touch slop is a scroll, and a long press starts a text selection.
 * A tap that begins in a [keepsKeyboardOnTap] field keeps the keyboard.
 */
@Composable
fun Modifier.dismissKeyboardOnTap(): Modifier {
    val focusManager = LocalFocusManager.current
    val keyboard = LocalSoftwareKeyboardController.current
    return pointerInput(focusManager, keyboard) {
        val slop = viewConfiguration.touchSlop
        awaitEachGesture {
            val down = awaitFirstDown(requireUnconsumed = false, pass = PointerEventPass.Initial)
            while (true) {
                val event = awaitPointerEvent(PointerEventPass.Initial)
                if (event.changes.size > 1) return@awaitEachGesture
                val change = event.changes.firstOrNull { it.id == down.id } ?: return@awaitEachGesture
                if ((change.position - down.position).getDistance() > slop) return@awaitEachGesture
                if (change.uptimeMillis - down.uptimeMillis > viewConfiguration.longPressTimeoutMillis) {
                    return@awaitEachGesture
                }
                if (!change.pressed) {
                    if (down.id != fieldPointer) {
                        focusManager.clearFocus()
                        keyboard?.hide()
                    }
                    return@awaitEachGesture
                }
            }
        }
    }
}

/**
 * The pointer whose tap began in a text field inside a [dismissKeyboardOnTap]
 * area, until that tap ends. The field sees each event on the initial pass after
 * its ancestors: the area decides at the up, after the field set the mark and
 * before it clears it.
 */
private var fieldPointer: PointerId? = null

/**
 * For a text field inside a [dismissKeyboardOnTap] area: a tap on it focuses
 * it instead of hiding the keyboard and clearing its focus first.
 */
fun Modifier.keepsKeyboardOnTap(): Modifier = pointerInput(Unit) {
    awaitEachGesture {
        fieldPointer = awaitFirstDown(requireUnconsumed = false, pass = PointerEventPass.Initial).id
        try {
            while (awaitPointerEvent(PointerEventPass.Initial).changes.any { it.pressed }) Unit
        } finally {
            // A mouse keeps its id between clicks, so a later click outside must not find the mark.
            fieldPointer = null
        }
    }
}
