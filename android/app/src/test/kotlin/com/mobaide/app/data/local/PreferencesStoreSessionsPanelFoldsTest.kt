package com.mobaide.app.data.local

import android.content.Context
import java.io.File
import kotlinx.coroutines.test.runTest
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

/**
 * The sessions panel's folds against a real DataStore file (the
 * [PreferencesStoreRecentChordsTest] pattern): the order survives a round trip,
 * and no more than the cap is ever kept.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class PreferencesStoreSessionsPanelFoldsTest {

    private lateinit var context: Context
    private lateinit var store: PreferencesStore

    @Before
    fun setUp() {
        context = RuntimeEnvironment.getApplication()
        clearDataStoreFile()
        store = PreferencesStore(context)
    }

    @After
    fun tearDown() {
        clearDataStoreFile()
    }

    private fun clearDataStoreFile() {
        File(context.filesDir, "datastore").listFiles()
            ?.filter { it.name.startsWith("mobaide_prefs") }
            ?.forEach { it.delete() }
    }

    @Test
    fun folds_roundTripInOrder_andKeepOnlyTheNewestUpToTheCap() = runTest {
        store.setSessionsPanelCollapsed(listOf("a2", "a1/w:web", "a1/other"))
        assertEquals(listOf("a2", "a1/w:web", "a1/other"), store.getSessionsPanelCollapsed())

        val many = (0..PreferencesStore.MAX_SESSIONS_PANEL_COLLAPSED).map { "a$it" }
        store.setSessionsPanelCollapsed(many)
        assertEquals(many.drop(1), store.getSessionsPanelCollapsed())
    }
}
