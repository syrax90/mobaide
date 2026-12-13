package com.mobaide.app.data.local

import io.mockk.Runs
import io.mockk.coEvery
import io.mockk.coVerify
import io.mockk.just
import io.mockk.mockk
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * The sessions panel's fold state: newest folds last under a cap, and the
 * folds a panel makes in the moment before the stored list is read are
 * replayed on it, not lost or overwritten by it.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class SessionsPanelFoldsTest {

    @Test
    fun toggling_foldsOrUnfolds_andTheOldestFoldFallsOffAtTheCap() {
        val full = (1..PreferencesStore.MAX_SESSIONS_PANEL_COLLAPSED).map { "a$it" }

        val folded = toggledFolds(full, "new")
        assertEquals(full.drop(1) + "new", folded)
        assertEquals(full.drop(1), toggledFolds(folded, "new"))
        assertEquals(listOf("a2"), expandedFolds(listOf("a1", "a1/w:web", "a2"), listOf("a1", "a1/w:web", "a9")))
    }

    @Test
    fun changesBeforeTheStoredListLoads_areReplayedOnIt_andTheResultIsSaved() = runTest {
        val stored = CompletableDeferred<List<String>>()
        val prefs = mockk<PreferencesStore>()
        coEvery { prefs.getSessionsPanelCollapsed() } coAnswers { stored.await() }
        coEvery { prefs.setSessionsPanelCollapsed(any()) } just Runs
        val folds = SessionsPanelFolds(prefs, backgroundScope)
        runCurrent()

        folds.toggle("a3")
        folds.expand(listOf("a1", "a1/w:web"))
        stored.complete(listOf("a1", "a1/w:web", "a2"))
        runCurrent()

        assertEquals(listOf("a2", "a3"), folds.collapsed.value)
        coVerify { prefs.setSessionsPanelCollapsed(listOf("a2", "a3")) }

        folds.toggle("a2")
        runCurrent()
        coVerify { prefs.setSessionsPanelCollapsed(listOf("a3")) }
    }
}
