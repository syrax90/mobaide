package com.mobaide.app.data.auth

import app.cash.turbine.test
import com.mobaide.app.data.local.PreferencesStore
import io.mockk.coEvery
import io.mockk.coVerify
import io.mockk.every
import io.mockk.mockk
import io.mockk.slot
import io.mockk.verify
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import okhttp3.Call
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.ResponseBody
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.IOException
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicReference

/**
 * Unit tests for [SessionManager] — covers:
 *
 *  - Three-tier auth state (`Unauthenticated`, `UserOnly`, `FullyConnected`)
 *  - Terminal vs transient refresh failure distinction (401 clears
 *    agent tokens → `UserOnly` if user identity exists; IOException / 5xx
 *    keeps tokens).
 *  - Single-flight coalescing of concurrent callers (N parallel
 *    [SessionManager.refresh] calls must produce exactly ONE HTTP
 *    round-trip).
 *  - State transitions: `markUserLoggedIn`, `markAgentConnected`,
 *    `forceLogout`, `agentDisconnect`, `userLogout`.
 */
class SessionManagerTest {

    // ---- Helpers ------------------------------------------------------------

    private val jsonType = "application/json".toMediaType()

    private fun responseFor(
        req: Request,
        code: Int,
        bodyJson: String,
    ): Response = Response.Builder()
        .request(req)
        .protocol(Protocol.HTTP_1_1)
        .code(code)
        .message(if (code in 200..299) "OK" else "ERR")
        .body(bodyJson.toResponseBody(jsonType))
        .build()

    private fun stubTokenStore(
        refresh: String? = "refresh-initial",
        access: String? = "access-initial",
        relayServerUrl: String? = "https://example.com",
    ): TokenStore {
        val store = mockk<TokenStore>(relaxUnitFun = true)
        every { store.getRefreshToken() } returns refresh
        every { store.getAccessToken() } returns access
        every { store.getRelayServerUrl() } returns relayServerUrl
        every { store.isLoggedIn() } returns (access != null && refresh != null && relayServerUrl != null)
        return store
    }

    private fun stubUserIdentityStore(loggedIn: Boolean = false): UserIdentityStore {
        val store = mockk<UserIdentityStore>(relaxUnitFun = true)
        every { store.isUserLoggedIn() } returns loggedIn
        return store
    }

    private fun newSessionManager(
        tokenStore: TokenStore,
        userIdentityStore: UserIdentityStore,
        refreshClient: OkHttpClient,
        preferencesStore: PreferencesStore = mockk(relaxed = true),
    ): SessionManager =
        SessionManager(tokenStore, userIdentityStore, preferencesStore, refreshClient)

    // ---- Initial state ------------------------------------------------------

    @Test
    fun initialState_fullyConnected_whenBothStoresHaveTokens() {
        val store = stubTokenStore()
        val userStore = stubUserIdentityStore(loggedIn = true)
        val client = mockk<OkHttpClient>()
        val sm = newSessionManager(store, userStore, client)

        assertTrue(sm.isLoggedIn())
        assertTrue(sm.isUserAuthenticated())
        assertEquals(SessionManager.AuthState.FullyConnected, sm.authState.value)
    }

    @Test
    fun initialState_userOnly_whenOnlyUserStoreHasTokens() {
        val store = stubTokenStore(refresh = null, access = null, relayServerUrl = null)
        val userStore = stubUserIdentityStore(loggedIn = true)
        val client = mockk<OkHttpClient>()
        val sm = newSessionManager(store, userStore, client)

        assertEquals(false, sm.isLoggedIn())
        assertTrue(sm.isUserAuthenticated())
        assertEquals(SessionManager.AuthState.UserOnly, sm.authState.value)
    }

    // ---- State transitions --------------------------------------------------

    @Test
    fun tryMarkAgentConnected_whenSignedIn_runsPersist_andSetsFullyConnected() {
        val store = stubTokenStore(refresh = null, access = null, relayServerUrl = null)
        val userStore = stubUserIdentityStore(loggedIn = false)
        val sm = newSessionManager(store, userStore, mockk<OkHttpClient>())
        sm.markUserLoggedIn()
        var persisted = 0

        val connected = sm.tryMarkAgentConnected { persisted++ }

        assertTrue(connected)
        assertEquals(1, persisted)
        assertEquals(SessionManager.AuthState.FullyConnected, sm.authState.value)
    }

