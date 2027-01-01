package com.mobaide.app.data.repository

import com.mobaide.app.data.auth.DeviceIdentityStore
import com.mobaide.app.data.auth.SessionManager
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.auth.UserIdentityStore
import com.mobaide.app.data.network.ApiException
import com.mobaide.app.data.network.CentralApi
import com.mobaide.app.data.network.dto.CancelAccountDeletionResponse
import com.mobaide.app.data.network.dto.DeleteAccountRequest
import com.mobaide.app.data.network.dto.UserAuthResponse
import io.mockk.coEvery
import io.mockk.coVerify
import io.mockk.every
import io.mockk.mockk
import io.mockk.verify
import io.mockk.verifyOrder
import java.io.IOException
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test

/**
 * Unit tests for [AuthRepository] — covers both user-identity operations
 * (register, loginWithPassword, loginWithGoogle) and agent-connection
 * operations (disconnectAgent, logout).
 */
class AuthRepositoryTest {

    // ---- Helpers ------------------------------------------------------------

    private fun newUserIdentityStore(): UserIdentityStore =
        mockk<UserIdentityStore>(relaxUnitFun = true)

    private fun newCentralApi(): CentralApi = mockk<CentralApi>()

    private fun newRepo(
        centralApi: CentralApi = newCentralApi(),
        userIdentityStore: UserIdentityStore = newUserIdentityStore(),
        sessionManager: SessionManager = mockk(relaxUnitFun = true),
        deviceIdentityStore: DeviceIdentityStore = deviceIdentityStore(null),
    ) = AuthRepository(centralApi, userIdentityStore, sessionManager, deviceIdentityStore)

    /** A store yielding [deviceId], or failing to read when it is null. */
    private fun deviceIdentityStore(deviceId: String?): DeviceIdentityStore =
        mockk<DeviceIdentityStore>().also { store ->
            if (deviceId != null) {
                coEvery { store.getOrCreateDeviceId() } returns deviceId
            } else {
                coEvery { store.getOrCreateDeviceId() } throws IOException("datastore unreadable")
            }
        }

    private fun signedIn(email: String) = UserAuthResponse(
        access_token = "user-token",
        user_id = "u1",
        email = email,
        role = "viewer",
    )

    // ---- register -----------------------------------------------------------

    @Test
    fun register_savesToUserIdentityStore_thenMarksUserLoggedIn() = runTest {
        val centralApi = newCentralApi()
        val userStore = newUserIdentityStore()
        val sessionManager = mockk<SessionManager>(relaxUnitFun = true)

        coEvery { centralApi.register("alice@test.com", "pw") } returns UserAuthResponse(
            access_token = "user-token",
            user_id = "u1",
            email = "alice@test.com",
            role = "viewer",
        )

        val repo = newRepo(centralApi = centralApi, userIdentityStore = userStore, sessionManager = sessionManager)
        repo.register("alice@test.com", "pw")

        verifyOrder {
            userStore.saveUserSession("user-token", "alice@test.com", "u1", "viewer")
            sessionManager.markUserLoggedIn()
        }
    }

    // ---- loginWithPassword --------------------------------------------------

    @Test
    fun loginWithPassword_savesToUserIdentityStore_thenMarksUserLoggedIn() = runTest {
        val centralApi = newCentralApi()
        val userStore = newUserIdentityStore()
        val sessionManager = mockk<SessionManager>(relaxUnitFun = true)

        coEvery { centralApi.login("bob@test.com", "pw") } returns UserAuthResponse(
            access_token = "user-token-2",
            user_id = "u2",
            email = "bob@test.com",
            role = "viewer",
        )

        val repo = newRepo(centralApi = centralApi, userIdentityStore = userStore, sessionManager = sessionManager)
        repo.loginWithPassword("bob@test.com", "pw")

        verifyOrder {
            userStore.saveUserSession("user-token-2", "bob@test.com", "u2", "viewer")
            sessionManager.markUserLoggedIn()
        }
    }

