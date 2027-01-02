package com.mobaide.app.data.securechannel

import android.content.Context
import com.mobaide.app.data.auth.AuthInterceptor
import com.mobaide.app.data.auth.DeviceIdentityStore
import com.mobaide.app.data.auth.EncryptedPrefsFiles
import com.mobaide.app.data.auth.SessionManager
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.auth.openEncryptedPrefs
import com.mobaide.app.data.network.ApiException
import com.mobaide.app.data.network.RestApi
import com.mobaide.app.data.network.WebSocketConnection
import com.mobaide.app.data.network.WsEvent
import com.mobaide.app.data.network.dto.ChatRespondRequest
import com.mobaide.app.data.network.dto.CreateSessionRequest
import com.mobaide.app.di.NetworkModule
import com.mobaide.app.di.RepositoryModule
import io.mockk.coEvery
import io.mockk.every
import io.mockk.mockk
import io.mockk.mockkStatic
import io.mockk.unmockkStatic
import java.io.IOException
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import okhttp3.Interceptor
import okhttp3.OkHttpClient
import okhttp3.Request
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

/**
 * A device with no pinned key for the connected computer, on the key store,
 * the clients and the WebSocket manager as the app wires them. Only the
 * network is a fake: every request that would leave the device ends in
 * [network], a WebSocket upgrade too.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class DeviceWithoutPinTest {

    private val network = LinkedBlockingQueue<Request>()
    private val recorder = Interceptor { chain ->
        network += chain.request()
        throw IOException("no network in a test")
    }
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val connections = ArrayList<WebSocketConnection>()
    private lateinit var context: Context
    private lateinit var manager: SecureChannelManager
    private lateinit var restApi: RestApi
    private lateinit var connect: (path: String) -> WebSocketConnection

    @Before
    fun setUp() {
        context = RuntimeEnvironment.getApplication()
        context.deleteSharedPreferences(EncryptedPrefsFiles.SECURE_CHANNEL)
        val prefs = context.getSharedPreferences(EncryptedPrefsFiles.SECURE_CHANNEL, Context.MODE_PRIVATE)
        mockkStatic(ENCRYPTED_PREFS_FILE_CLASS)
        every { openEncryptedPrefs(any(), EncryptedPrefsFiles.SECURE_CHANNEL, any(), false) } returns prefs

        val tokenStore = mockk<TokenStore>()
        every { tokenStore.isAccessTokenExpiringSoon() } returns false
        every { tokenStore.getAccessToken() } returns "agent-token"
        every { tokenStore.getRelayServerUrl() } returns "https://relay.test"
        every { tokenStore.getAgentId() } returns AGENT
        every { tokenStore.getEffectiveBaseUrl() } returns "https://relay.test/proxy/$AGENT"
        val sessionManager = mockk<SessionManager>(relaxed = true)
        every { sessionManager.isLoggedIn() } returns true
        val deviceIdentityStore = mockk<DeviceIdentityStore>()
        every { deviceIdentityStore.getDeviceName() } returns "Pixel 9"
        coEvery { deviceIdentityStore.getOrCreateDeviceId() } returns "0f8fad5b-d9cb-469f-a165-70867728950e"

        manager = SecureChannelManager(openKeyStore = { SecureChannelKeyStore(context) }, currentUserId = { USER })
        manager.load()
        val dialer = SecureDialer(manager, deviceIdentityStore)
        val channels = SecureRequestChannels(OkHttpClient.Builder().addInterceptor(recorder).build(), manager, scope)
        val client = NetworkModule.provideOkHttpClient(
            AuthInterceptor(tokenStore, sessionManager),
            SecureRequestInterceptor(dialer, channels),
        ).newBuilder().addInterceptor(recorder).build()
        restApi = RestApi(client, tokenStore)
        val webSockets = RepositoryModule.provideWebSocketManager(
            client = client,
            userClient = client,
            tokenStore = tokenStore,
            sessionManager = sessionManager,
            userIdentityStore = mockk(relaxed = true),
            secureChannelManager = manager,
            secureDialer = dialer,
            secureSockets = SecureSocketOpener(manager, scope),
        )
        connect = { path -> webSockets.createConnection(path).also { connections += it; it.connect() } }
    }

    @After
    fun tearDown() {
        connections.forEach { it.disconnect() }
        scope.cancel()
        unmockkStatic(ENCRYPTED_PREFS_FILE_CLASS)
        context.deleteSharedPreferences(EncryptedPrefsFiles.SECURE_CHANNEL)
    }

    private fun WebSocketConnection.awaitDisconnected() = runBlocking {
        withTimeout(5_000) { events.first { it == WsEvent.Disconnected } }
    }

    @Test
    fun anApiCallToTheComputer_reachesNoNetwork_andEndsWithTheReason() {
        val calls = listOf<Pair<String, suspend () -> Unit>>(
            "sessions list" to { restApi.listSessions() },
            "create session" to { restApi.createSession(CreateSessionRequest(workspace_name = "web")) },
            "stop session" to { restApi.deleteSession("s1") },
            "chat answer" to { restApi.respondToChatRequest("s1", ChatRespondRequest("r1", ChatRespondRequest.ALLOW)) },
            "terminal scrollback" to { restApi.getScrollback("s1") },
            "git" to { restApi.getSessionGitStatus("s1", etag = null) },
            "workspaces" to { restApi.getWorkspaces() },
            "auto scan" to { restApi.getAutoScanList() },
            "voice" to { restApi.getVoiceStatus() },
            "settings" to { restApi.getAgentSettings() },
            "version" to { restApi.getAgentVersion() },
        )

        for ((name, call) in calls) {
            val refused = assertThrows(name, ApiException::class.java) { runBlocking { call() } }
            assertEquals(name, 503, refused.code)
            assertTrue(name, refused.errorBody.contains("This computer accepts only encrypted devices."))
        }
        assertNull(network.peek())

        // With the pin the same call goes out, on the secure channel only.
        manager.pin(AGENT, X25519KeyPair.generate().publicKey, replace = false, enrolledWith = manager.deviceKey())
        assertThrows(ApiException::class.java) { runBlocking { restApi.listSessions() } }
        assertTrue(network.isNotEmpty())
        assertEquals(setOf("/relay/ws/secure/$AGENT/requests"), network.map { it.url.encodedPath }.toSet())
    }

    @Test
    fun theSocketsOfTheOpenScreens_reachNoNetwork_andOpenEncryptedOnceTheDeviceGetsItsPin() {
        // Events, the sessions list, Auto Scan, and one session: a terminal and a chat use the same path.
        val open = listOf("ws/events", "ws/sessions", "ws/autoscan", "ws/session/s1").map(connect)
        open.forEach { it.awaitDisconnected() }
        assertNull(network.peek())

        manager.pin(AGENT, X25519KeyPair.generate().publicKey, replace = false, enrolledWith = manager.deviceKey())

        val opened = List(open.size) { checkNotNull(network.poll(5, TimeUnit.SECONDS)) { "a socket stayed closed" } }
        assertEquals(
            setOf("events", "sessions_list", "autoscan", "session_io").map { "/relay/ws/secure/$AGENT/$it" }.toSet(),
            opened.map { it.url.encodedPath }.toSet(),
        )
        assertTrue(opened.all { it.header("Upgrade") == "websocket" })
    }

    private companion object {
        const val AGENT = "agent-1"
        const val USER = "user-1"
        const val ENCRYPTED_PREFS_FILE_CLASS = "com.mobaide.app.data.auth.EncryptedPrefsKt"
    }
}