    @Test
    fun tryMarkAgentConnected_whenSignedOut_skipsPersist_andStaysUnauthenticated() {
        val store = stubTokenStore(refresh = null, access = null, relayServerUrl = null)
        val userStore = stubUserIdentityStore(loggedIn = false)
        val sm = newSessionManager(store, userStore, mockk<OkHttpClient>())
        var persisted = 0

        val connected = sm.tryMarkAgentConnected { persisted++ }

        assertEquals(false, connected)
        assertEquals(0, persisted)
        assertEquals(SessionManager.AuthState.Unauthenticated, sm.authState.value)
    }

    @Test
    fun agentDisconnect_transitionsToUserOnly() {
        val store = stubTokenStore()
        val userStore = stubUserIdentityStore(loggedIn = true)
        val client = mockk<OkHttpClient>()
        val sm = newSessionManager(store, userStore, client)
        assertEquals(SessionManager.AuthState.FullyConnected, sm.authState.value)

        sm.agentDisconnect()

        verify(exactly = 1) { store.clear() }
        assertEquals(SessionManager.AuthState.UserOnly, sm.authState.value)
    }

    @Test
    fun forceLogout_isIdempotent() {
        val store = stubTokenStore()
        val userStore = stubUserIdentityStore(loggedIn = true)
        val client = mockk<OkHttpClient>()
        val sm = newSessionManager(store, userStore, client)

        sm.forceLogout()
        sm.forceLogout()
        sm.forceLogout()

        // forceLogout delegates to invalidateUserSession(Manual), which is idempotent:
        // the second and third calls short-circuit because the state is already
        // Unauthenticated after the first call — so store.clear() is called exactly once.
        verify(exactly = 1) { store.clear() }
        assertEquals(SessionManager.AuthState.Unauthenticated, sm.authState.value)
    }

    // The purge is launched on the manager's own IO scope (invalidateUserSession
    // is @Synchronized and the DataStore write suspends), so these verifications
    // wait for it rather than running on runTest's virtual clock.

    @Test
    fun userLogout_purgesEveryAgentRecentCustomPathBucket() {
        val store = stubTokenStore()
        val userStore = stubUserIdentityStore(loggedIn = true)
        val client = mockk<OkHttpClient>()
        val prefs = mockk<PreferencesStore>(relaxed = true)
        val sm = newSessionManager(store, userStore, client, prefs)

        sm.userLogout()

        coVerify(timeout = 2000, exactly = 1) { prefs.removeAllRecentCustomPaths() }
    }

    @Test
    fun invalidateUserSession_onAccountRemoved_purgesRecentCustomPaths() {
        // The paths name the user's own workstation, so a deleted account must
        // not leave them for whoever signs in on this device next.
        val store = stubTokenStore()
        val userStore = stubUserIdentityStore(loggedIn = true)
        val client = mockk<OkHttpClient>()
        val prefs = mockk<PreferencesStore>(relaxed = true)
        val sm = newSessionManager(store, userStore, client, prefs)

        sm.invalidateUserSession(SessionManager.InvalidationReason.AccountRemoved)

        coVerify(timeout = 2000, exactly = 1) { prefs.removeAllRecentCustomPaths() }
    }

    @Test
    fun agentDisconnect_keepsRecentCustomPaths() {
        // An agent switch is not an identity change: the recents survive it even
        // though agentDisconnect clears the agent tokens next to them. The
        // sign-out below is the barrier that makes the count meaningful.
        val store = stubTokenStore()
        val userStore = stubUserIdentityStore(loggedIn = true)
        val client = mockk<OkHttpClient>()
        val prefs = mockk<PreferencesStore>(relaxed = true)
        val sm = newSessionManager(store, userStore, client, prefs)

        sm.agentDisconnect()
        sm.userLogout()

        coVerify(timeout = 2000, exactly = 1) { prefs.removeAllRecentCustomPaths() }
    }

