package com.mobaide.app.ui.sessions.panel

import androidx.compose.foundation.gestures.detectHorizontalDragGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import com.mobaide.app.ui.common.REORDER_HINT
import com.mobaide.app.ui.common.ReorderDragHandle
import com.mobaide.app.ui.common.moveActions
import com.mobaide.app.ui.common.movedByKey
import com.mobaide.app.ui.common.pixel.PixelStatusDot
import com.mobaide.app.ui.common.pixel.pixelFrame
import com.mobaide.app.ui.theme.ChromeFontFamily
import com.mobaide.app.ui.theme.MobaideTheme
import com.mobaide.app.ui.theme.chromeCaps
import com.mobaide.app.ui.theme.pixel
import sh.calvin.reorderable.ReorderableItem
import sh.calvin.reorderable.rememberReorderableLazyListState

/** One list of the reorder view: the rows only move inside it. */
data class ReorderSection(val key: String, val title: String, val entries: List<ReorderEntry>)

/** A row of the reorder view; [online] is set for an agent, so its status dot shows. */
data class ReorderEntry(val key: String, val label: String, val online: Boolean? = null)

fun treeReorderRowTag(sectionKey: String, key: String) = "tree_reorder_row_${sectionKey}_$key"

private const val ITEM_KEY_SEPARATOR = "\u0000"

private fun itemKey(sectionKey: String, key: String) = sectionKey + ITEM_KEY_SEPARATOR + key

/** [sections] with the row keyed [fromKey] moved to where [toKey] is, when both are in one list. */
private fun List<ReorderSection>.moved(fromKey: Any?, toKey: Any?): List<ReorderSection> {
    val from = (fromKey as? String)?.split(ITEM_KEY_SEPARATOR, limit = 2) ?: return this
    val to = (toKey as? String)?.split(ITEM_KEY_SEPARATOR, limit = 2) ?: return this
    if (from.size != 2 || to.size != 2 || from[0] != to[0]) return this
    return map { section ->
        if (section.key != from[0]) section else section.copy(entries = section.entries.movedByKey(from[1], to[1]) { it.key })
    }
}

/**
 * A row never leaves its list. [onReorder] gets the list's whole new order on
 * each drop (or a TalkBack "Move up" / "Move down"). [error] says why the last
 * drop did not save; the rows are back in the saved order by then.
 */
@Composable
fun TreeReorderList(
    sections: List<ReorderSection>,
    onReorder: (sectionKey: String, keys: List<String>) -> Unit,
    modifier: Modifier = Modifier,
    error: String? = null,
) {
    val listState = rememberLazyListState()
    val haptic = LocalHapticFeedback.current
    // Moved in the drag's own frame, so the library sees each swap at once. The
    // view model's lists replace it on every upstream change — except during a
    // drag, where the answer to the previous drop would undo the swaps so far.
    var display by remember { mutableStateOf(sections) }
    val reorderState = rememberReorderableLazyListState(listState) { from, to ->
        display = display.moved(from.key, to.key)
        haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove)
    }
    LaunchedEffect(sections, reorderState.isAnyItemDragging) {
        if (!reorderState.isAnyItemDragging) display = sections
    }

    LazyColumn(
        state = listState,
        modifier = modifier.pointerInput(Unit) {
            // A sideways drag over the rows must not reach the sessions
            // drawer's swipe-to-close, an ancestor: a slanted drag of a row
            // would close the panel mid-reorder. A tap on the scrim still does.
            detectHorizontalDragGestures { change, _ -> change.consume() }
        },
        contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        item(key = "hint") {
            Text(
                text = REORDER_HINT,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.padding(horizontal = 4.dp, vertical = 4.dp),
            )
        }
        if (error != null) {
            item(key = "error") {
                Text(
                    text = error,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.error,
                    modifier = Modifier.padding(horizontal = 4.dp, vertical = 4.dp),
                )
            }
        }
        for (section in display) {
            item(key = "title/${section.key}") {
                Text(
                    text = section.title.chromeCaps(),
                    style = MaterialTheme.typography.labelMedium,
                    fontFamily = ChromeFontFamily,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.padding(start = 4.dp, top = 12.dp, bottom = 2.dp),
                )
            }
            val keys = section.entries.map { it.key }
            section.entries.forEachIndexed { index, entry ->
                val key = itemKey(section.key, entry.key)
                item(key = key) {
                    ReorderableItem(reorderState, key = key) { isDragging ->
                        ReorderRow(
                            entry = entry,
                            dragging = isDragging,
                            handleModifier = Modifier.draggableHandle(
                                onDragStarted = { haptic.performHapticFeedback(HapticFeedbackType.LongPress) },
                                onDragStopped = {
                                    val dropped = display.firstOrNull { it.key == section.key } ?: return@draggableHandle
                                    onReorder(section.key, dropped.entries.map { it.key })
                                },
                            ),
                            modifier = Modifier
                                .moveActions(index, keys.size) { from, to ->
                                    onReorder(section.key, keys.toMutableList().apply { add(to, removeAt(from)) })
                                }
                                .testTag(treeReorderRowTag(section.key, entry.key)),
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun ReorderRow(
    entry: ReorderEntry,
    dragging: Boolean,
    handleModifier: Modifier,
    modifier: Modifier = Modifier,
) {
    val pixel = MaterialTheme.pixel
    Row(
        modifier = modifier
            .fillMaxWidth()
            .heightIn(min = 48.dp)
            .pixelFrame(if (dragging) pixel.brand2 else pixel.surface2),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        // The grip is the only part that drags, so a scroll that starts on a
        // row's label still scrolls.
        ReorderDragHandle(entry.label, dragging, handleModifier)
        entry.online?.let { online ->
            PixelStatusDot(color = if (online) pixel.statusRunning else pixel.statusStopped)
            Spacer(modifier = Modifier.width(8.dp))
        }
        Text(
            text = entry.label,
            style = MaterialTheme.typography.titleSmall,
            fontFamily = ChromeFontFamily,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier
                .weight(1f)
                .padding(end = 12.dp),
        )
    }
}

private val previewSections = listOf(
    ReorderSection(
        ONLINE_AGENTS_SECTION,
        "Online agents",
        listOf(ReorderEntry("a1", "desktop", online = true), ReorderEntry("a2", "build box", online = true)),
    ),
    ReorderSection(
        workspacesSectionKey("a1"),
        "Workspaces on desktop",
        listOf(ReorderEntry("app", "app"), ReorderEntry("web", "web")),
    ),
)

@Preview(name = "Tree reorder dark", showBackground = true, backgroundColor = 0xFF121212)
@Composable
private fun TreeReorderListPreviewDark() {
    MobaideTheme(darkTheme = true) { TreeReorderList(previewSections, onReorder = { _, _ -> }) }
}

@Preview(name = "Tree reorder light", showBackground = true, backgroundColor = 0xFFF4F4F4)
@Composable
private fun TreeReorderListPreviewLight() {
    MobaideTheme(darkTheme = false) {
        TreeReorderList(previewSections, onReorder = { _, _ -> }, error = REORDER_FAILED)
    }
}
