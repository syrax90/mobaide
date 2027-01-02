package com.mobaide.app.data.network

import com.mobaide.app.data.auth.SessionManager
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.auth.UserIdentityStore
import com.mobaide.app.testing.ProtocolFixtures
import io.mockk.every
import io.mockk.mockk
import kotlinx.serialization.Serializable
import okhttp3.OkHttpClient
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The Android arm of `tests/protocol_fixtures/relay/relay_mapping.json`: the
 * channels that the relay hosts itself, and the internal address of agent API
 * calls. The secure route of an agent is in [WebSocketManagerSecureRouteTest].
 */
class RelayMappingFixtureTest {

    @Serializable
    private data class Fixture(
        val url_cases: List<UrlCase>,
        val rest_base_cases: List<RestBaseCase>,
    )

    @Serializable
    private data class UrlCase(
        val name: String,
        val base: String,
        val path: String,
        val token: String,
        val expect: String,
    )

    @Serializable
    private data class RestBaseCase(
        val name: String,
        val relay_url: String,
        val agent_id: String,
        val expect: String,
    )

    private val fixture: Fixture = ProtocolFixtures.load("relay/relay_mapping.json")

    @Test
    fun webSocketUrls_matchTheGoldenTable() {
        assertTrue(fixture.url_cases.isNotEmpty())
        for (case in fixture.url_cases) {
            assertEquals(case.name, case.expect, userSocketUrl(case))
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
            secureDialer = mockk(),
            secureSockets = mockk(),
            centralServerUrl = "https://central.test",
        ).resolveUserEventsUrl(case.path)
    }

    @Test
    fun agentRestBase_isTheInternalAddressOfTheAgent() {
        assertTrue(fixture.rest_base_cases.isNotEmpty())
        for (case in fixture.rest_base_cases) {
            val tokenStore = mockk<TokenStore>()
            every { tokenStore.getRelayServerUrl() } returns case.relay_url
            every { tokenStore.getAgentId() } returns case.agent_id
            every { tokenStore.getEffectiveBaseUrl() } answers { callOriginal() }

            assertEquals(case.name, case.expect, tokenStore.getEffectiveBaseUrl())
        }
    }
}