    @Test
    fun invalidateUserSession_whenPurgeFails_signsOutWithoutEscapingTheCoroutine() {
        // The purge is a bare `launch` on a scope with no
        // CoroutineExceptionHandler: an unguarded DataStore fault would reach
        // the thread's uncaught handler, so a corrupt prefs file would turn
        // every token expiry into a crash instead of a sign-out.
        val purgeFailure = "recent-custom-paths purge failed"
        val store = stubTokenStore()
        val userStore = stubUserIdentityStore(loggedIn = true)
        val client = mockk<OkHttpClient>()
        val prefs = mockk<PreferencesStore>(relaxed = true)
        coEvery { prefs.removeAllRecentCustomPaths() } throws IOException(purgeFailure)
        val sm = newSessionManager(store, userStore, client, prefs)

        val escaped = AtomicReference<Throwable?>(null)
        val escapeSeen = CountDownLatch(1)
        val previousHandler = Thread.getDefaultUncaughtExceptionHandler()
        Thread.setDefaultUncaughtExceptionHandler { thread, thrown ->
            if (generateSequence(thrown) { it.cause }.any { it.message == purgeFailure }) {
                escaped.set(thrown)
                escapeSeen.countDown()
            } else {
                previousHandler?.uncaughtException(thread, thrown)
            }
        }
        try {
            sm.invalidateUserSession(SessionManager.InvalidationReason.TokenRejected)
            coVerify(timeout = 2000, exactly = 1) { prefs.removeAllRecentCustomPaths() }
            // The throw unwinds on the IO thread just after the mock records the
            // call, so wait for it rather than racing it.
            escapeSeen.await(500, TimeUnit.MILLISECONDS)
        } finally {
            Thread.setDefaultUncaughtExceptionHandler(previousHandler)
        }

        assertNull("purge failure reached the thread's uncaught handler", escaped.get())
        assertEquals(SessionManager.AuthState.Unauthenticated, sm.authState.value)
        verify { userStore.clearUserSession() }
        verify { store.clear() }
    }

    // ---- Refresh: happy path -----------------------------------------------

    @Test
    fun refresh_onSuccess_savesRotatedTokens_andEmitsFullyConnected() = runTest {
        val store = stubTokenStore(refresh = "r-1", access = "a-1", relayServerUrl = "https://example.com")
        val userStore = stubUserIdentityStore(loggedIn = true)
        every { store.getRefreshToken() } returns "r-1"
        every { store.getRelayServerUrl() } returns "https://example.com"

        val client = mockk<OkHttpClient>()
        val reqSlot = slot<Request>()
        val call = mockk<Call>()
        every { client.newCall(capture(reqSlot)) } returns call
        every { call.execute() } answers {
            responseFor(
                reqSlot.captured,
                200,
                bodyJson = """{"access_token":"a-2","refresh_token":"r-2"}""",
            )
        }

        val sm = newSessionManager(store, userStore, client)

        val result = sm.refresh()

        assertEquals(SessionManager.RefreshResult.Success, result)
        verify(exactly = 1) { store.saveTokens("a-2", "r-2") }
        assertEquals(SessionManager.AuthState.FullyConnected, sm.authState.value)
        assertEquals("https://example.com/api/mobile/refresh", reqSlot.captured.url.toString())
        assertEquals("POST", reqSlot.captured.method)
    }

    // ---- Refresh: terminal (401) -------------------------------------------

    @Test
    fun refresh_on401_clearsAgentTokens_andFallsBackToUserOnly() = runTest {
        val store = stubTokenStore()
        val userStore = stubUserIdentityStore(loggedIn = true)
        val client = mockk<OkHttpClient>()
        val call = mockk<Call>()
        val reqSlot = slot<Request>()
        every { client.newCall(capture(reqSlot)) } returns call
        every { call.execute() } answers {
            responseFor(reqSlot.captured, 401, """{"detail":"invalid_token"}""")
        }

        val sm = newSessionManager(store, userStore, client)

        val result = sm.refresh()

        assertEquals(SessionManager.RefreshResult.Terminal, result)
        verify(exactly = 1) { store.clear() }
        // User identity still exists → fall back to UserOnly, not Unauthenticated
        assertEquals(SessionManager.AuthState.UserOnly, sm.authState.value)
    }

    @Test
    fun refresh_on401_withNoUserIdentity_emitsUnauthenticated() = runTest {
        val store = stubTokenStore()
        val userStore = stubUserIdentityStore(loggedIn = false)
        val client = mockk<OkHttpClient>()
        val call = mockk<Call>()
        val reqSlot = slot<Request>()
        every { client.newCall(capture(reqSlot)) } returns call
        every { call.execute() } answers {
            responseFor(reqSlot.captured, 401, """{"detail":"invalid_token"}""")
        }

        val sm = newSessionManager(store, userStore, client)

        val result = sm.refresh()

        assertEquals(SessionManager.RefreshResult.Terminal, result)
        verify(exactly = 1) { store.clear() }
        assertEquals(SessionManager.AuthState.Unauthenticated, sm.authState.value)
    }