    @Test
    fun loginWithPassword_on429_throwsLoginRateLimited_withServerWait() = runTest {
        val centralApi = newCentralApi()
        val body = """{"detail":{"error":"login_rate_limited","retry_after_seconds":420}}"""
        coEvery { centralApi.login(any(), any()) } throws ApiException(429, body)
        val sessionManager = mockk<SessionManager>(relaxUnitFun = true)

        val repo = newRepo(centralApi = centralApi, sessionManager = sessionManager)
        try {
            repo.loginWithPassword("x@test.com", "wrong")
            fail("expected LoginRateLimitedException")
        } catch (e: LoginRateLimitedException) {
            assertEquals(420, e.retryAfterSeconds)
        }
        verify(exactly = 0) { sessionManager.markUserLoggedIn() }
    }

    @Test
    fun loginWithPassword_on429WithoutBody_fallsBackToRelayWindow() = runTest {
        val centralApi = newCentralApi()
        coEvery { centralApi.login(any(), any()) } throws ApiException(429, "")

        val repo = newRepo(centralApi = centralApi)
        try {
            repo.loginWithPassword("x@test.com", "wrong")
            fail("expected LoginRateLimitedException")
        } catch (e: LoginRateLimitedException) {
            assertEquals(900, e.retryAfterSeconds)
        }
    }

    // ---- loginWithGoogle ----------------------------------------------------

    @Test
    fun loginWithGoogle_savesToUserIdentityStore_thenMarksUserLoggedIn() = runTest {
        val centralApi = newCentralApi()
        val userStore = newUserIdentityStore()
        val sessionManager = mockk<SessionManager>(relaxUnitFun = true)

        coEvery { centralApi.loginWithGoogle("google-id-token") } returns UserAuthResponse(
            access_token = "user-token-3",
            user_id = "u3",
            email = "carol@gmail.com",
            role = "viewer",
        )

        val repo = newRepo(centralApi = centralApi, userIdentityStore = userStore, sessionManager = sessionManager)
        repo.loginWithGoogle("google-id-token")

        verifyOrder {
            userStore.saveUserSession("user-token-3", "carol@gmail.com", "u3", "viewer")
            sessionManager.markUserLoggedIn()
        }
    }

    // ---- Admin login is blocked on mobile -----------------------------------

    @Test
    fun loginWithPassword_admin_throws_andDoesNotPersistSession() = runTest {
        val centralApi = newCentralApi()
        val userStore = newUserIdentityStore()
        val sessionManager = mockk<SessionManager>(relaxUnitFun = true)

        coEvery { centralApi.login("root@test.com", "pw") } returns UserAuthResponse(
            access_token = "admin-token",
            user_id = "a1",
            email = "root@test.com",
            role = "admin",
        )

        val repo = newRepo(centralApi = centralApi, userIdentityStore = userStore, sessionManager = sessionManager)
        try {
            repo.loginWithPassword("root@test.com", "pw")
            fail("expected AdminLoginNotSupportedException")
        } catch (_: AdminLoginNotSupportedException) {
            // expected
        }

        verify(exactly = 0) { userStore.saveUserSession(any(), any(), any(), any()) }
        verify(exactly = 0) { sessionManager.markUserLoggedIn() }
    }

    @Test
    fun loginWithGoogle_admin_throws_andDoesNotPersistSession() = runTest {
        val centralApi = newCentralApi()
        val userStore = newUserIdentityStore()
        val sessionManager = mockk<SessionManager>(relaxUnitFun = true)

        coEvery { centralApi.loginWithGoogle("google-id-token") } returns UserAuthResponse(
            access_token = "admin-token",
            user_id = "a2",
            email = "root@gmail.com",
            role = "admin",
        )

        val repo = newRepo(centralApi = centralApi, userIdentityStore = userStore, sessionManager = sessionManager)
        try {
            repo.loginWithGoogle("google-id-token")
            fail("expected AdminLoginNotSupportedException")
        } catch (_: AdminLoginNotSupportedException) {
            // expected
        }

        verify(exactly = 0) { userStore.saveUserSession(any(), any(), any(), any()) }
        verify(exactly = 0) { sessionManager.markUserLoggedIn() }
    }

