package com.mobaide.app.data.securechannel

import io.mockk.every
import io.mockk.mockk
import io.mockk.verify
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import okhttp3.Interceptor
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * [SecureRequestInterceptor]: an agent API call of a pinned agent goes to the
 * request channel and never to the relay's HTTP proxy route. The channel runs
 * against [AgentSocketFactory] on real threads, as the interceptor blocks.
 */
class SecureRequestInterceptorTest {

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val relay = AgentSocketFactory(scope, AGENT)
    private val dialer = mockk<SecureDialer>()
    private val monitor = mockk<SecureChannelMonitor>(relaxed = true)
    private val interceptor = SecureRequestInterceptor(dialer, SecureRequestChannels(relay, monitor, scope))
    private val sentToTheProxyRoute = ArrayList<Request>()
    private var proxyAnswer = 200 to "from the proxy route"
    private val strictGate = FakeStrictModeGate()

    @After
    fun tearDown() {
        scope.cancel()
    }

    private fun pinned() {
        every { dialer.paramsFor(AGENT, Purpose.REQUESTS) } returns SecureConnectionParams(
            purpose = Purpose.REQUESTS,
            agentId = AGENT,
            sessionId = "",
            deviceKey = X25519KeyPair.generate(),
            agentKey = relay.agent.publicKey,
            hello = DeviceHello("Pixel 9"),
            deviceId = "0f8fad5b-d9cb-469f-a165-70867728950e",
        )
    }

    private fun call(
        url: String,
        method: String = "GET",
        body: String? = null,
        token: String? = "agent-token",
        upgrade: Boolean = false,
        interceptor: SecureRequestInterceptor = this.interceptor,
    ): Response {
        val request = Request.Builder()
            .url(url)
            .method(method, body?.toRequestBody("application/json".toMediaType()))
            .apply { token?.let { header("Authorization", "Bearer $it") } }
            .apply { if (upgrade) header("Upgrade", "websocket") }
            .build()
        val chain = mockk<Interceptor.Chain>()
        every { chain.request() } returns request
        every { chain.call().isCanceled() } returns false
        every { chain.proceed(any()) } answers {
            sentToTheProxyRoute += firstArg<Request>()
            Response.Builder()
                .request(firstArg())
                .protocol(Protocol.HTTP_1_1)
                .code(proxyAnswer.first)
                .message("OK")
                .body(proxyAnswer.second.toResponseBody())
                .build()
        }
        return interceptor.intercept(chain)
    }

    private fun Response.detail(): String =
        (Json.parseToJsonElement(body!!.string()) as JsonObject).getValue("detail").toString().trim('"')

    @Test
    fun aCallToAPinnedAgent_goesOnTheRequestChannel_andNeverToTheProxyRoute() {
        pinned()
        relay.respond = { """{"request_id":${it["request_id"]},"status":201,"body":{"session_id":"s1"}}""" }

        val response = call(
            "https://relay.test/proxy/$AGENT/api/sessions/a%20b?dry=1",
            method = "POST",
            body = """{"kind":"claude"}""",
        )

        assertEquals(201, response.code)
        assertEquals("""{"session_id":"s1"}""", response.body!!.string())
        assertTrue(sentToTheProxyRoute.isEmpty())
        val socket = relay.sockets.single()
        assertEquals("/relay/ws/secure/$AGENT/requests", socket.request().url.encodedPath)
        assertEquals("agent-token", socket.request().url.queryParameter("token"))
        assertEquals(
            Json.parseToJsonElement(
                """{"method":"POST","path":"/api/sessions/a b","query":{"dry":"1"},"body":{"kind":"claude"}}""",
            ),
            JsonObject(socket.received.last() - "request_id"),
        )
    }

    @Test
    fun aCallToAnAgentWithNoPin_goesOnAsItIs() {
        every { dialer.paramsFor(AGENT, Purpose.REQUESTS) } returns null

        val response = call("https://relay.test/proxy/$AGENT/api/sessions")

        assertEquals("from the proxy route", response.body!!.string())
        assertEquals(1, sentToTheProxyRoute.size)
        assertTrue(relay.sockets.isEmpty())
    }

    @Test
    fun aBlockedSecureChannel_answers503_andSendsTheCallNowhere() {
        for ((reason, detail) in listOf(
            BlockReason.KeysUnreadable to SecureRequestInterceptor.KEYS_UNREADABLE_DETAIL,
            BlockReason.OtherAccount to SecureRequestInterceptor.OTHER_ACCOUNT_DETAIL,
            BlockReason.NoAccount to SecureRequestInterceptor.NO_ACCOUNT_DETAIL,
        )) {
            every { dialer.paramsFor(AGENT, Purpose.REQUESTS) } throws SecureChannelBlockedException(reason)

            val response = call("https://relay.test/proxy/$AGENT/api/sessions")

            assertEquals(503, response.code)
            assertEquals(detail, response.detail())
        }
        assertTrue(sentToTheProxyRoute.isEmpty())
        assertTrue(relay.sockets.isEmpty())
    }