    @Test
    fun refresh_whenRefreshTokenIsMissing_isTerminal_withoutHittingNetwork() = runTest {
        val store = stubTokenStore(refresh = null)
        val userStore = stubUserIdentityStore(loggedIn = true)
        every { store.getRefreshToken() } returns null
        val client = mockk<OkHttpClient>()

        val sm = newSessionManager(store, userStore, client)

        val result = sm.refresh()

        assertEquals(SessionManager.RefreshResult.Terminal, result)
        verify(exactly = 0) { client.newCall(any()) }
        verify(exactly = 1) { store.clear() }
        assertEquals(SessionManager.AuthState.UserOnly, sm.authState.value)
    }

    // ---- Refresh: transient (IOException / 5xx) -----------------------------

    @Test
    fun refresh_onIoException_isTransient_andDoesNotClearTokens() = runTest {
        val store = stubTokenStore()
        val userStore = stubUserIdentityStore(loggedIn = true)
        val client = mockk<OkHttpClient>()
        val call = mockk<Call>()
        every { client.newCall(any()) } returns call
        every { call.execute() } throws IOException("network down")

        val sm = newSessionManager(store, userStore, client)

        val result = sm.refresh()

        assertEquals(SessionManager.RefreshResult.Transient, result)
        verify(exactly = 0) { store.clear() }
        assertEquals(SessionManager.AuthState.FullyConnected, sm.authState.value)
    }

    @Test
    fun refresh_on500_isTransient_andDoesNotClearTokens() = runTest {
        val store = stubTokenStore()
        val userStore = stubUserIdentityStore(loggedIn = true)
        val client = mockk<OkHttpClient>()
        val call = mockk<Call>()
        val reqSlot = slot<Request>()
        every { client.newCall(capture(reqSlot)) } returns call
        every { call.execute() } answers {
            responseFor(reqSlot.captured, 500, """{"detail":"internal"}""")
        }

        val sm = newSessionManager(store, userStore, client)

        val result = sm.refresh()

        assertEquals(SessionManager.RefreshResult.Transient, result)
        verify(exactly = 0) { store.clear() }
        assertEquals(SessionManager.AuthState.FullyConnected, sm.authState.value)
    }

    // ---- Single-flight coalescing ------------------------------------------

    @Test
    fun refresh_isSingleFlight_concurrentCallersShareOneHttpCall() = runTest {
        val store = stubTokenStore()
        val userStore = stubUserIdentityStore(loggedIn = true)
        val client = mockk<OkHttpClient>()
        val call = mockk<Call>()
        val newCallCount = AtomicInteger(0)
        val reqSlot = slot<Request>()
        every { client.newCall(capture(reqSlot)) } answers {
            newCallCount.incrementAndGet()
            call
        }
        val releaseExecute = CompletableDeferred<Unit>()
        every { call.execute() } answers {
            runBlocking { releaseExecute.await() }
            responseFor(
                reqSlot.captured,
                200,
                bodyJson = """{"access_token":"a-new","refresh_token":"r-new"}""",
            )
        }

        val sm = newSessionManager(store, userStore, client)

        val pending = (1..10).map { async { sm.refresh() } }
        // Every caller reaches refresh() while the first HTTP call is held open.
        runCurrent()
        releaseExecute.complete(Unit)
        val results = pending.awaitAll()

        assertEquals(10, results.size)
        assertTrue(
            "all callers must see Success",
            results.all { it == SessionManager.RefreshResult.Success },
        )
        assertEquals(
            "single-flight should coalesce to exactly one HTTP call",
            1,
            newCallCount.get(),
        )
        verify(exactly = 1) { store.saveTokens("a-new", "r-new") }
    }

    // ---- Mid-flight forceLogout -------------------------------------------