    // ---- Email verification -------------------------------------------------

    @Test
    fun register_whenVerificationRequired_doesNotPersistSession() = runTest {
        val centralApi = newCentralApi()
        val userStore = newUserIdentityStore()
        val sessionManager = mockk<SessionManager>(relaxUnitFun = true)

        coEvery { centralApi.register("pending@test.com", "pw") } returns UserAuthResponse(
            access_token = null,
            user_id = "u7",
            email = "pending@test.com",
            role = "viewer",
            status = "verification_required",
        )

        val repo = newRepo(centralApi = centralApi, userIdentityStore = userStore, sessionManager = sessionManager)
        val result = repo.register("pending@test.com", "pw")

        assertTrue(result is AuthResult.VerificationRequired)
        assertEquals(
            "pending@test.com",
            (result as AuthResult.VerificationRequired).email,
        )
        verify(exactly = 0) { userStore.saveUserSession(any(), any(), any(), any()) }
        verify(exactly = 0) { sessionManager.markUserLoggedIn() }
    }

    @Test
    fun verifyEmail_success_savesSession_andMarksLoggedIn() = runTest {
        val centralApi = newCentralApi()
        val userStore = newUserIdentityStore()
        val sessionManager = mockk<SessionManager>(relaxUnitFun = true)

        coEvery { centralApi.verifyEmail("v@test.com", "123456") } returns UserAuthResponse(
            access_token = "verified-token",
            user_id = "u8",
            email = "v@test.com",
            role = "viewer",
        )

        val repo = newRepo(centralApi = centralApi, userIdentityStore = userStore, sessionManager = sessionManager)
        val result = repo.verifyEmail("v@test.com", "123456")

        assertEquals("v@test.com", result.email)
        verifyOrder {
            userStore.saveUserSession("verified-token", "v@test.com", "u8", "viewer")
            sessionManager.markUserLoggedIn()
        }
    }

    @Test
    fun loginWithPassword_on403VerificationRequired_returnsVerificationRequired() = runTest {
        val centralApi = newCentralApi()
        val userStore = newUserIdentityStore()
        val sessionManager = mockk<SessionManager>(relaxUnitFun = true)

        val body = """{"detail":{"error":"verification_required","email":"p@test.com"}}"""
        coEvery { centralApi.login("p@test.com", "pw") } throws ApiException(403, body)

        val repo = newRepo(centralApi = centralApi, userIdentityStore = userStore, sessionManager = sessionManager)
        val result = repo.loginWithPassword("p@test.com", "pw")

        assertTrue(result is AuthResult.VerificationRequired)
        assertEquals("p@test.com", (result as AuthResult.VerificationRequired).email)
        verify(exactly = 0) { userStore.saveUserSession(any(), any(), any(), any()) }
        verify(exactly = 0) { sessionManager.markUserLoggedIn() }
    }

    @Test
    fun resendVerification_on429_returnsRateLimitedWithCooldown() = runTest {
        val centralApi = newCentralApi()
        val body = """{"detail":{"error":"resend_rate_limited","cooldown_seconds_remaining":42}}"""
        coEvery { centralApi.resendVerification("r2@test.com") } throws ApiException(429, body)

        val result = newRepo(centralApi = centralApi).resendVerification("r2@test.com")

        assertTrue(result is ResendOutcome.RateLimited)
        assertEquals(42, (result as ResendOutcome.RateLimited).cooldownSecondsRemaining)
    }

    private val pendingResponse = UserAuthResponse(
        access_token = null,
        user_id = "u9",
        email = "v@test.com",
        role = "viewer",
        status = "verification_required",
    )

    private val verifiedResponse = UserAuthResponse(
        access_token = "verified-token",
        user_id = "u9",
        email = "v@test.com",
        role = "viewer",
    )