    @Test
    fun aProxyRouteThatDoesNotParse_isNeverSent() {
        for (url in listOf(
            "https://relay.test/proxy/$AGENT/other/sessions",
            "https://relay.test/proxy/$AGENT/api",
            "https://relay.test/proxy/agent%2F1/api/sessions",
            "https://relay.test/proxy/agent%201/api/sessions",
            // A decoded path part with a "/" or a control character would change the path that the agent reads.
            "https://relay.test/proxy/$AGENT/api/sessions/a%2Fb/git",
            "https://relay.test/proxy/$AGENT/api/sessions/..%2F..%2Fagent/update",
            "https://relay.test/proxy/$AGENT/api/projects/x%0Ay",
        )) {
            val response = call(url)

            assertEquals(url, 503, response.code)
            assertEquals(url, SecureRequestInterceptor.BAD_ROUTE_DETAIL, response.detail())
        }
        assertTrue(sentToTheProxyRoute.isEmpty())
        verify(exactly = 0) { dialer.paramsFor(any(), any(), any()) }
    }

    @Test
    fun aCustomAgentType_onAPinnedAgent_getsOneClearReasonForIts400() {
        pinned()
        relay.respond = { """{"request_id":${it["request_id"]},"status":400,"body":{"detail":"Unknown session kind"}}""" }
        val url = "https://relay.test/proxy/$AGENT/api/sessions"

        val custom = call(url, method = "POST", body = """{"cli":"custom_0123456789ab"}""")
        val builtIn = call(url, method = "POST", body = """{"cli":"claude"}""")

        assertEquals(400, custom.code)
        assertEquals(SecureRequestInterceptor.CUSTOM_TYPE_DETAIL, custom.detail())
        // Every other 400 stays as the agent sent it.
        assertEquals(400, builtIn.code)
        assertEquals("Unknown session kind", builtIn.detail())
    }

    @Test
    fun aCallThatIsNoAgentCall_andAWebSocketUpgrade_goOnAsTheyAre() {
        call("https://relay.test/api/agents")
        call("https://relay.test/proxy/$AGENT/api/sessions", upgrade = true)

        assertEquals(2, sentToTheProxyRoute.size)
        verify(exactly = 0) { dialer.paramsFor(any(), any(), any()) }
    }

    @Test
    fun aCallToAPinnedAgentWithNoToken_answers401_andOpensNoConnection() {
        pinned()

        val response = call("https://relay.test/proxy/$AGENT/api/sessions", token = null)

        assertEquals(401, response.code)
        assertTrue(sentToTheProxyRoute.isEmpty())
        assertTrue(relay.sockets.isEmpty())
    }


    @Test
    fun aStrictModeRefusalOfThePlaintextRoute_isExplained_andTheNextCallWaitsWithoutTheNetwork() {
        every { dialer.paramsFor(AGENT, Purpose.REQUESTS) } returns null
        val strict = SecureRequestInterceptor(dialer, SecureRequestChannels(relay, monitor, scope), strictGate)
        proxyAnswer = 403 to """{"detail":"secure_channel_required"}"""
        val url = "https://relay.test/proxy/$AGENT/api/sessions"

        val refused = call(url, interceptor = strict)
        val held = call(url, interceptor = strict)

        assertEquals(403, refused.code)
        assertEquals(SecureRequestInterceptor.STRICT_MODE_DETAIL, refused.detail())
        assertEquals(403, held.code)
        assertEquals(SecureRequestInterceptor.STRICT_MODE_DETAIL, held.detail())
        assertEquals(1, sentToTheProxyRoute.size)
        assertEquals(listOf(AGENT), strictGate.refused)
    }

    @Test
    fun anotherAnswerOfThePlaintextRoute_goesOnAsItIs_andASuccessEndsTheWait() {
        every { dialer.paramsFor(AGENT, Purpose.REQUESTS) } returns null
        val strict = SecureRequestInterceptor(dialer, SecureRequestChannels(relay, monitor, scope), strictGate)
        val url = "https://relay.test/proxy/$AGENT/api/sessions"

        proxyAnswer = 403 to """{"detail":"User does not own this agent"}"""
        val forbidden = call(url, interceptor = strict)
        proxyAnswer = 200 to "[]"
        val served = call(url, interceptor = strict)

        assertEquals("User does not own this agent", forbidden.detail())
        assertEquals("[]", served.body!!.string())
        assertEquals(emptyList<String>(), strictGate.refused)
        assertEquals(listOf(AGENT), strictGate.served)
    }

    @Test
    fun aComputerThatKeepsItsOwnCustomTypes_getsItsSessionCreate400AsTheAgentSentIt() {
        pinned()
        relay.respond = { """{"request_id":${it["request_id"]},"status":400,"body":{"detail":"Unknown session kind"}}""" }
        val local = SecureRequestInterceptor(
            dialer, SecureRequestChannels(relay, monitor, scope), customTypesLocal = { it == AGENT },
        )

        val response = call(
            "https://relay.test/proxy/$AGENT/api/sessions",
            method = "POST",
            body = """{"cli":"custom_0123456789ab"}""",
            interceptor = local,
        )

        assertEquals(400, response.code)
        assertEquals("Unknown session kind", response.detail())
    }

    /** Waits one window after a refusal, and keeps what the interceptor told it. */
    private class FakeStrictModeGate : StrictModeGate {
        private var wait = 0L
        val refused = ArrayList<String>()
        val served = ArrayList<String>()

        override fun secureChannelRequired(agentId: String) {
            refused += agentId
            wait = StrictModeGate.STRICT_RETRY_MS
        }

        override fun plaintextServed(agentId: String) {
            served += agentId
            wait = 0L
        }

        override fun claimPlaintextTry(agentId: String): Long = wait
    }
    private companion object {
        const val AGENT = "agent-1"
    }
}