    @Test
    fun refresh_whenForceLogoutCalledMidFlight_returnsTerminal_withoutThrowing() {
        val store = stubTokenStore()
        val userStore = stubUserIdentityStore(loggedIn = true)
        val client = mockk<OkHttpClient>()
        val call = mockk<Call>()
        val releaseExecute = CompletableDeferred<Unit>()
        val reqSlot = slot<Request>()
        val executeEntered = CompletableDeferred<Unit>()
        every { client.newCall(capture(reqSlot)) } returns call
        every { call.execute() } answers {
            executeEntered.complete(Unit)
            runBlocking { releaseExecute.await() }
            responseFor(
                reqSlot.captured,
                200,
                bodyJson = """{"access_token":"a","refresh_token":"r"}""",
            )
        }

        val sm = newSessionManager(store, userStore, client)

        runBlocking {
            val winner = async(Dispatchers.IO) { sm.refresh() }
            executeEntered.await()

            sm.forceLogout()
            releaseExecute.complete(Unit)

            val result = winner.await()
            assertEquals(SessionManager.RefreshResult.Terminal, result)
            assertEquals(SessionManager.AuthState.Unauthenticated, sm.authState.value)
        }
    }

    // ---- Late completer after a cancelling transition ----------------------
    //
    // Cancelling the in-flight Deferred cannot stop the blocking execute(), so
    // the superseded refresh still reaches its completer once the answer lands.

    private class HeldRefresh(
        val client: OkHttpClient,
        val entered: CompletableDeferred<Unit> = CompletableDeferred(),
        val release: CompletableDeferred<Unit> = CompletableDeferred(),
        // doRefresh closes the response after its completer returns.
        val completed: CountDownLatch = CountDownLatch(1),
    )

    private fun heldRefresh(code: Int, bodyJson: String): HeldRefresh {
        val held = HeldRefresh(mockk<OkHttpClient>())
        val call = mockk<Call>()
        val reqSlot = slot<Request>()
        every { held.client.newCall(capture(reqSlot)) } returns call
        every { call.execute() } answers {
            held.entered.complete(Unit)
            runBlocking { held.release.await() }
            val body = bodyJson.toResponseBody(jsonType)
            responseFor(reqSlot.captured, code, bodyJson).newBuilder()
                .body(
                    object : ResponseBody() {
                        override fun contentType() = body.contentType()
                        override fun contentLength() = body.contentLength()
                        override fun source() = body.source()
                        override fun close() {
                            body.close()
                            held.completed.countDown()
                        }
                    },
                )
                .build()
        }
        return held
    }

    private fun refreshAcross(
        sm: SessionManager,
        held: HeldRefresh,
        transition: () -> Unit,
    ): SessionManager.RefreshResult = runBlocking {
        val caller = async(Dispatchers.IO) { sm.refresh() }
        held.entered.await()
        transition()
        held.release.complete(Unit)
        val result = caller.await()
        assertTrue("late refresh never finished", held.completed.await(5, TimeUnit.SECONDS))
        result
    }

    // Keeps the stored refresh token like the real store, so a late completer
    // can compare it with the token its request sent.
    private fun statefulTokenStore(): TokenStore {
        val refresh = AtomicReference<String?>("refresh-initial")
        val store = stubTokenStore()
        every { store.getRefreshToken() } answers { refresh.get() }
        every { store.clear() } answers { refresh.set(null) }
        every { store.saveTokens(any(), any()) } answers { refresh.set(secondArg()) }
        return store
    }

    private val incompatible = SessionManager.AuthState.IncompatibleServer(
        reason = "client_too_old",
        minClientVersion = 99,
        playStoreUrl = "market://details?id=com.mobaide.app",
        playStoreFallbackUrl = "https://play.google.com/store/apps/details?id=com.mobaide.app",
    )

    @Test
    fun refresh_lateSuccessAfterAgentDisconnect_keepsTokensCleared_andStaysUserOnly() {
        val store = statefulTokenStore()
        val userStore = stubUserIdentityStore(loggedIn = true)
        val held = heldRefresh(200, """{"access_token":"a-late","refresh_token":"r-late"}""")
        val sm = newSessionManager(store, userStore, held.client)

        val result = refreshAcross(sm, held) { sm.agentDisconnect() }

        assertEquals(SessionManager.RefreshResult.Terminal, result)
        verify(exactly = 0) { store.saveTokens(any(), any()) }
        verify(exactly = 1) { store.clear() }
        assertEquals(SessionManager.AuthState.UserOnly, sm.authState.value)
    }