    /** Stubs verify-email and records the password each call sent. */
    private fun recordVerifyPasswords(centralApi: CentralApi): MutableList<String?> {
        val sent = mutableListOf<String?>()
        coEvery { centralApi.verifyEmail(any(), any(), captureNullable(sent)) } returns
            verifiedResponse
        return sent
    }

    @Test
    fun verifyEmail_afterRegisterNeedsVerification_sendsTheRegisterPassword() = runTest {
        val centralApi = newCentralApi()
        coEvery { centralApi.register("v@test.com", "pw-1") } returns pendingResponse
        val sent = recordVerifyPasswords(centralApi)
        val repo = newRepo(centralApi = centralApi)

        repo.register("v@test.com", "pw-1")
        repo.verifyEmail("v@test.com", "123456")

        assertEquals(listOf<String?>("pw-1"), sent)
    }

    @Test
    fun verifyEmail_afterLogin403_matchesTheServerEmailIgnoringCaseAndSpaces() = runTest {
        val centralApi = newCentralApi()
        val body = """{"detail":{"error":"verification_required","email":"p@test.com"}}"""
        coEvery { centralApi.login("P@Test.com", "pw-2") } throws ApiException(403, body)
        val sent = recordVerifyPasswords(centralApi)
        val repo = newRepo(centralApi = centralApi)

        repo.loginWithPassword("P@Test.com", "pw-2")
        repo.verifyEmail(" P@TEST.com ", "123456")

        assertEquals(listOf<String?>("pw-2"), sent)
    }

    @Test
    fun verifyEmail_forAnotherEmail_sendsNoPassword() = runTest {
        val centralApi = newCentralApi()
        coEvery { centralApi.register("v@test.com", "pw-1") } returns pendingResponse
        val sent = recordVerifyPasswords(centralApi)
        val repo = newRepo(centralApi = centralApi)

        repo.register("v@test.com", "pw-1")
        repo.verifyEmail("other@test.com", "123456")

        assertEquals(listOf<String?>(null), sent)
    }

    @Test
    fun verifyEmail_success_forgetsThePassword() = runTest {
        val centralApi = newCentralApi()
        coEvery { centralApi.register("v@test.com", "pw-1") } returns pendingResponse
        val sent = recordVerifyPasswords(centralApi)
        val repo = newRepo(centralApi = centralApi)

        repo.register("v@test.com", "pw-1")
        repo.verifyEmail("v@test.com", "123456")
        repo.verifyEmail("v@test.com", "654321")

        assertEquals(listOf("pw-1", null), sent)
    }

    @Test
    fun verifyEmail_failure_keepsThePasswordForTheRetry() = runTest {
        val centralApi = newCentralApi()
        coEvery { centralApi.register("v@test.com", "pw-1") } returns pendingResponse
        val sent = mutableListOf<String?>()
        coEvery {
            centralApi.verifyEmail("v@test.com", "000000", captureNullable(sent))
        } throws ApiException(400, """{"detail":{"error":"verification_code_invalid"}}""")
        coEvery {
            centralApi.verifyEmail("v@test.com", "123456", captureNullable(sent))
        } returns verifiedResponse
        val repo = newRepo(centralApi = centralApi)

        repo.register("v@test.com", "pw-1")
        try {
            repo.verifyEmail("v@test.com", "000000")
            fail("expected ApiException")
        } catch (e: ApiException) {
            assertEquals(400, e.code)
        }
        repo.verifyEmail("v@test.com", "123456")

        assertEquals(listOf<String?>("pw-1", "pw-1"), sent)
    }

    @Test
    fun verifyEmail_afterALaterSignIn_sendsNoStalePassword() = runTest {
        val centralApi = newCentralApi()
        coEvery { centralApi.register("v@test.com", "pw-1") } returns pendingResponse
        coEvery { centralApi.login("v@test.com", "pw-3") } returns verifiedResponse
        val sent = recordVerifyPasswords(centralApi)
        val repo = newRepo(centralApi = centralApi)

        repo.register("v@test.com", "pw-1")
        repo.loginWithPassword("v@test.com", "pw-3")
        repo.verifyEmail("v@test.com", "123456")

        assertEquals(listOf<String?>(null), sent)
    }

