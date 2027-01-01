package com.mobaide.app.data.local

import android.content.Context
import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.stringPreferencesKey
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
 * Unit tests for the [PreferencesStore] launch-prefs blobs against a real
 * DataStore file (the [PreferencesStoreRecentChordsTest] pattern): the Claude
 * Code and Auto Scan buckets round-trip [ClaudeLaunchPrefs] including the
 * skip-permissions / no-memory / plan-mode toggles, and writing one bucket
 * never mutates the other — the per-kind isolation the wizard relies on.
 *
 * The file-scope `preferencesDataStore` delegate caches one DataStore instance
 * per sandboxed class run, so every test here writes before it reads — no
 * assertion depends on a key being unset.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class PreferencesStoreLaunchPrefsTest {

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
    fun autoScanBucket_roundTripsAllFields_includingPlanMode() = runTest {
        val prefs = ClaudeLaunchPrefs(
            model = "sonnet",
            effort = "low",
            appendSystemPrompt = "scan sys",
            skipPermissions = false,
            noMemory = true,
            planMode = true,
        )

        store.setLastUsedAutoScanOptions(prefs)

        assertEquals(prefs, store.getLastUsedAutoScanOptions())
    }

    @Test
    fun claudeAndAutoScanBuckets_areIsolated() = runTest {
        val claude = ClaudeLaunchPrefs(model = "opus", skipPermissions = true)
        val autoScan = ClaudeLaunchPrefs(model = "haiku", skipPermissions = false)

        store.setLastUsedClaudeOptions(claude)
        store.setLastUsedAutoScanOptions(autoScan)

        assertEquals(
            "an Auto Scan write must not pre-fill the Claude Code sheet",
            claude,
            store.getLastUsedClaudeOptions(),
        )
        assertEquals(
            "a Claude Code write must not pre-fill the Auto Scan sheet",
            autoScan,
            store.getLastUsedAutoScanOptions(),
        )
    }

    /** The store's own DataStore: today's API cannot write the blobs of an older build. */
    @Suppress("UNCHECKED_CAST")
    private fun rawDataStore(): DataStore<Preferences> =
        Class.forName("com.mobaide.app.data.local.PreferencesStoreKt")
            .getDeclaredMethod("getDataStore", Context::class.java)
            .apply { isAccessible = true }
            .invoke(null, context) as DataStore<Preferences>

    private suspend fun seedRaw(vararg blobs: Pair<String, String>) {
        rawDataStore().edit { prefs ->
            prefs.clear()
            for ((key, blob) in blobs) prefs[stringPreferencesKey(key)] = blob
        }
    }

    @Test
    fun richAnswers_keepOneChoicePerAgentKind() = runTest {
        seedRaw()
        assertEquals(emptyMap<String, Boolean>(), store.getLastUsedRichAnswers())

        store.setLastUsedRichAnswers("cursor", true)
        store.setLastUsedRichAnswers("pi", true)
        store.setLastUsedRichAnswers("pi", false)

        assertEquals(mapOf("cursor" to true, "pi" to false), store.getLastUsedRichAnswers())
    }

    @Test
    fun richAnswers_savedInTheClaudeCodeAndCodexBlobsOfAnOlderBuild_areKept() = runTest {
        seedRaw(
            "last_used_claude_options" to """{"model":"opus","richAnswers":true}""",
            "last_used_codex_options" to """{"sandbox":"read-only","richAnswers":true}""",
        )
        assertEquals(mapOf("claude" to true, "codex" to true), store.getLastUsedRichAnswers())
        assertEquals("opus", store.getLastUsedClaudeOptions()?.model)

        // A Codex launch of this build turns its own choice off. Rewriting the
        // blobs without the old field must not lose the Claude Code choice.
        store.setLastUsedRichAnswers("codex", false)
        store.setLastUsedCodexOptions(CodexLaunchPrefs(sandbox = "read-only"))
        store.setLastUsedClaudeOptions(ClaudeLaunchPrefs(model = "opus"))

        assertEquals(mapOf("claude" to true, "codex" to false), store.getLastUsedRichAnswers())
    }

    @Test
    fun richAnswers_ofADamagedBlob_readAsNoChoice() = runTest {
        seedRaw(
            "last_used_claude_options" to """{"richAnswers":"on"}""",
            "last_used_codex_options" to "not-json",
            "last_used_rich_answers" to "[true]",
        )

        assertEquals(emptyMap<String, Boolean>(), store.getLastUsedRichAnswers())
    }
}
