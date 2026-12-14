package com.mobaide.app.ui.common

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.size
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.CustomAccessibilityAction
import androidx.compose.ui.semantics.customActions
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.mobaide.app.ui.theme.pixel

/** The hint over a list the user can drag into a new order. */
const val REORDER_HINT = "Drag a handle to reorder — the order syncs to all your devices."

/** The side of [ReorderDragHandle], a full touch target. */
val REORDER_HANDLE_SIZE = 48.dp

/**
 * The grip a row is dragged by; [modifier] carries the drag. Keep it outside
 * a tappable card: a press that never turns into a drag then hits nothing.
 */
@Composable
fun ReorderDragHandle(label: String, dragging: Boolean, modifier: Modifier = Modifier) {
    Box(
        modifier = modifier.size(REORDER_HANDLE_SIZE),
        contentAlignment = Alignment.Center,
    ) {
        DragHandleIcon(
            contentDescription = "Reorder $label",
            tint = if (dragging) MaterialTheme.pixel.brand2 else MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

/** [this] with the item keyed [fromKey] moved to where [toKey] is. */
fun <T> List<T>.movedByKey(fromKey: Any?, toKey: Any?, keyOf: (T) -> String): List<T> {
    val from = indexOfFirst { keyOf(it) == fromKey }
    val to = indexOfFirst { keyOf(it) == toKey }
    if (from < 0 || to < 0 || from == to) return this
    return toMutableList().apply { add(to, removeAt(from)) }
}

/**
 * TalkBack's way to reorder: "Move up" / "Move down" actions on the row,
 * since a screen-reader user cannot drag the handle.
 */
fun Modifier.moveActions(index: Int, count: Int, onMove: (Int, Int) -> Unit): Modifier =
    if (count < 2) this else semantics {
        customActions = buildList {
            if (index > 0) {
                add(CustomAccessibilityAction("Move up") { onMove(index, index - 1); true })
            }
            if (index < count - 1) {
                add(CustomAccessibilityAction("Move down") { onMove(index, index + 1); true })
            }
        }
    }