    @Test
    fun deleteAccountWithPassword_on204_returnsScheduled() = runTest {
        val centralApi = newCentralApi()
        val userStore = newUserIdentityStore()
        every { userStore.getUserAccessToken() } returns "user-jwt"
        coEvery { centralApi.requestAccountDeletion(any(), any()) } returns Unit

        val repo = newRepo(centralApi = centralApi, userIdentityStore = userStore)
        val result = repo.deleteAccountWithPassword("hunter22", DeletionMode.Scheduled)

        assertEquals(DeleteAccountResult.Submitted(DeletionMode.Scheduled), result)
        coVerify(exactly = 1) {
            centralApi.requestAccountDeletion(
                "user-jwt",
                match { it.method == "password" && it.password == "hunter22" },
            )
        }
    }

    @Test
    fun deleteAccountWithPassword_on403_returnsReauthFailedWithServerMessage() = runTest {
        val centralApi = newCentralApi()
        val userStore = newUserIdentityStore()
        every { userStore.getUserAccessToken() } returns "user-jwt"
        val body = """{"detail":{"error":"reauth_required","message":"Incorrect password"}}"""
        coEvery { centralApi.requestAccountDeletion(any(), any()) } throws ApiException(403, body)

        val repo = newRepo(centralApi = centralApi, userIdentityStore = userStore)
        val result = repo.deleteAccountWithPassword("wrong", DeletionMode.Scheduled)

        assertTrue(result is DeleteAccountResult.ReauthFailed)
        assertEquals("Incorrect password", (result as DeleteAccountResult.ReauthFailed).message)
    }

    @Test
    fun deleteAccountWithPassword_on400_returnsForbidden() = runTest {
        val centralApi = newCentralApi()
        val userStore = newUserIdentityStore()
        every { userStore.getUserAccessToken() } returns "user-jwt"
        coEvery { centralApi.requestAccountDeletion(any(), any()) } throws
            ApiException(400, "The seed admin account cannot be self-deleted")

        val repo = newRepo(centralApi = centralApi, userIdentityStore = userStore)
        val result = repo.deleteAccountWithPassword("pw", DeletionMode.Scheduled)

        assertEquals(DeleteAccountResult.Forbidden, result)
    }

    @Test
    fun deleteAccountWithPassword_otherErrors_propagateApiException() = runTest {
        val centralApi = newCentralApi()
        val userStore = newUserIdentityStore()
        every { userStore.getUserAccessToken() } returns "user-jwt"
        coEvery { centralApi.requestAccountDeletion(any(), any()) } throws
            ApiException(500, "internal error")

        val repo = newRepo(centralApi = centralApi, userIdentityStore = userStore)
        try {
            repo.deleteAccountWithPassword("pw", DeletionMode.Scheduled)
            fail("expected ApiException to propagate on 500")
        } catch (e: ApiException) {
            assertEquals(500, e.code)
        }
    }

    @Test
    fun deleteAccountWithPassword_noToken_returnsReauthFailedWithoutCallingApi() = runTest {
        val centralApi = newCentralApi()
        val userStore = newUserIdentityStore()
        every { userStore.getUserAccessToken() } returns null

        val repo = newRepo(centralApi = centralApi, userIdentityStore = userStore)
        val result = repo.deleteAccountWithPassword("pw", DeletionMode.Scheduled)

        assertTrue(result is DeleteAccountResult.ReauthFailed)
        // No bearer token → network call never attempted.
        coVerify(exactly = 0) { centralApi.requestAccountDeletion(any(), any()) }
    }