    @Test
    fun refresh_lateSuccessAfterAgentSwitch_keepsNextAgentTokens_andNextRefreshStillApplies() {
        val store = statefulTokenStore()
        val userStore = stubUserIdentityStore(loggedIn = true)
        val held = heldRefresh(200, """{"access_token":"a-late","refresh_token":"r-late"}""")
        val sm = newSessionManager(store, userStore, held.client)

        val result = refreshAcross(sm, held) {
            sm.agentDisconnect()
            sm.tryMarkAgentConnected { store.saveTokens("a-next", "r-next") }
        }

        assertEquals(SessionManager.RefreshResult.Terminal, result)
        verify(exactly = 1) { store.saveTokens(any(), any()) }
        verify(exactly = 1) { store.saveTokens("a-next", "r-next") }
        assertEquals(SessionManager.AuthState.FullyConnected, sm.authState.value)

        // A refresh that starts after the switch is current, so its answer applies.
        val next = runBlocking { sm.refresh() }

        assertEquals(SessionManager.RefreshResult.Success, next)
        verify(exactly = 1) { store.saveTokens("a-late", "r-late") }
    }

    @Test
    fun refresh_late401AfterAgentSwitch_keepsNextAgentTokens_andStaysFullyConnected() {
        val store = statefulTokenStore()
        val userStore = stubUserIdentityStore(loggedIn = true)
        val held = heldRefresh(401, """{"detail":"invalid_token"}""")
        val sm = newSessionManager(store, userStore, held.client)

        val result = refreshAcross(sm, held) {
            sm.agentDisconnect()
            sm.tryMarkAgentConnected { store.saveTokens("a-next", "r-next") }
        }

        assertEquals(SessionManager.RefreshResult.Terminal, result)
        // The one clear() is agentDisconnect's own; the late 401 adds none.
        verify(exactly = 1) { store.clear() }
        verify(exactly = 1) { store.saveTokens(any(), any()) }
        verify(exactly = 1) { store.saveTokens("a-next", "r-next") }
        assertEquals(SessionManager.AuthState.FullyConnected, sm.authState.value)
    }

    @Test
    fun refresh_lateSuccessAfterIncompatibleServer_keepsUpgradeGate_andSavesRotatedPair() {
        // The server consumed the sent refresh token and the gate keeps the
        // stored tokens, so the late pair must be saved or the next refresh fails.
        val store = statefulTokenStore()
        val userStore = stubUserIdentityStore(loggedIn = true)
        val held = heldRefresh(200, """{"access_token":"a-late","refresh_token":"r-late"}""")
        val sm = newSessionManager(store, userStore, held.client)

        val result = refreshAcross(sm, held) { sm.markIncompatibleServer(incompatible) }

        assertEquals(SessionManager.RefreshResult.Terminal, result)
        verify(exactly = 1) { store.saveTokens(any(), any()) }
        verify(exactly = 1) { store.saveTokens("a-late", "r-late") }
        assertEquals(incompatible, sm.authState.value)
    }

    @Test
    fun refresh_late401AfterIncompatibleServer_keepsUpgradeGate_andTokens() {
        val store = statefulTokenStore()
        val userStore = stubUserIdentityStore(loggedIn = true)
        val held = heldRefresh(401, """{"detail":"invalid_token"}""")
        val sm = newSessionManager(store, userStore, held.client)

        val result = refreshAcross(sm, held) { sm.markIncompatibleServer(incompatible) }

        assertEquals(SessionManager.RefreshResult.Terminal, result)
        verify(exactly = 0) { store.clear() }
        assertEquals(incompatible, sm.authState.value)
    }

    // ---- invalidateUserSession / sessionEvents -----------------------------

    @Test
    fun invalidateUserSession_accountRemoved_clearsBothStores_andEmitsOnSessionEvents() = runTest {
        // 4010 (WS_CLOSE_ADMIN_REVOKED) on the user-scoped channel routes
        // here. The behaviour mirrors TokenRejected (both stores cleared,
        // state → Unauthenticated, event observable on sessionEvents) but
        // the *reason* is distinct so the login screen can render a
        // user-specific "account removed" message instead of the generic
        // "session expired" copy.
        val store = stubTokenStore()
        val userStore = stubUserIdentityStore(loggedIn = true)
        val client = mockk<OkHttpClient>()
        val sm = newSessionManager(store, userStore, client)

        sm.sessionEvents.test {
            sm.invalidateUserSession(SessionManager.InvalidationReason.AccountRemoved)
            val emitted = awaitItem()
            assertEquals(
                SessionManager.InvalidationReason.AccountRemoved,
                emitted,
            )
            cancelAndIgnoreRemainingEvents()
        }
        verify(exactly = 1) { store.clear() }
        verify(exactly = 1) { userStore.clearUserSession() }
        assertEquals(SessionManager.AuthState.Unauthenticated, sm.authState.value)
    }

