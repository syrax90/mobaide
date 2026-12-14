package com.mobaide.app.data.local

import com.mobaide.app.data.local.PreferencesStore.Companion.MAX_SESSIONS_PANEL_COLLAPSED
import javax.inject.Inject
import javax.inject.Singleton
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

/** [collapsed] with [key] folded when it was open, or opened when it was folded; newest last, capped. */
fun toggledFolds(collapsed: List<String>, key: String): List<String> =
    if (key in collapsed) collapsed - key else (collapsed + key).takeLast(MAX_SESSIONS_PANEL_COLLAPSED)

/** [collapsed] with [keys] opened; a key that is not folded is ignored. */
fun expandedFolds(collapsed: List<String>, keys: Collection<String>): List<String> =
    collapsed.filterNot { it in keys }

/**
 * The sessions panel's fold state for the whole app: which agents and
 * workspace groups the user folded (everything else shows expanded). The one inverted key is `<agentId>/idle`, "Other
 * workspaces": it starts folded, so listed here means open. Held in
 * memory so every new panel renders its first frame with it, and written
 * through to [PreferencesStore] so it survives a restart.
 */
@Singleton
class SessionsPanelFolds(
    private val preferencesStore: PreferencesStore,
    scope: CoroutineScope,
) {
    @Inject
    constructor(preferencesStore: PreferencesStore) :
        this(preferencesStore, CoroutineScope(SupervisorJob() + Dispatchers.Default))

    private val _collapsed = MutableStateFlow<List<String>>(emptyList())
    val collapsed: StateFlow<List<String>> = _collapsed.asStateFlow()

    private val lock = Any()
    private var loaded = false

    // Changes made in the moment before the stored list is read, replayed on it.
    private val pending = mutableListOf<(List<String>) -> List<String>>()

    init {
        scope.launch {
            // A DataStore fault leaves everything expanded; it must not crash.
            val stored = runCatching { preferencesStore.getSessionsPanelCollapsed() }.getOrDefault(emptyList())
            synchronized(lock) {
                loaded = true
                _collapsed.value = pending.fold(stored) { keys, change -> change(keys) }
                pending.clear()
            }
            // One writer, in order: the newest list is always the one that lands last.
            _collapsed.collect { keys ->
                runCatching { preferencesStore.setSessionsPanelCollapsed(keys) }
            }
        }
    }

    fun toggle(key: String) = change { toggledFolds(it, key) }

    fun expand(keys: Collection<String>) = change { expandedFolds(it, keys) }

    private fun change(change: (List<String>) -> List<String>) {
        synchronized(lock) {
            if (!loaded) pending += change
            _collapsed.update(change)
        }
    }
}