    @Test
    fun cancelAccountDeletion_onCancelled_returnsCancelledAndClearsLocalSchedule() = runTest {
        val centralApi = newCentralApi()
        val userStore = newUserIdentityStore()
        every { userStore.getUserAccessToken() } returns "user-jwt"
        coEvery { centralApi.cancelAccountDeletion("user-jwt") } returns
            CancelAccountDeletionResponse(
                status = "cancelled",
                scheduled_deletion_at = "2025-06-15T00:00:00+00:00",
            )

        val repo = newRepo(centralApi = centralApi, userIdentityStore = userStore)
        val result = repo.cancelAccountDeletion()

        assertEquals(CancelDeletionResult.Cancelled, result)
        verify(exactly = 1) { userStore.setScheduledDeletionAt(null) }
    }

    @Test
    fun cancelAccountDeletion_noToken_returnsNotScheduledWithoutCallingApi() = runTest {
        val centralApi = newCentralApi()
        val userStore = newUserIdentityStore()
        every { userStore.getUserAccessToken() } returns null

        val repo = newRepo(centralApi = centralApi, userIdentityStore = userStore)
        val result = repo.cancelAccountDeletion()

        assertEquals(CancelDeletionResult.NotScheduled, result)
        coVerify(exactly = 0) { centralApi.cancelAccountDeletion(any()) }
    }

    @Test
    fun deleteAccountWithPassword_immediateMode_sendsModeImmediateOnWire() = runTest {
        val centralApi = newCentralApi()
        val userStore = newUserIdentityStore()
        every { userStore.getUserAccessToken() } returns "user-jwt"
        val captured = mutableListOf<DeleteAccountRequest>()
        coEvery {
            centralApi.requestAccountDeletion(any(), capture(captured))
        } returns Unit

        val repo = newRepo(centralApi = centralApi, userIdentityStore = userStore)
        val result = repo.deleteAccountWithPassword("pw", DeletionMode.Immediate)

        assertEquals(DeleteAccountResult.Submitted(DeletionMode.Immediate), result)
        assertEquals(1, captured.size)
        // The wire format MUST be the lowercase string — older mobile builds
        // omit the field; matching that contract is the whole point of
        // ``mode: String? = null`` on the DTO.
        assertEquals("immediate", captured.single().mode)
    }

    @Test
    fun deleteAccountWithPassword_scheduledMode_sendsModeScheduledOnWire() = runTest {
        val centralApi = newCentralApi()
        val userStore = newUserIdentityStore()
        every { userStore.getUserAccessToken() } returns "user-jwt"
        val captured = mutableListOf<DeleteAccountRequest>()
        coEvery {
            centralApi.requestAccountDeletion(any(), capture(captured))
        } returns Unit

        val repo = newRepo(centralApi = centralApi, userIdentityStore = userStore)
        repo.deleteAccountWithPassword("pw", DeletionMode.Scheduled)

        assertEquals("scheduled", captured.single().mode)
    }

    @Test
    fun deleteAccountWithGoogle_immediateMode_threadsModeIntoRequestBody() = runTest {
        val centralApi = newCentralApi()
        val userStore = newUserIdentityStore()
        every { userStore.getUserAccessToken() } returns "user-jwt"
        val captured = mutableListOf<DeleteAccountRequest>()
        coEvery {
            centralApi.requestAccountDeletion(any(), capture(captured))
        } returns Unit

        val repo = newRepo(centralApi = centralApi, userIdentityStore = userStore)
        val result = repo.deleteAccountWithGoogle(
            idToken = "id-tok-2",
            nonce = "nonce-2",
            mode = DeletionMode.Immediate,
        )

        assertEquals(DeleteAccountResult.Submitted(DeletionMode.Immediate), result)
        val body = captured.single()
        assertEquals("google", body.method)
        assertEquals("immediate", body.mode)
        assertEquals("id-tok-2", body.id_token)
        assertEquals("nonce-2", body.nonce)
        assertNull(body.password)
    }

    /** A signed-in [SessionManager] with its real event and state logic. */
    private fun signedInSessionManager(userStore: UserIdentityStore): SessionManager {
        every { userStore.isUserLoggedIn() } returns true
        every { userStore.getUserAccessToken() } returns "user-jwt"
        val tokenStore = mockk<TokenStore>(relaxUnitFun = true)
        every { tokenStore.isLoggedIn() } returns true
        return SessionManager(tokenStore, userStore, mockk(relaxed = true), mockk())
    }

