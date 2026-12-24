package com.mobaide.app.data.repository

import com.mobaide.app.data.auth.SessionManager
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.events.AgentEvent
import com.mobaide.app.data.events.AgentEventBus
import com.mobaide.app.data.network.PreviewRelayApi
import com.mobaide.app.data.network.RestApi
import com.mobaide.app.data.network.dto.PreviewCandidate
import com.mobaide.app.data.network.dto.PreviewGrant
import com.mobaide.app.data.network.dto.PreviewLaunchResponse
import com.mobaide.app.data.network.dto.PreviewsChangedPayload
import com.mobaide.app.data.network.dto.PreviewsResponse
import com.mobaide.app.data.network.dto.VersionInfoResponse
import com.mobaide.app.testing.awaitSubscribers
import io.mockk.coEvery
import io.mockk.coVerify
import io.mockk.every
import io.mockk.mockk
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.async
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import kotlinx.serialization.json.putJsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * [PreviewRepository]: the grants snapshot that `previews.changed` keeps
 * fresh and an older list answer never overwrites, the relay and agent
 * capability caches, and the two calls of Open (grant, then launch link).
 *
 * [AgentEventBus.events] is a real [MutableSharedFlow] and the repository
 * collects it on `Dispatchers.Default`, so the fixture waits for its
 * subscriptions before a test emits.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class PreviewRepositoryTest {

    private val restApi = mockk<RestApi>()
    private val relayApi = mockk<PreviewRelayApi>()
    private var relayUrl: String? = "https://relay-1.example.com"
    private var agentId: String? = AGENT
    private val tokenStore = mockk<TokenStore>().also {
        every { it.getRelayServerUrl() } answers { relayUrl }
        every { it.getAgentId() } answers { agentId }
    }
    private val eventFlow = MutableSharedFlow<AgentEvent>(replay = 0, extraBufferCapacity = 64)
    private val authState = MutableStateFlow<SessionManager.AuthState>(SessionManager.AuthState.FullyConnected)

    private fun newRepo(): PreviewRepository {
        val bus = mockk<AgentEventBus>()
        every { bus.events } returns eventFlow
        val sessionManager = mockk<SessionManager>()
        every { sessionManager.authState } returns authState
        val repo = PreviewRepository(restApi, relayApi, tokenStore, bus, sessionManager)
        eventFlow.awaitSubscribers()
        authState.awaitSubscribers()
        return repo
    }

    private fun grant(id: String, port: Int) = PreviewGrant(
        id = id,
        port = port,
        session_id = SESSION,
        created_at = "2026-12-15T10:00:00Z",
        expires_at = "2026-12-15T12:00:00Z",
    )

    private fun version(preview: Boolean, strictOptIn: Boolean = false) = VersionInfoResponse(
        name = "mobaide_agent",
        server_version = "0.3.60",
        protocol_versions = listOf(8),
        min_client_version = 6,
        capabilities = buildJsonObject {
            put("preview", preview)
            putJsonObject("agent_settings") { put("previews_strict", strictOptIn) }
        },
    )

    @Test
    fun previewsChanged_setsTheSnapshot_andLeavingTheConnectedAgentClearsIt() = runTest {
        val repo = newRepo()
        val pushed = PreviewsChangedPayload(enabled = true, grants = listOf(grant("g-1", 5173)))

        eventFlow.emit(AgentEvent.PreviewsChanged(pushed))
        awaitState(repo) { it == pushed }

        // A switch to another computer: its grants are not this one's.
        authState.value = SessionManager.AuthState.UserOnly
        awaitState(repo) { it == null }
    }

    @Test
    fun list_storesItsAnswer_butASnapshotThatArrivesWhileItIsOutWins() = runTest {
        val repo = newRepo()
        val candidates = listOf(PreviewCandidate(port = 5173, process_name = "node", session_id = SESSION))
        coEvery { restApi.getPreviews(SESSION) } returns
            PreviewsResponse(enabled = true, grants = listOf(grant("g-1", 5173)), candidates = candidates)

        assertEquals(candidates, repo.list(SESSION).candidates)
        assertEquals(PreviewsChangedPayload(enabled = true, grants = listOf(grant("g-1", 5173))), repo.state.value)

        val slowAnswer = CompletableDeferred<PreviewsResponse>()
        coEvery { restApi.getPreviews(SESSION) } coAnswers { slowAnswer.await() }
        val listing = async { repo.list(SESSION) }
        runCurrent()
        // The grant closed and the agent said so while the GET was out.
        val pushed = PreviewsChangedPayload(enabled = true, grants = emptyList())
        eventFlow.emit(AgentEvent.PreviewsChanged(pushed))
        awaitState(repo) { it == pushed }
        slowAnswer.complete(PreviewsResponse(enabled = true, grants = listOf(grant("g-1", 5173)), candidates = candidates))

        assertEquals(candidates, listing.await().candidates)
        assertEquals(pushed, repo.state.value)
    }

    @Test
    fun relaySupported_asksEachRelayOnce() = runTest {
        val repo = newRepo()
        coEvery { relayApi.getVersion() } returns version(preview = true)

        assertTrue(repo.relaySupported())
        assertTrue(repo.relaySupported())
        coVerify(exactly = 1) { relayApi.getVersion() }

        relayUrl = "https://relay-2.example.com"
        coEvery { relayApi.getVersion() } returns version(preview = false)
        assertFalse(repo.relaySupported())
        assertFalse(repo.relaySupported())
        coVerify(exactly = 2) { relayApi.getVersion() }

        relayUrl = null
        assertFalse(repo.relaySupported())
        coVerify(exactly = 2) { relayApi.getVersion() }
    }

    @Test
    fun agentSupport_isAskedAgainUntilTheAgentOffersEverything() = runTest {
        val repo = newRepo()
        val full = AgentPreviewSupport(offered = true, strictOptIn = true)
        coEvery { restApi.getAgentVersion() } returnsMany listOf(
            version(preview = false),
            version(preview = true),
            version(preview = true, strictOptIn = true),
        )

        // An agent update can add previews, and the consent of strict mode.
        assertEquals(AgentPreviewSupport(offered = false, strictOptIn = false), repo.agentSupport())
        assertEquals(AgentPreviewSupport(offered = true, strictOptIn = false), repo.agentSupport())
        assertEquals(full, repo.agentSupport())
        assertEquals(full, repo.agentSupport())
        coVerify(exactly = 3) { restApi.getAgentVersion() }

        // The answer was for that computer only.
        agentId = "0f9e8d7c6b5a"
        coEvery { restApi.getAgentVersion() } returns version(preview = false)
        assertFalse(repo.agentSupport().offered)
        coVerify(exactly = 4) { restApi.getAgentVersion() }
    }

    @Test
    fun launchUrl_opensTheGrant_thenAsksTheRelayForThatGrantsLink() = runTest {
        val repo = newRepo()
        coEvery { restApi.createPreview(5173, SESSION) } returns grant("g-1", 5173)
        coEvery { relayApi.launch(AGENT, "g-1", "/path?x=1") } returns PreviewLaunchResponse(LAUNCH_URL, 60)

        assertEquals(LAUNCH_URL, repo.launchUrl(5173, SESSION, "/path?x=1"))
        coVerify(exactly = 1) { restApi.createPreview(5173, SESSION) }
        coVerify(exactly = 1) { relayApi.launch(AGENT, "g-1", "/path?x=1") }
    }

    @Test
    fun launchUrl_refusesALinkThatIsNotHttpOrHttps() = runTest {
        val repo = newRepo()
        coEvery { restApi.createPreview(5173, null) } returns grant("g-1", 5173)
        val cases = listOf(
            LAUNCH_URL to true,
            "http://k3j2h4g5f6d7s8a9q2w3e4r5t6.preview.test/__mobaide/launch?code=c" to true,
            "javascript:alert(1)" to false,
            "file:///data/data/com.mobaide.app/shared_prefs/tokens.xml" to false,
            "intent://scan/#Intent;scheme=zxing;end" to false,
            "not a link" to false,
        )

        for ((url, usable) in cases) {
            coEvery { relayApi.launch(AGENT, "g-1", null) } returns PreviewLaunchResponse(url, 60)
            val returned = try {
                repo.launchUrl(5173, null, null)
            } catch (_: IllegalStateException) {
                null
            }
            assertEquals(url, if (usable) url else null, returned)
        }
    }

    /** The repository's collectors run on `Dispatchers.Default`: wait on wall time. */
    private fun awaitState(repo: PreviewRepository, done: (PreviewsChangedPayload?) -> Boolean) = runBlocking {
        withTimeout(2_000) {
            while (!done(repo.state.value)) delay(10)
        }
    }

    private companion object {
        const val AGENT = "a1b2c3d4e5f6"
        const val SESSION = "s-1"
        const val LAUNCH_URL = "https://k3j2h4g5f6d7s8a9q2w3e4r5t6.preview.example/__mobaide/launch?code=c"
    }
}
