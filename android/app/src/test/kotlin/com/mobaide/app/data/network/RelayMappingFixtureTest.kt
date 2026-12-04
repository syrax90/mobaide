package com.mobaide.app.data.network

import com.mobaide.app.data.auth.SessionManager
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.auth.UserIdentityStore
import com.mobaide.app.testing.ProtocolFixtures
import io.mockk.every
import io.mockk.mockk
import java.util.concurrent.CompletableFuture
import java.util.concurrent.TimeUnit
import kotlinx.serialization.Serializable
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.WebSocket
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The Android arm of `tests/protocol_fixtures/relay/relay_mapping.json`. The
 * app reaches an agent only through the relay, so the "direct" rows of the
 * table apply only where they describe a channel the relay hosts itself.
 */
class RelayMappingFixtureTest {

    @Serializable
    private data class Fixture(
        val path_cases: List<PathCase>,
        val url_cases: List<UrlCase>,
        val rest_base_cases: List<RestBaseCase>,
    )

    @Serializable
    private data class PathCase(val path: String, val agent_id: String, val expect: String)

    @Serializable
    private data class UrlCase(
        val name: String,
        val base: String,
        val mode: String,
        val path: String,
        val agent_id: String? = null,
        val token: String,
        val expect: String,
    )

    @Serializable
    private data class RestBaseCase(
        val name: String,
        val mode: String,
        val relay_url: String? = null,
        val agent_id: String? = null,
        val expect: String? = null,
    )

    private val fixture: Fixture = ProtocolFixtures.load("relay/relay_mapping.json")

    /**
     * The URL an agent socket opens, read from the handshake request because
     * the path rewrite is private. OkHttp holds a `ws(s)` URL as `http(s)`.
     */
    private fun agentSocketUrl(base: String, agentId: String, token: String, path: String): String {
        val tokenStore = mockk<TokenStore>()
        every { tokenStore.isAccessTokenExpiringSoon() } returns false
        every { tokenStore.getAccessToken() } returns token
        every { tokenStore.getRelayServerUrl() } returns base
        every { tokenStore.getAgentId() } returns agentId
        val sessionManager = mockk<SessionManager>(relaxed = true)
        every { sessionManager.isLoggedIn() } returns true
        val handshake = CompletableFuture<Request>()
        val client = mockk<OkHttpClient>()
        every { client.newWebSocket(any(), any()) } answers {
            handshake.complete(firstArg())
            mockk<WebSocket>(relaxed = true)
        }
        val connection = WebSocketManager(
            client = client,
            tokenStore = tokenStore,
            sessionManager = sessionManager,
            userIdentityStore = mockk<UserIdentityStore>(),
            userClient = mockk<OkHttpClient>(),
            centralServerUrl = "https://central.test",
        ).createConnection(path)

        connection.connect()
        try {
            return handshake.get(5, TimeUnit.SECONDS).url.toString()
        } finally {
            connection.disconnect()
        }
    }

    private fun asOkHttpHoldsIt(webSocketUrl: String): String = webSocketUrl.replaceFirst("ws", "http")

    @Test
    fun agentPaths_areRewrittenToTheirRelayEndpoints() {
        assertTrue(fixture.path_cases.isNotEmpty())
        for (case in fixture.path_cases) {
            assertEquals(
                case.path,
                "https://relay.test/${case.expect}?token=t",
                agentSocketUrl("https://relay.test", case.agent_id, "t", case.path),
            )
        }
    }

    @Test
    fun webSocketUrls_matchTheGoldenTable() {
        assertTrue(fixture.url_cases.isNotEmpty())
        for (case in fixture.url_cases) {
            when (case.mode) {
                "relay" -> assertEquals(
                    case.name,
                    asOkHttpHoldsIt(case.expect),
                    agentSocketUrl(case.base, case.agent_id!!, case.token, case.path),
                )
                "direct" -> assertEquals(case.name, case.expect, userSocketUrl(case))
                else -> error("${case.name}: unknown mode ${case.mode}")
            }
        }
    }

    private fun userSocketUrl(case: UrlCase): String? {
        val tokenStore = mockk<TokenStore>()
        every { tokenStore.getRelayServerUrl() } returns case.base
        val userIdentityStore = mockk<UserIdentityStore>()
        every { userIdentityStore.isUserLoggedIn() } returns true
        every { userIdentityStore.getUserAccessToken() } returns case.token
        return WebSocketManager(
            client = mockk<OkHttpClient>(),
            tokenStore = tokenStore,
            sessionManager = mockk<SessionManager>(relaxed = true),
            userIdentityStore = userIdentityStore,
            userClient = mockk<OkHttpClient>(),
            centralServerUrl = "https://central.test",
        ).resolveUserEventsUrl(case.path)
    }

    @Test
    fun agentRestBase_isTheRelayProxyPath() {
        val relayCases = fixture.rest_base_cases.filter { it.mode == "relay" }
        assertTrue(relayCases.isNotEmpty())
        for (case in relayCases) {
            val tokenStore = mockk<TokenStore>()
            every { tokenStore.getRelayServerUrl() } returns case.relay_url
            every { tokenStore.getAgentId() } returns case.agent_id
            every { tokenStore.getEffectiveBaseUrl() } answers { callOriginal() }

            assertEquals(case.name, case.expect, tokenStore.getEffectiveBaseUrl())
        }
    }
}