    @Test
    fun invalidateUserSession_manual_doesNotEmitOnSessionEvents() = runTest {
        // Manual logout is user-initiated — no "session expired" toast needed.
        val store = stubTokenStore()
        val userStore = stubUserIdentityStore(loggedIn = true)
        val client = mockk<OkHttpClient>()
        val sm = newSessionManager(store, userStore, client)

        sm.sessionEvents.test {
            sm.invalidateUserSession(SessionManager.InvalidationReason.Manual)
            expectNoEvents()
        }
        assertEquals(SessionManager.AuthState.Unauthenticated, sm.authState.value)
    }

    @Test
    fun invalidateUserSession_isIdempotent_onSecondCall_doesNotReEmit() = runTest {
        // REST 401 and WS 4001 race on cold start. The second call finds
        // state already Unauthenticated and must short-circuit WITHOUT
        // re-emitting on sessionEvents — otherwise the snackbar fires twice.
        val store = stubTokenStore()
        val userStore = stubUserIdentityStore(loggedIn = true)
        val client = mockk<OkHttpClient>()
        val sm = newSessionManager(store, userStore, client)

        sm.sessionEvents.test {
            sm.invalidateUserSession(SessionManager.InvalidationReason.TokenRejected)
            assertEquals(
                SessionManager.InvalidationReason.TokenRejected,
                awaitItem(),
            )
            // Second call on an already-Unauthenticated session: no-op.
            sm.invalidateUserSession(SessionManager.InvalidationReason.TokenRejected)
            expectNoEvents()
            cancelAndIgnoreRemainingEvents()
        }
        verify(exactly = 1) { store.clear() }
        verify(exactly = 1) { userStore.clearUserSession() }
    }

    @Test
    fun userLogout_delegatesToInvalidateUserSession_withManualReason() = runTest {
        // Regression guard for the refactor: userLogout must still clear
        // both stores and flip to Unauthenticated, and must NOT emit on
        // sessionEvents (Manual reason).
        val store = stubTokenStore()
        val userStore = stubUserIdentityStore(loggedIn = true)
        val client = mockk<OkHttpClient>()
        val sm = newSessionManager(store, userStore, client)

        sm.sessionEvents.test {
            sm.userLogout()
            expectNoEvents()
        }
        verify(exactly = 1) { store.clear() }
        verify(exactly = 1) { userStore.clearUserSession() }
        assertEquals(SessionManager.AuthState.Unauthenticated, sm.authState.value)
    }

    @Test
    fun markUserLoggedIn_clearsSessionEventsReplayCache() = runTest {
        // The production SessionManager uses `replay = 1` on _sessionEvents
        // so a TokenRejected emitted before LoginViewModel exists (cold
        // start) is still delivered on first collection. Without explicit
        // cache reset on login success, that cached TokenRejected would
        // be re-delivered to the NEXT LoginViewModel instance the next
        // time the user logs out, firing a spurious "session expired"
        // snackbar. This test pins the reset-on-login contract.
        val store = stubTokenStore()
        val userStore = stubUserIdentityStore(loggedIn = true)
        val client = mockk<OkHttpClient>()
        val sm = newSessionManager(store, userStore, client)

        // 1. Server invalidates — event cached in replay slot.
        sm.invalidateUserSession(SessionManager.InvalidationReason.TokenRejected)

        // 2. User re-logs-in.
        sm.markUserLoggedIn()

        // 3. Fresh subscriber (mirroring a newly-constructed LoginViewModel
        //    at a later logout) must NOT see the stale TokenRejected.
        sm.sessionEvents.test {
            expectNoEvents()
            cancelAndIgnoreRemainingEvents()
        }
    }

