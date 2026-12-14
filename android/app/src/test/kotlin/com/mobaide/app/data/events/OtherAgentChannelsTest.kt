package com.mobaide.app.data.events

import com.mobaide.app.data.auth.SessionManager.AuthState
import com.mobaide.app.data.network.ApiException
import com.mobaide.app.data.network.WsEvent
import java.util.Base64
import java.util.concurrent.CopyOnWriteArrayList
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test

/**
 * The sessions panel's channels to other agents: counted holds with a linger,
 * a minted token per agent that never leaves memory, and the rule that an auth
 * loss closes everything. Sockets and the mint are fakes; time is virtual.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class OtherAgentChannelsTest {

    private class FakeSocket(val agentId: String, val token: () -> String?, val onStopped: (Boolean) -> Unit) :
        AgentEventsSocket {
        override val events = MutableSharedFlow<WsEvent>(extraBufferCapacity = 16)
        val connectTokens = mutableListOf<String?>()
        var disconnected = false
        override fun connect() {
            connectTokens += token()
        }
        override fun disconnect() {
            disconnected = true
        }
    }

    private inner class Fixture(scope: TestScope, http: OkHttpClient = OkHttpClient()) {
        val auth = MutableStateFlow<AuthState>(AuthState.FullyConnected)
        val sockets = mutableListOf<FakeSocket>()
        val mints = mutableListOf<String>()
        private val clock = scope.testScheduler

        /** A JWT good for ten minutes from now. */
        private fun jwt(n: Int): String {
            val enc = Base64.getUrlEncoder().withoutPadding()
            val exp = (clock.currentTime + 600_000) / 1000
            return "h." + enc.encodeToString("""{"exp":$exp,"n":$n}""".toByteArray()) + ".s"
        }

        val channels = OtherAgentChannels(
            authState = auth,
            connectedAgentId = { "a1" },
            sockets = { agentId, token, onStopped -> FakeSocket(agentId, token, onStopped).also { sockets += it } },
            mintToken = { agentId -> mints += agentId; jwt(mints.size) },
            http = http,
            relayUrl = { "https://relay.test" },
            scope = scope.backgroundScope,
            nowMs = { clock.currentTime },
        )

        fun socketsOf(agentId: String) = sockets.filter { it.agentId == agentId }
    }

    @Test
    fun holds_shareOneChannelPerAgent_andCloseItOnlyALingerAfterTheLastRelease() = runTest {
        val fx = Fixture(this)
        val first = fx.channels.acquire("a2")
        val second = fx.channels.acquire("a2")
        fx.channels.acquire("a1")
        runCurrent()
        assertEquals("the connected agent's lists come from its own bus", listOf("a2"), fx.sockets.map { it.agentId })

        first.release()
        first.release()
        second.release()
        advanceTimeBy(OtherAgentChannels.LINGER_MS - 1_000)
        // A panel reopened, or a new session screen, within the linger keeps the socket.
        val third = fx.channels.acquire("a2")
        advanceTimeBy(OtherAgentChannels.LINGER_MS * 2)
        assertEquals(1, fx.sockets.size)
        assertFalse(fx.sockets.single().disconnected)

        third.release()
        advanceTimeBy(OtherAgentChannels.LINGER_MS + 1)
        assertTrue(fx.sockets.single().disconnected)
        assertEquals(emptyMap<String, OtherAgentState>(), fx.channels.states.value)
    }

    @Test
    fun token_isMintedOnce_reusedAcrossReconnects_andMintedAgainAfterARejectionOrExpiry() = runTest {
        val fx = Fixture(this)
        fx.channels.acquire("a2")
        runCurrent()
        val token = fx.sockets.last().connectTokens.single()

        // A socket that stops for a reason other than its token reconnects with it.
        fx.sockets.last().onStopped(false)
        advanceTimeBy(60_001)
        assertEquals(listOf(token), fx.sockets.last().connectTokens)
        assertEquals(1, fx.mints.size)

        // 4001 / HTTP 401: the agent refused the token.
        fx.sockets.last().onStopped(true)
        advanceTimeBy(60_001)
        assertEquals(2, fx.mints.size)
        val renewed = fx.sockets.last().connectTokens.single()
        assertTrue(renewed != token)

        // Within a minute of its expiry, the token is no longer handed to a new
        // attempt: that attempt opens nothing, and the loop mints again.
        advanceTimeBy(600_000 - 60_000)
        assertNull(fx.sockets.last().token())
        fx.sockets.last().onStopped(false)
        advanceTimeBy(60_001)
        assertEquals(3, fx.mints.size)
        assertEquals(listOf("a2", "a2", "a2"), fx.mints)
    }

    @Test
    fun channel_keepsOnlyItsAgentsLists_andAnAuthLossClosesItAndForgetsTheToken() = runTest {
        val fx = Fixture(this)
        fx.channels.acquire("a2")
        runCurrent()
        val socket = fx.sockets.single()

        socket.events.emit(WsEvent.Connected)
        socket.events.emit(
            WsEvent.Message(
                """{"type":"sessions.changed","payload":{"sessions":[
                    {"session_id":"s1","state":"running","created_at":"t"}]}}""",
            ),
        )
        socket.events.emit(
            WsEvent.Message(
                """{"type":"session.updated","payload":{"session":
                    {"session_id":"s2","state":"starting","created_at":"t"}}}""",
            ),
        )
        socket.events.emit(
            WsEvent.Message("""{"type":"projects.changed","payload":{"projects":[{"name":"web","path":"/p/web"}]}}"""),
        )
        socket.events.emit(WsEvent.Message("""{"type":"session.output","payload":{"session_id":"s1"}}"""))
        runCurrent()
        val state = fx.channels.states.value.getValue("a2")
        assertTrue(state.connected && state.synced)
        assertEquals(listOf("s1", "s2"), state.sessions.map { it.session_id })
        assertEquals(listOf("web"), state.workspaces.map { it.name })

        // A dropped socket's list is not the agent's word any more.
        socket.events.emit(WsEvent.Disconnected)
        runCurrent()
        assertFalse(fx.channels.states.value.getValue("a2").synced)

        fx.auth.value = AuthState.Unauthenticated
        runCurrent()
        assertTrue(socket.disconnected)
        assertEquals(emptyMap<String, OtherAgentState>(), fx.channels.states.value)

        // The panel still holds it: the next sign-in reopens it with a new token.
        fx.auth.value = AuthState.FullyConnected
        runCurrent()
        assertEquals(2, fx.sockets.size)
        assertEquals(2, fx.mints.size)
    }

    @Test
    fun stopSession_usesThatAgentsToken_retriesOnceOnA401_andCountsA404AsStopped() = runTest {
        val requests = CopyOnWriteArrayList<Request>()
        val codes = ArrayDeque(listOf(401, 204, 404, 500))
        val http = OkHttpClient.Builder()
            .addInterceptor { chain ->
                requests += chain.request()
                Response.Builder()
                    .request(chain.request())
                    .protocol(Protocol.HTTP_1_1)
                    .code(synchronized(codes) { codes.removeFirst() })
                    .message("test")
                    .body("""{"detail":"x"}""".toResponseBody())
                    .build()
            }
            .build()
        val fx = Fixture(this, http)

        fx.channels.stopSession("a2", "s1", force = true, removeWorktree = true)
        assertEquals(2, requests.size)
        assertEquals(
            "https://relay.test/proxy/a2/api/sessions/s1?force=true&remove_worktree=true",
            requests[1].url.toString(),
        )
        assertEquals("DELETE", requests[1].method)
        // The refused token was dropped and a new one minted for the retry.
        assertTrue(requests[0].header("Authorization") != requests[1].header("Authorization"))
        assertTrue(requests[1].header("Authorization")!!.startsWith("Bearer h."))

        fx.channels.stopSession("a2", "s1", force = false, removeWorktree = false)
        assertEquals("https://relay.test/proxy/a2/api/sessions/s1", requests[2].url.toString())

        try {
            fx.channels.stopSession("a2", "s1", force = false, removeWorktree = false)
            fail("a 500 is a failed stop")
        } catch (e: ApiException) {
            assertEquals(500, e.code)
        }
        try {
            fx.channels.stopSession("a2", "../s1", force = false, removeWorktree = false)
            fail("an ID that could change the path is refused")
        } catch (e: ApiException) {
            assertEquals(400, e.code)
        }
        assertEquals(4, requests.size)
    }

    @Test
    fun reorderWorkspaces_patchesThatAgent_andPutsItsAnswerIntoTheOpenChannelOnly() = runTest {
        val requests = CopyOnWriteArrayList<Request>()
        val http = OkHttpClient.Builder()
            .addInterceptor { chain ->
                requests += chain.request()
                Response.Builder()
                    .request(chain.request())
                    .protocol(Protocol.HTTP_1_1)
                    .code(200)
                    .message("test")
                    .body("""[{"name":"b","path":"/w/b","order":0},{"name":"a","path":"/w/a","order":1}]""".toResponseBody())
                    .build()
            }
            .build()
        val fx = Fixture(this, http)
        val hold = fx.channels.acquire("a2")
        runCurrent()
        val socket = fx.sockets.single()
        socket.events.emit(WsEvent.Connected)
        socket.events.emit(
            WsEvent.Message("""{"type":"projects.changed","payload":{"projects":[{"name":"a","path":"/w/a"},{"name":"b","path":"/w/b"}]}}"""),
        )
        runCurrent()
        assertEquals(listOf("a", "b"), fx.channels.states.value.getValue("a2").workspaces.map { it.name })

        val saved = fx.channels.reorderWorkspaces("a2", listOf("b", "a"))

        assertEquals("https://relay.test/proxy/a2/api/projects/order", requests.single().url.toString())
        assertEquals("PATCH", requests.single().method)
        assertEquals(listOf("b", "a"), saved.map { it.name })
        assertEquals(listOf("b", "a"), fx.channels.states.value["a2"]?.workspaces?.map { it.name })

        // No open channel: the answer is returned, but no state is made up for it.
        fx.channels.reorderWorkspaces("a3", listOf("b", "a"))
        assertNull(fx.channels.states.value["a3"])
        hold.release()
    }
}
