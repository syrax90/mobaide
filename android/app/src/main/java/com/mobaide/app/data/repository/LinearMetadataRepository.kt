package com.mobaide.app.data.repository

import com.mobaide.app.data.local.PreferencesStore
import com.mobaide.app.data.network.ApiException
import com.mobaide.app.data.network.RestApi
import com.mobaide.app.data.network.dto.LinearLabelDto
import com.mobaide.app.data.network.dto.LinearStateDto
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flow

/**
 * Result of one metadata read. [loadMetadata] reads in sequence so the UI can
 * render cached chips immediately, then update once the fresh fetch lands (or
 * surface an error banner if the refresh fails while keeping the stale cache
 * visible).
 */
sealed interface MetadataResult<T> {
    data class Cached<T>(val items: List<T>) : MetadataResult<T>
    data class Fresh<T>(val items: List<T>) : MetadataResult<T>
    data class Error<T>(
        val message: String,
        val cached: List<T> = emptyList(),
    ) : MetadataResult<T>
}

/** The Linear lists of one workspace, as the Auto Scan filter editor shows them. */
data class LinearMetadata(
    val labels: List<LinearLabelDto>,
    val states: List<LinearStateDto>,
    /** Cached lists are shown, and the answer of the computer follows. */
    val refreshing: Boolean,
    val error: String?,
)

/**
 * Per-workspace Linear discovery: labels and workflow states. SWR-cached in
 * DataStore Preferences keyed by workspace name so the workspace form's chip
 * groups paint instantly when the sheet opens, with a background refresh
 * to pick up label/state changes done in Linear.
 */
class LinearMetadataRepository(
    private val restApi: RestApi,
    private val preferencesStore: PreferencesStore,
) {
    /**
     * Fetch labels for the workspace. Reads the cache first; on `forceRefresh`
     * or after an empty cache, hits the network. Network results are
     * persisted before returning.
     */
    suspend fun getLabels(
        workspaceName: String,
        forceRefresh: Boolean = false,
    ): MetadataResult<LinearLabelDto> {
        val cached = preferencesStore.getCachedLinearLabels(workspaceName)
        if (cached.isNotEmpty() && !forceRefresh) {
            return MetadataResult.Cached(cached)
        }
        return try {
            val fresh = restApi.getLinearLabels(workspaceName)
            preferencesStore.setCachedLinearLabels(workspaceName, fresh)
            MetadataResult.Fresh(fresh)
        } catch (e: Exception) {
            MetadataResult.Error(
                message = failureMessage(e, "Failed to fetch Linear labels"),
                cached = cached,
            )
        }
    }

    /**
     * Fetch workflow states for the workspace. Same SWR contract as
     * [getLabels] — see that method for caching semantics.
     */
    suspend fun getStates(
        workspaceName: String,
        forceRefresh: Boolean = false,
    ): MetadataResult<LinearStateDto> {
        val cached = preferencesStore.getCachedLinearStates(workspaceName)
        if (cached.isNotEmpty() && !forceRefresh) {
            return MetadataResult.Cached(cached)
        }
        return try {
            val fresh = restApi.getLinearStates(workspaceName)
            preferencesStore.setCachedLinearStates(workspaceName, fresh)
            MetadataResult.Fresh(fresh)
        } catch (e: Exception) {
            MetadataResult.Error(
                message = failureMessage(e, "Failed to fetch Linear workflow states"),
                cached = cached,
            )
        }
    }

    /**
     * Force a network refresh regardless of cache state. The previous cache
     * is held aside so the UI can keep showing stale data while the new
     * fetch is in flight.
     */
    suspend fun refreshLabels(
        workspaceName: String,
    ): MetadataResult<LinearLabelDto> = getLabels(workspaceName, forceRefresh = true)

    suspend fun refreshStates(
        workspaceName: String,
    ): MetadataResult<LinearStateDto> = getStates(workspaceName, forceRefresh = true)
}

/**
 * The cached lists at once, when there are any, then the computer's: labels and
 * states change in Linear without an event. [forceRefresh] skips the cache.
 */
fun LinearMetadataRepository.loadMetadata(
    workspaceName: String,
    forceRefresh: Boolean,
): Flow<LinearMetadata> = flow {
    val first = readMetadata(workspaceName, forceRefresh)
    emit(first)
    if (first.refreshing) emit(readMetadata(workspaceName, forceRefresh = true))
}

private suspend fun LinearMetadataRepository.readMetadata(
    workspaceName: String,
    forceRefresh: Boolean,
): LinearMetadata = coroutineScope {
    val labelsRead = async { getLabels(workspaceName, forceRefresh) }
    val statesRead = async { getStates(workspaceName, forceRefresh) }
    val labels = labelsRead.await()
    val states = statesRead.await()
    val error = (labels as? MetadataResult.Error)?.message ?: (states as? MetadataResult.Error)?.message
    LinearMetadata(
        labels = labels.itemsOrCached(),
        states = states.itemsOrCached(),
        refreshing = !forceRefresh && error == null &&
            (labels is MetadataResult.Cached || states is MetadataResult.Cached),
        error = error,
    )
}

private fun <T> MetadataResult<T>.itemsOrCached(): List<T> = when (this) {
    is MetadataResult.Cached -> items
    is MetadataResult.Fresh -> items
    is MetadataResult.Error -> cached
}

/** The reason in the body, not the raw "HTTP 502: {json}". */
private fun failureMessage(e: Exception, fallback: String): String =
    (e as? ApiException)?.let { apiErrorDetail(it.errorBody) } ?: e.message ?: fallback
