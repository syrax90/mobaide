package com.mobaide.app.ui.chat

import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.lazy.LazyListItemInfo
import androidx.compose.foundation.lazy.LazyListLayoutInfo
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.runtime.Stable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.Dp
import com.mobaide.app.data.chat.ChatCardViewState

/**
 * Keeps the top of a rich-answer card in its place on the screen when a tab,
 * the search text of a picker or "Show as text" changes the card's height. The
 * timeline is laid out from the bottom: without this, the tab under the finger
 * or the field with the caret would move.
 */
@Stable
internal class CardTopHold(private val listState: LazyListState, density: Density, horizontal: Dp, vertical: Dp) {
    private val edge = with(density) { vertical.roundToPx() }
    private var seen: Map<String, ChatCardViewState>? = null

    /** Empty space after the newest row, for a card that got smaller with too little below it to move up. */
    private var spaceBelow by mutableIntStateOf(0)

    /** The empty part of the view above a short chat, as a part of the list: a card that gets larger can then grow down. */
    private var spaceAbove by mutableIntStateOf(0)

    /**
     * Compares the card states with those of the last call. It must run between
     * the composition with [cards] and its layout: the list still has the old
     * places then. [rows] are the new rows, newest first.
     */
    fun onCards(cards: Map<String, ChatCardViewState>, rows: List<ChatTimelineRow>) {
        val before = seen
        seen = cards
        if (before == null || before === cards) return
        val changed = cards.entries.firstOrNull { (id, state) -> !state.hasLayoutOf(before[id] ?: ChatCardViewState.EMPTY) }
        if (changed != null) hold(changed.key, olderRow = rows.indexOfFirst { it.key == changed.key } + 1)
    }

    /** The row above the card does not change, so the next layout starts from its place. */
    private fun hold(key: String, olderRow: Int) {
        val layout = listState.layoutInfo
        val row = layout.visibleItemsInfo.firstOrNull { it.key == key } ?: return
        if (olderRow == 0 || olderRow >= layout.totalItemsCount) return
        val oldest = layout.visibleItemsInfo.last()
        val viewTop = layout.viewportEndOffset - edge
        spaceAbove = if (oldest.index == layout.totalItemsCount - 1) (viewTop - oldest.top).coerceAtLeast(0) else 0
        // The most that the card can shrink; [trim] takes back what is not needed.
        val room = row.size
        spaceBelow = layout.spaceBelow + room
        listState.requestScrollToItem(olderRow, room - row.top - layout.mainAxisItemSpacing)
    }

    /** Runs with the timeline: gives the space back when it is out of view, or when the timeline moves anyway. */
    suspend fun followLayout() {
        var last = listState.layoutInfo
        var moved = false
        snapshotFlow { listState.layoutInfo to listState.isScrollInProgress }.collect { (layout, scrolling) ->
            // The keyboard, a rotation or a new row.
            moved = moved || layout.viewportSize != last.viewportSize || layout.totalItemsCount != last.totalItemsCount
            last = layout
            // Only space that is in view may go at once: the place of the list counts on the rest.
            if (scrolling || !trim()) return@collect
            if (moved) {
                spaceBelow = 0
                spaceAbove = 0
                moved = false
            }
        }
    }

    /** False while another change waits for its layout. */
    private fun trim(): Boolean {
        val layout = listState.layoutInfo
        if (layout.spaceBelow != spaceBelow) return false
        val newest = layout.visibleItemsInfo.firstOrNull() ?: return true
        val inView = if (newest.index == 0) (spaceBelow + newest.offset).coerceIn(0, spaceBelow) else 0
        if (inView != spaceBelow) {
            listState.requestScrollToItem(newest.index, inView - spaceBelow - newest.offset)
            spaceBelow = inView
        }
        return true
    }

    val contentPadding: PaddingValues = object : PaddingValues by PaddingValues(horizontal = horizontal) {
        override fun calculateTopPadding(): Dp = with(density) { (edge + spaceAbove).toDp() }
        override fun calculateBottomPadding(): Dp = with(density) { (edge + spaceBelow).toDp() }
    }

    /** The space of this layout: after a change, [CardTopHold.spaceBelow] is already that of the next one. */
    private val LazyListLayoutInfo.spaceBelow: Int get() = beforeContentPadding - edge

    /** Offsets count from the bottom of the list. */
    private val LazyListItemInfo.top: Int get() = offset + size

    private fun ChatCardViewState.hasLayoutOf(other: ChatCardViewState): Boolean =
        showsText == other.showsText && shownTabs == other.shownTabs && filters == other.filters
}
