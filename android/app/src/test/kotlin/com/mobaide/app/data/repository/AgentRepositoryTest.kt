package com.mobaide.app.data.repository

import app.cash.turbine.test
import com.mobaide.app.data.auth.UserIdentityStore
import com.mobaide.app.data.network.ApiException
import com.mobaide.app.data.network.CentralApi
import com.mobaide.app.data.network.dto.AgentSummaryResponse
import com.mobaide.app.data.network.dto.CreateAgentResponse
import com.mobaide.app.data.network.dto.MobileTokenResponse
import io.mockk.coEvery
import io.mockk.coVerify
import io.mockk.every
import io.mockk.mockk
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.async
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.io.IOException

/**
 * Unit tests for [AgentRepository] -- exercises the [CentralApi] delegation,
 * user-token requirement via [UserIdentityStore], in-memory caching of the
 * agent list exposed through [observeAgents], and the auto-refresh side
 * effects on create and delete.
 *
 * Collaborators are mocked with MockK. The repository does not use coroutine
 * dispatchers internally beyond what the caller provides, so plain
 * `runTest { }` is sufficient.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class AgentRepositoryTest {

    // ---- Helpers ---------------------------------------------------------------

    private fun agent(
        id: String,
        name: String = "agent-$id",
        online: Boolean = true,
        protocolVersion: Int? = null,
    ): AgentSummaryResponse = AgentSummaryResponse(
        agent_id = id,
        name = name,
        online = online,
        created_at = "2026-04-16T12:00:00Z",
        last_seen_at = null,
        agent_protocol_version = protocolVersion,
    )

    private data class Fixture(
        val repo: AgentRepository,
        val centralApi: CentralApi,
        val userIdentityStore: UserIdentityStore,
    )

    private fun newFixture(userToken: String? = "tok-user-123"): Fixture {
        val centralApi = mockk<CentralApi>(relaxed = true)
        val userIdentityStore = mockk<UserIdentityStore>()
        every { userIdentityStore.getUserAccessToken() } returns userToken
        every { userIdentityStore.getUserId() } returns "user-1"
        return Fixture(
            repo = AgentRepository(centralApi, userIdentityStore),
            centralApi = centralApi,
            userIdentityStore = userIdentityStore,
        )
    }

    // ---- requireUserToken guard ------------------------------------------------

    @Test
    fun refreshAgents_throwsIllegalStateException_whenUserNotLoggedIn() = runTest {
        val (repo) = newFixture(userToken = null)
        try {
            repo.refreshAgents()
            fail("expected IllegalStateException")
        } catch (e: IllegalStateException) {
            assertEquals("User not logged in", e.message)
        }
    }

    // ---- refreshAgents ---------------------------------------------------------

    @Test
    fun refreshAgents_delegatesToCentralApi_andUpdatesFlow() = runTest {
        val (repo, api) = newFixture()
        val agents = listOf(agent("a-1"), agent("a-2"))
        coEvery { api.listAgents("tok-user-123") } returns agents

        repo.observeAgents().test {
            assertEquals(emptyList<AgentSummaryResponse>(), awaitItem())

            repo.refreshAgents()

            assertEquals(agents, awaitItem())
            cancelAndIgnoreRemainingEvents()
        }
        coVerify(exactly = 1) { api.listAgents("tok-user-123") }
    }

    // ---- createAgent -----------------------------------------------------------

    @Test
    fun createAgent_triggersRefreshAfterCreation() = runTest {
        val (repo, api) = newFixture()
        coEvery { api.createAgent(any(), any()) } returns CreateAgentResponse(
            agent_id = "a-1", name = "test", token = "tok",
        )
        coEvery { api.listAgents(any()) } returns listOf(agent("a-1"))

        repo.createAgent("test")

        // refreshAgents is called after createAgent, so listAgents must have been called
        coVerify(atLeast = 1) { api.listAgents("tok-user-123") }
        assertEquals(1, repo.observeAgents().value.size)
    }

    // ---- deleteAgent -----------------------------------------------------------

    @Test
    fun deleteAgent_delegatesToCentralApi_andRefreshesAfterwards() = runTest {
        val (repo, api) = newFixture()
        // Seed agents
        coEvery { api.listAgents(any()) } returns listOf(agent("a-1"), agent("a-2"))
        repo.refreshAgents()
        assertEquals(2, repo.observeAgents().value.size)

        // After delete, refresh returns only a-2
        coEvery { api.deleteAgent(any(), any()) } returns Unit
        coEvery { api.listAgents(any()) } returns listOf(agent("a-2"))

        repo.deleteAgent("a-1")

        coVerify(exactly = 1) { api.deleteAgent("tok-user-123", "a-1") }
        assertEquals(listOf("a-2"), repo.observeAgents().value.map { it.agent_id })
    }

    @Test
    fun deleteAgent_withUninstall_forwardsFlagToCentralApi() = runTest {
        val (repo, api) = newFixture()
        coEvery { api.listAgents(any()) } returns emptyList()

        repo.deleteAgent("a-1", uninstall = true)

        coVerify(exactly = 1) { api.deleteAgent("tok-user-123", "a-1", true) }
    }

    // ---- updateAgentOnline (user-scoped push from UserEventBus) ----------------

    @Test
    fun updateAgentOnline_togglesOnlineFlag_onMatchingAgent() = runTest {
        // Happy path: a server-pushed status_changed event flips an agent
        // from online=true to online=false. Only the matching entry is
        // mutated; others are unchanged.
        val (repo, api) = newFixture()
        coEvery { api.listAgents(any()) } returns listOf(
            agent("a-1", online = true),
            agent("a-2", online = true),
        )
        repo.refreshAgents()

        repo.updateAgentOnline("a-1", online = false)

        val list = repo.observeAgents().value
        assertEquals(2, list.size)
        assertFalse(list.first { it.agent_id == "a-1" }.online)
        assertTrue(list.first { it.agent_id == "a-2" }.online)
    }

    @Test
    fun updateAgentOnline_unknownAgentId_isNoOp() = runTest {
        // An event for an agent we haven't fetched yet must not alter the
        // list (and must not throw). The next `refreshAgents()` call will
        // discover that agent naturally.
        val (repo, api) = newFixture()
        val original = listOf(agent("a-1", online = true))
        coEvery { api.listAgents(any()) } returns original
        repo.refreshAgents()
        val before = repo.observeAgents().value

        repo.updateAgentOnline("ghost-never-seen", online = true)

        // List reference and contents are both unchanged.
        assertSame(before, repo.observeAgents().value)
    }

    @Test
    fun updateAgentOnline_idempotentOnMatchingState_doesNotEmitNewValue() = runTest {
        // Critical: when the incoming event matches the cached state, the
        // StateFlow must NOT emit a new value — otherwise every collector
        // (AgentListViewModel, lazy list, etc.) would recompose/re-render
        // on every heartbeat-like duplicate.
        val (repo, api) = newFixture()
        coEvery { api.listAgents(any()) } returns listOf(agent("a-1", online = true))
        repo.refreshAgents()

        repo.observeAgents().test {
            val first = awaitItem()                // replayed current list
            assertEquals(1, first.size)
            assertTrue(first[0].online)

            // Re-apply the same state. No new emission expected.
            repo.updateAgentOnline("a-1", online = true)
            expectNoEvents()

            // Apply a different state — now a new emission must arrive.
            repo.updateAgentOnline("a-1", online = false)
            val second = awaitItem()
            assertFalse(second[0].online)

            cancelAndIgnoreRemainingEvents()
        }
    }

    @Test
    fun updateAgentOnline_patchesProtocolVersion_andKeepsItWhenTheEventHasNone() = runTest {
        // A just-paired computer is fetched before its tunnel connects, so its
        // row has no version and the list showed "Update Mobaide on your
        // computer" until a manual refresh. The online event's version must
        // land in the cache; an event without one must not erase it.
        val (repo, api) = newFixture()
        coEvery { api.listAgents(any()) } returns listOf(
            agent("a-1", online = false, protocolVersion = null),
        )
        repo.refreshAgents()

        repo.observeAgents().test {
            awaitItem()

            repo.updateAgentOnline("a-1", online = true, protocolVersion = 8)
            val connected = awaitItem().single()
            assertTrue(connected.online)
            assertEquals(8, connected.agent_protocol_version)

            repo.updateAgentOnline("a-1", online = true)
            expectNoEvents()

            repo.updateAgentOnline("a-1", online = true, protocolVersion = 9)
            assertEquals(9, awaitItem().single().agent_protocol_version)

            repo.updateAgentOnline("a-1", online = false)
            val offline = awaitItem().single()
            assertFalse(offline.online)
            assertEquals(9, offline.agent_protocol_version)

            cancelAndIgnoreRemainingEvents()
        }
    }

    // ---- getMobileTokensForAgent -----------------------------------------------

    @Test
    fun getMobileTokensForAgent_delegatesToCentralApi_andReturnsSamePayload() = runTest {
        val (repo, api) = newFixture()
        val response = MobileTokenResponse(
            access_token = "at-1", refresh_token = "rt-1", token_type = "bearer",
        )
        coEvery {
            api.getMobileTokens("tok-user-123", "a-1", any())
        } returns response

        val returned = repo.getMobileTokensForAgent(
            agentId = "a-1",
            mobileDeviceId = "dev-1",
            mobileDeviceName = "Test Pixel",
        )

        assertSame(response, returned)
        coVerify(exactly = 1) {
            api.getMobileTokens(
                "tok-user-123",
                "a-1",
                match {
                    it.mobile_device_id == "dev-1" &&
                        it.mobile_device_name == "Test Pixel"
                },
            )
        }
    }

    // ---- agent order -----------------------------------------------------------

    @Test
    fun reorderAgents_showsTheNewOrderAtOnce_thenTakesTheServersAnswer() = runTest {
        val (repo, api) = newFixture()
        coEvery { api.listAgents("tok-user-123") } returns listOf(agent("a"), agent("b"), agent("c"))
        repo.refreshAgents()
        val gate = CompletableDeferred<Unit>()
        coEvery { api.putAgentOrder("tok-user-123", listOf("c", "a", "b")) } coAnswers {
            gate.await()
            listOf(agent("c"), agent("a"), agent("b", online = false))
        }

        val save = async { repo.reorderAgents(listOf("c", "a", "b")) }
        runCurrent()
        assertEquals(listOf("c", "a", "b"), repo.observeAgents().value.map { it.agent_id })

        gate.complete(Unit)
        save.await()
        assertEquals(listOf(true, true, false), repo.observeAgents().value.map { it.online })
    }

    @Test
    fun reorderAgents_aDropReplacedWhileQueued_isNeverSent_andALateAnswerDoesNotLand() = runTest {
        val (repo, api) = newFixture()
        coEvery { api.listAgents(any()) } returns listOf(agent("a"), agent("b"), agent("c"))
        repo.refreshAgents()
        val gate = CompletableDeferred<Unit>()
        val sent = mutableListOf<List<String>>()
        coEvery { api.putAgentOrder(any(), any()) } coAnswers {
            val ids = secondArg<List<String>>()
            sent += ids
            if (sent.size == 1) gate.await()
            ids.map { agent(it) }
        }

        val first = async { repo.reorderAgents(listOf("b", "a", "c")) }
        runCurrent()
        val second = async { repo.reorderAgents(listOf("c", "b", "a")) }
        runCurrent()
        val third = async { repo.reorderAgents(listOf("a", "c", "b")) }
        runCurrent()
        gate.complete(Unit)
        first.await()
        second.await()
        third.await()

        assertEquals(listOf(listOf("b", "a", "c"), listOf("a", "c", "b")), sent)
        assertEquals(listOf("a", "c", "b"), repo.observeAgents().value.map { it.agent_id })
    }

    @Test
    fun reorderAgents_failure_reloadsTheListAndThrows() = runTest {
        val (repo, api) = newFixture()
        coEvery { api.listAgents(any()) } returns listOf(agent("a"), agent("b"), agent("c"))
        repo.refreshAgents()
        coEvery { api.putAgentOrder(any(), any()) } throws ApiException(503, "relay down")

        try {
            repo.reorderAgents(listOf("c", "b", "a"))
            fail("expected ApiException")
        } catch (e: ApiException) {
            assertEquals(503, e.code)
        }

        assertEquals(listOf("a", "b", "c"), repo.observeAgents().value.map { it.agent_id })
        coVerify(exactly = 2) { api.listAgents(any()) }
    }

    @Test
    fun reorderAgents_aFailedSaveThatALaterDropReplaced_neitherReloadsNorThrows() = runTest {
        val (repo, api) = newFixture()
        coEvery { api.listAgents(any()) } returns listOf(agent("a"), agent("b"), agent("c"))
        repo.refreshAgents()
        val gate = CompletableDeferred<Unit>()
        val sent = mutableListOf<List<String>>()
        coEvery { api.putAgentOrder(any(), any()) } coAnswers {
            val ids = secondArg<List<String>>()
            sent += ids
            if (sent.size == 1) {
                gate.await()
                throw ApiException(503, "relay down")
            }
            ids.map { agent(it) }
        }

        val first = async { runCatching { repo.reorderAgents(listOf("b", "a", "c")) } }
        runCurrent()
        val second = async { repo.reorderAgents(listOf("c", "b", "a")) }
        runCurrent()
        gate.complete(Unit)
        second.await()

        assertTrue(first.await().isSuccess)
        assertEquals(listOf(listOf("b", "a", "c"), listOf("c", "b", "a")), sent)
        assertEquals(listOf("c", "b", "a"), repo.observeAgents().value.map { it.agent_id })
        coVerify(exactly = 1) { api.listAgents(any()) }
    }

    @Test
    fun reorderAgents_queuedUnderAnAccountThatThenSignedOut_isNeverSent() = runTest {
        val (repo, api, store) = newFixture()
        coEvery { api.listAgents(any()) } returns listOf(agent("a"), agent("b"), agent("c"))
        repo.refreshAgents()
        val gate = CompletableDeferred<Unit>()
        val sent = mutableListOf<List<String>>()
        coEvery { api.putAgentOrder(any(), any()) } coAnswers {
            val ids = secondArg<List<String>>()
            sent += ids
            gate.await()
            ids.map { agent(it) }
        }

        val first = async { repo.reorderAgents(listOf("b", "a", "c")) }
        runCurrent()
        val second = async { repo.reorderAgents(listOf("c", "b", "a")) }
        runCurrent()
        // Another account signs in while the first save is out.
        every { store.getUserId() } returns "u2"
        gate.complete(Unit)
        first.await()
        second.await()

        assertEquals(listOf(listOf("b", "a", "c")), sent)
    }

    @Test
    fun applyRemoteAgentOrder_isSkippedWhileASaveIsOut_andAppliedOnceItSettles() = runTest {
        val (repo, api) = newFixture()
        coEvery { api.listAgents(any()) } returns listOf(agent("a"), agent("b"), agent("c"))
        repo.refreshAgents()
        val gate = CompletableDeferred<Unit>()
        coEvery { api.putAgentOrder(any(), any()) } coAnswers {
            gate.await()
            secondArg<List<String>>().map { agent(it) }
        }

        val save = async { repo.reorderAgents(listOf("c", "a", "b")) }
        runCurrent()
        // The echo of an earlier save lands while this one is out.
        repo.applyRemoteAgentOrder(listOf("b", "c", "a"))
        assertEquals(listOf("c", "a", "b"), repo.observeAgents().value.map { it.agent_id })

        gate.complete(Unit)
        save.await()
        assertEquals(listOf("c", "a", "b"), repo.observeAgents().value.map { it.agent_id })

        // Another device's order, with nothing saving here.
        repo.applyRemoteAgentOrder(listOf("b", "c", "a"))
        assertEquals(listOf("b", "c", "a"), repo.observeAgents().value.map { it.agent_id })
    }

    @Test
    fun reorderAgents_failureWhileOffline_putsTheLastSavedOrderBack_andThrows() = runTest {
        val (repo, api) = newFixture()
        coEvery { api.listAgents(any()) } returns listOf(agent("a"), agent("b"), agent("c")) andThenThrows IOException("offline")
        repo.refreshAgents()
        // The relay is out of reach: the save fails, and so does the reload.
        coEvery { api.putAgentOrder(any(), any()) } throws IOException("offline")

        try {
            repo.reorderAgents(listOf("c", "a", "b"))
            fail("expected IOException")
        } catch (e: IOException) {
            assertEquals("offline", e.message)
        }

        assertEquals(listOf("a", "b", "c"), repo.observeAgents().value.map { it.agent_id })
        coVerify(exactly = 2) { api.listAgents(any()) }
    }

    @Test
    fun applyAgentOrder_putsAgentsTheOrderDoesNotNameLast_inTheirOldOrder() = runTest {
        val (repo, api) = newFixture()
        coEvery { api.listAgents(any()) } returns listOf(agent("a"), agent("b"), agent("c"), agent("d"))
        repo.refreshAgents()

        // Another device saved an order before `b` and `d` were paired here.
        repo.applyAgentOrder(listOf("c", "gone", "a"))

        assertEquals(listOf("c", "a", "b", "d"), repo.observeAgents().value.map { it.agent_id })
    }

    // ---- account boundary ------------------------------------------------------

    @Test
    fun refreshAgents_answerLandingAfterSignOut_isDropped_andReportsNoListRead() = runTest {
        val (repo, api, store) = newFixture()
        val gate = CompletableDeferred<Unit>()
        coEvery { api.listAgents(any()) } coAnswers {
            gate.await()
            listOf(agent("a-old"))
        }

        val refresh = async { repo.refreshAgents() }
        runCurrent()
        // Sign-out lands while the read is out.
        every { store.getUserId() } returns null
        repo.clear()
        gate.complete(Unit)
        refresh.await()

        assertTrue(repo.observeAgents().value.isEmpty())
        assertTrue(repo.observeListReads().replayCache.isEmpty())
    }

    @Test
    fun refreshAgents_answerLandingAfterAnAccountSwitch_isDropped() = runTest {
        val (repo, api, store) = newFixture()
        val gate = CompletableDeferred<Unit>()
        coEvery { api.listAgents(any()) } coAnswers {
            gate.await()
            listOf(agent("a-old"))
        }

        val refresh = async { repo.refreshAgents() }
        runCurrent()
        every { store.getUserId() } returns "user-2"
        gate.complete(Unit)
        refresh.await()

        assertTrue(repo.observeAgents().value.isEmpty())
        assertTrue(repo.observeListReads().replayCache.isEmpty())
    }

    @Test
    fun refreshAgents_success_reportsTheListReadOfTheAccount() = runTest {
        val (repo, api) = newFixture()
        coEvery { api.listAgents(any()) } returns listOf(agent("a-1"))

        repo.refreshAgents()

        assertEquals(listOf("user-1"), repo.observeListReads().replayCache)
    }

    @Test
    fun refreshAgents_failureForTheSameAccount_reportsTheListRead_andThrows() = runTest {
        val (repo, api) = newFixture()
        coEvery { api.listAgents(any()) } throws IOException("offline")

        try {
            repo.refreshAgents()
            fail("expected IOException")
        } catch (e: IOException) {
            assertEquals("offline", e.message)
        }

        assertEquals(listOf("user-1"), repo.observeListReads().replayCache)
    }

    @Test
    fun refreshAgents_failureAfterAnAccountSwitch_throws_butReportsNoListRead() = runTest {
        val (repo, api, store) = newFixture()
        val gate = CompletableDeferred<Unit>()
        coEvery { api.listAgents(any()) } coAnswers {
            gate.await()
            throw IOException("offline")
        }

        val refresh = async { runCatching { repo.refreshAgents() } }
        runCurrent()
        every { store.getUserId() } returns "user-2"
        gate.complete(Unit)

        assertTrue(refresh.await().exceptionOrNull() is IOException)
        assertTrue(repo.observeListReads().replayCache.isEmpty())
    }

    @Test
    fun clear_emptiesTheList() = runTest {
        val (repo, api) = newFixture()
        coEvery { api.listAgents(any()) } returns listOf(agent("a"), agent("b"))
        repo.refreshAgents()

        repo.clear()

        assertTrue(repo.observeAgents().value.isEmpty())
    }

    @Test
    fun clear_whileAnOrderSaveIsOut_theSavesAnswerDoesNotLand() = runTest {
        // Same user id on both sides: only the order generation that clear()
        // bumps tells the late answer apart.
        val (repo, api) = newFixture()
        coEvery { api.listAgents(any()) } returns listOf(agent("a"), agent("b"), agent("c"))
        repo.refreshAgents()
        val gate = CompletableDeferred<Unit>()
        coEvery { api.putAgentOrder(any(), any()) } coAnswers {
            gate.await()
            secondArg<List<String>>().map { agent(it) }
        }

        val save = async { repo.reorderAgents(listOf("c", "b", "a")) }
        runCurrent()
        repo.clear()
        gate.complete(Unit)
        save.await()

        assertTrue(repo.observeAgents().value.isEmpty())
    }

    @Test
    fun clear_aSaveQueuedBehindOneThatIsOut_isNeverSent() = runTest {
        val (repo, api) = newFixture()
        coEvery { api.listAgents(any()) } returns listOf(agent("a"), agent("b"), agent("c"))
        repo.refreshAgents()
        val gate = CompletableDeferred<Unit>()
        val sent = mutableListOf<List<String>>()
        coEvery { api.putAgentOrder(any(), any()) } coAnswers {
            val ids = secondArg<List<String>>()
            sent += ids
            gate.await()
            ids.map { agent(it) }
        }

        val first = async { repo.reorderAgents(listOf("b", "a", "c")) }
        runCurrent()
        val second = async { repo.reorderAgents(listOf("c", "b", "a")) }
        runCurrent()
        repo.clear()
        gate.complete(Unit)
        first.await()
        second.await()

        assertEquals(listOf(listOf("b", "a", "c")), sent)
        assertTrue(repo.observeAgents().value.isEmpty())
    }
}