    @Test
    fun markAgentConnected_doesNotClearSessionEventsReplayCache() = runTest {
        // Design invariant: only markUserLoggedIn and consumeSessionEvent
        // reset the replay cache.
        // markAgentConnected represents an agent-scoped connection event
        // and MUST NOT touch dashboard-JWT session-event state. If a
        // future refactor copy-pastes resetReplayCache() into
        // markAgentConnected (e.g. by pattern-matching on markUserLoggedIn),
        // this test catches it: after invalidate → markAgentConnected,
        // a fresh subscriber should still see the cached TokenRejected
        // (proving the replay slot was not disturbed).
        val store = stubTokenStore()
        val userStore = stubUserIdentityStore(loggedIn = true)
        val client = mockk<OkHttpClient>()
        val sm = newSessionManager(store, userStore, client)

        // 1. Server invalidates — event cached in replay slot.
        sm.invalidateUserSession(SessionManager.InvalidationReason.TokenRejected)

        // 2. markAgentConnected runs (hypothetically; semantically it would
        //    require UserOnly first, but we are asserting a pure behavioural
        //    contract about the sessionEvents replay cache — that this method
        //    does not call resetReplayCache).
        sm.markAgentConnected()

        // 3. Fresh subscriber still observes the cached TokenRejected —
        //    proving the replay slot was not cleared by markAgentConnected.
        sm.sessionEvents.test {
            assertEquals(
                SessionManager.InvalidationReason.TokenRejected,
                awaitItem(),
            )
            cancelAndIgnoreRemainingEvents()
        }
    }

    @Test
    fun secondInvalidationAfterReLogin_isDeliveredToFreshSubscriber() = runTest {
        // End-to-end coverage of the full invalidate → re-login → invalidate
        // cycle after the replay-cache reset was introduced. Confirms:
        //   (1) resetReplayCache() in markUserLoggedIn clears stale events,
        //   (2) the event pipeline is NOT broken by the reset — a brand-new
        //       TokenRejected emitted after the reset is still delivered,
        //   (3) a LoginViewModel subscribing AFTER the second invalidation
        //       sees exactly that (second) event, not a stale one.
        val store = stubTokenStore()
        val userStore = stubUserIdentityStore(loggedIn = true)
        val client = mockk<OkHttpClient>()
        val sm = newSessionManager(store, userStore, client)

        // 1. First server-forced invalidation (cached in replay slot).
        sm.invalidateUserSession(SessionManager.InvalidationReason.TokenRejected)
        assertEquals(SessionManager.AuthState.Unauthenticated, sm.authState.value)

        // 2. User re-logs-in: replay cache cleared, state → UserOnly.
        sm.markUserLoggedIn()
        assertEquals(SessionManager.AuthState.UserOnly, sm.authState.value)

        // 3. Second server-forced invalidation (e.g. the new JWT expires or
        //    JWT_SECRET_KEY rotates again): must re-populate the replay slot.
        sm.invalidateUserSession(SessionManager.InvalidationReason.TokenRejected)
        assertEquals(SessionManager.AuthState.Unauthenticated, sm.authState.value)

        // 4. Fresh LoginViewModel subscribes AFTER the second invalidation
        //    and must see the (new, not stale) TokenRejected.
        sm.sessionEvents.test {
            assertEquals(
                SessionManager.InvalidationReason.TokenRejected,
                awaitItem(),
            )
            cancelAndIgnoreRemainingEvents()
        }
    }

    // ---- Refresh body validation -------------------------------------------

    @Test
    fun refresh_requestBody_containsRefreshTokenAsJson() = runTest {
        val store = stubTokenStore()
        val userStore = stubUserIdentityStore(loggedIn = true)
        every { store.getRefreshToken() } returns "r-sentinel"
        val client = mockk<OkHttpClient>()
        val call = mockk<Call>()
        val reqSlot = slot<Request>()
        every { client.newCall(capture(reqSlot)) } returns call
        every { call.execute() } answers {
            responseFor(
                reqSlot.captured,
                200,
                bodyJson = """{"access_token":"a","refresh_token":"r"}""",
            )
        }

        val sm = newSessionManager(store, userStore, client)
        sm.refresh()

        val buffer = okio.Buffer()
        reqSlot.captured.body?.writeTo(buffer)
        val body = buffer.readUtf8()
        assertNotNull(body)
        assertTrue(
            "body must be JSON-shaped with the stored refresh token",
            body.contains("\"refresh_token\"") && body.contains("r-sentinel"),
        )
    }
}