    @Test
    fun deleteAccount_removalCloseBeforeTheAnswer_signsOutWithoutNotice() = runTest {
        // The relay closes the user socket with 4010 before it answers 204.
        val userStore = newUserIdentityStore()
        val sessionManager = signedInSessionManager(userStore)
        val centralApi = newCentralApi()
        coEvery { centralApi.requestAccountDeletion(any(), any()) } coAnswers {
            sessionManager.invalidateUserSession(SessionManager.InvalidationReason.AccountRemoved)
        }
        val repo = newRepo(centralApi, userStore, sessionManager)

        repo.deleteAccountWithPassword("pw", DeletionMode.Immediate)

        assertEquals(SessionManager.AuthState.Unauthenticated, sessionManager.authState.value)
        verify(exactly = 1) { userStore.clearUserSession() }
        assertEquals(emptyList<Any>(), sessionManager.sessionEvents.replayCache)

        // The next account on this phone gets the notice again.
        sessionManager.markUserLoggedIn()
        sessionManager.invalidateUserSession(SessionManager.InvalidationReason.AccountRemoved)
        assertEquals(
            listOf(SessionManager.InvalidationReason.AccountRemoved),
            sessionManager.sessionEvents.replayCache,
        )
    }

    @Test
    fun deleteAccount_refused_keepsTheNoticeOfALaterAdminRemoval() = runTest {
        val userStore = newUserIdentityStore()
        val sessionManager = signedInSessionManager(userStore)
        val centralApi = newCentralApi()
        coEvery { centralApi.requestAccountDeletion(any(), any()) } throws
            ApiException(403, """{"detail":{"error":"reauth_required","message":"Incorrect password"}}""")
        val repo = newRepo(centralApi, userStore, sessionManager)

        repo.deleteAccountWithPassword("wrong", DeletionMode.Scheduled)
        sessionManager.invalidateUserSession(SessionManager.InvalidationReason.AccountRemoved)

        assertEquals(
            listOf(SessionManager.InvalidationReason.AccountRemoved),
            sessionManager.sessionEvents.replayCache,
        )
    }

    @Test
    fun everySignIn_sendsThisInstallsDeviceId() = runTest {
        val centralApi = newCentralApi()
        val sent = mutableListOf<String?>()
        coEvery { centralApi.register(any(), any(), captureNullable(sent)) } returns
            signedIn("a@test.com")
        coEvery { centralApi.login(any(), any(), captureNullable(sent)) } returns
            signedIn("a@test.com")
        coEvery { centralApi.loginWithGoogle(any(), captureNullable(sent)) } returns
            signedIn("a@test.com")
        coEvery { centralApi.verifyEmail(any(), any(), any(), captureNullable(sent)) } returns
            signedIn("a@test.com")
        val repo = newRepo(
            centralApi = centralApi,
            deviceIdentityStore = deviceIdentityStore("dev-uuid-1"),
        )

        repo.register("a@test.com", "pw")
        repo.loginWithPassword("a@test.com", "pw")
        repo.loginWithGoogle("google-id-token")
        repo.verifyEmail("a@test.com", "123456")

        assertEquals(List(4) { "dev-uuid-1" }, sent)
    }

    @Test
    fun signIn_whenDeviceIdentityIsUnreadable_proceedsUnbound() = runTest {
        val centralApi = newCentralApi()
        val sent = mutableListOf<String?>()
        coEvery { centralApi.login(any(), any(), captureNullable(sent)) } returns
            signedIn("a@test.com")
        val repo = newRepo(
            centralApi = centralApi,
            deviceIdentityStore = deviceIdentityStore(null),
        )

        val result = repo.loginWithPassword("a@test.com", "pw")

        assertTrue(result is AuthResult.Success)
        assertEquals(listOf<String?>(null), sent)
    }
}
