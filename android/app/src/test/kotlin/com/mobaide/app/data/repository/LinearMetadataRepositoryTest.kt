package com.mobaide.app.data.repository

import com.mobaide.app.data.local.PreferencesStore
import com.mobaide.app.data.network.ApiException
import com.mobaide.app.data.network.RestApi
import com.mobaide.app.data.network.dto.LinearLabelDto
import com.mobaide.app.data.network.dto.LinearStateDto
import io.mockk.Runs
import io.mockk.coEvery
import io.mockk.coVerify
import io.mockk.just
import io.mockk.mockk
import kotlinx.coroutines.flow.last
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [LinearMetadataRepository] — SWR cache contract:
 *   1. Non-empty cache + no force → `Cached` result; no network call.
 *   2. Force refresh → network call; result persisted to cache.
 *   3. Empty cache → network call; result persisted; returned as `Fresh`.
 *   4. Network failure → `Error` result with the cached snapshot attached.
 *   5. [loadMetadata] → the cached lists, then always the computer's.
 */
class LinearMetadataRepositoryTest {

    private fun newRepo(): Triple<LinearMetadataRepository, RestApi, PreferencesStore> {
        val restApi = mockk<RestApi>()
        val store = mockk<PreferencesStore>()
        return Triple(LinearMetadataRepository(restApi, store), restApi, store)
    }

    @Test
    fun getLabels_servesCache_whenPresent_andNotForced() = runTest {
        val (repo, restApi, store) = newRepo()
        val cached = listOf(LinearLabelDto("AutoPipeline", "#ff0000"))
        coEvery { store.getCachedLinearLabels("alpha") } returns cached

        val result = repo.getLabels("alpha", forceRefresh = false)

        assertTrue(result is MetadataResult.Cached)
        assertEquals(cached, (result as MetadataResult.Cached).items)
        coVerify(exactly = 0) { restApi.getLinearLabels(any()) }
    }

    @Test
    fun getLabels_emptyCache_fallsThroughToNetwork_andPersists() = runTest {
        val (repo, restApi, store) = newRepo()
        coEvery { store.getCachedLinearLabels("alpha") } returns emptyList()
        val fresh = listOf(LinearLabelDto("AutoPipeline", "#ff0000"))
        coEvery { restApi.getLinearLabels("alpha") } returns fresh
        coEvery { store.setCachedLinearLabels("alpha", fresh) } just Runs

        val result = repo.getLabels("alpha", forceRefresh = false)

        assertTrue(result is MetadataResult.Fresh)
        assertEquals(fresh, (result as MetadataResult.Fresh).items)
        coVerify(exactly = 1) { store.setCachedLinearLabels("alpha", fresh) }
    }

    @Test
    fun getLabels_force_skipsCache_andPersistsFresh() = runTest {
        val (repo, restApi, store) = newRepo()
        coEvery { store.getCachedLinearLabels("alpha") } returns
            listOf(LinearLabelDto("Stale"))
        val fresh = listOf(LinearLabelDto("AutoPipeline"), LinearLabelDto("AI-ready"))
        coEvery { restApi.getLinearLabels("alpha") } returns fresh
        coEvery { store.setCachedLinearLabels("alpha", fresh) } just Runs

        val result = repo.getLabels("alpha", forceRefresh = true)

        assertTrue(result is MetadataResult.Fresh)
        assertEquals(fresh, (result as MetadataResult.Fresh).items)
        coVerify(exactly = 1) { store.setCachedLinearLabels("alpha", fresh) }
    }

    @Test
    fun getLabels_networkError_returnsCachedSnapshotInError() = runTest {
        val (repo, restApi, store) = newRepo()
        val cached = listOf(LinearLabelDto("Stale"))
        coEvery { store.getCachedLinearLabels("alpha") } returns cached
        coEvery { restApi.getLinearLabels("alpha") } throws RuntimeException("net down")

        // Force refresh hits the network, fails — error must carry the cache.
        val result = repo.getLabels("alpha", forceRefresh = true)

        assertTrue(result is MetadataResult.Error)
        val err = result as MetadataResult.Error
        assertEquals("net down", err.message)
        assertEquals(cached, err.cached)
    }

    @Test
    fun getStates_force_persistsAndReturnsFresh() = runTest {
        val (repo, restApi, store) = newRepo()
        coEvery { store.getCachedLinearStates("alpha") } returns emptyList()
        val fresh = listOf(
            LinearStateDto("Proposals", "backlog"),
            LinearStateDto("In Progress", "started"),
            LinearStateDto("Done", "completed"),
        )
        coEvery { restApi.getLinearStates("alpha") } returns fresh
        coEvery { store.setCachedLinearStates("alpha", fresh) } just Runs

        val result = repo.getStates("alpha", forceRefresh = true)

        assertTrue(result is MetadataResult.Fresh)
        assertEquals(fresh, (result as MetadataResult.Fresh).items)
        coVerify(exactly = 1) { store.setCachedLinearStates("alpha", fresh) }
    }

    @Test
    fun loadMetadata_showsTheCache_thenTheComputersLists() = runTest {
        val (repo, restApi, store) = newRepo()
        val oldLabels = listOf(LinearLabelDto("Renamed since"))
        val newLabels = listOf(LinearLabelDto("AI-ready"))
        val newStates = listOf(LinearStateDto("Todo", "unstarted"))
        coEvery { restApi.getLinearLabels("alpha") } returns newLabels
        coEvery { restApi.getLinearStates("alpha") } returns newStates
        coEvery { store.setCachedLinearLabels("alpha", newLabels) } just Runs
        coEvery { store.setCachedLinearStates("alpha", newStates) } just Runs
        coEvery { store.getCachedLinearLabels("alpha") } returns oldLabels

        // A list the cache does not have must not end the load of the other one.
        for (oldStates in listOf(listOf(LinearStateDto("Backlog", "backlog")), emptyList())) {
            coEvery { store.getCachedLinearStates("alpha") } returns oldStates

            val steps = repo.loadMetadata("alpha", forceRefresh = false).toList()

            assertEquals(
                listOf(
                    LinearMetadata(oldLabels, oldStates.ifEmpty { newStates }, refreshing = true, error = null),
                    LinearMetadata(newLabels, newStates, refreshing = false, error = null),
                ),
                steps,
            )
        }
    }

    @Test
    fun loadMetadata_failedRefresh_keepsTheCachedLists_andEndsTheLoad() = runTest {
        val (repo, restApi, store) = newRepo()
        val labels = listOf(LinearLabelDto("AutoPipeline"))
        val states = listOf(LinearStateDto("Backlog", "backlog"))
        coEvery { store.getCachedLinearLabels("alpha") } returns labels
        coEvery { store.getCachedLinearStates("alpha") } returns states
        val refused = ApiException(502, """{"detail":"Linear refused the key"}""")
        coEvery { restApi.getLinearLabels("alpha") } throws refused
        coEvery { restApi.getLinearStates("alpha") } throws refused

        val opened = repo.loadMetadata("alpha", forceRefresh = false).last()
        val asked = repo.loadMetadata("alpha", forceRefresh = true).last()

        for (result in listOf(opened, asked)) {
            assertEquals(labels, result.labels)
            assertEquals(states, result.states)
            assertFalse(result.refreshing)
            assertEquals("Linear refused the key", result.error)
        }
    }
}
