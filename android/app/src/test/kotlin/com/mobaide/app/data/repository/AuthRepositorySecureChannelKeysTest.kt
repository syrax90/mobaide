package com.mobaide.app.data.repository

import android.content.Context
import com.mobaide.app.data.auth.EncryptedPrefsFiles
import com.mobaide.app.data.auth.SessionManager
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.auth.UserIdentityStore
import com.mobaide.app.data.auth.openEncryptedPrefs
import com.mobaide.app.data.network.ApiException
import com.mobaide.app.data.network.CentralApi
import com.mobaide.app.data.securechannel.AgentKeyLookup
import com.mobaide.app.data.securechannel.BlockReason
import com.mobaide.app.data.securechannel.QueuedOrder
import com.mobaide.app.data.securechannel.SecureChannelAccountStore
import com.mobaide.app.data.securechannel.SecureChannelKeyStore
import com.mobaide.app.data.securechannel.SecureChannelLifecycle
import com.mobaide.app.data.securechannel.SecureChannelManager
import com.mobaide.app.data.securechannel.X25519KeyPair
import io.mockk.coEvery
import io.mockk.every
import io.mockk.mockk
import io.mockk.mockkStatic
import io.mockk.unmockkStatic
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.JsonObject
import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

/**
 * Which end of a session deletes the secure channel keys of an account: only
 * an account deletion that the user asked for on this device. The stores, the
 * session and the lifecycle are real; Robolectric has no AndroidKeyStore, so
 * [openEncryptedPrefs] is replaced by plain prefs over the same files.
 */
@OptIn(ExperimentalCoroutinesApi::class)
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class AuthRepositorySecureChannelKeysTest {

    private lateinit var context: Context
    private lateinit var identity: UserIdentityStore
    private lateinit var sessionManager: SessionManager
    private lateinit var accountState: SecureChannelAccountStore
    private lateinit var manager: SecureChannelManager
    private lateinit var repository: AuthRepository
    private val centralApi = mockk<CentralApi>()

    @Before
    fun setUp() {
        context = RuntimeEnvironment.getApplication()
        EncryptedPrefsFiles.ALL.forEach(context::deleteSharedPreferences)
        mockkStatic(ENCRYPTED_PREFS_FILE_CLASS)
        every { openEncryptedPrefs(any(), any(), any(), any()) } answers {
            context.getSharedPreferences(secondArg<String>(), Context.MODE_PRIVATE)
        }
        identity = UserIdentityStore(context)
        val tokenStore = mockk<TokenStore>(relaxed = true)
        sessionManager = SessionManager(tokenStore, identity, mockk(relaxed = true), mockk())
        accountState = SecureChannelAccountStore(context)
        manager = SecureChannelManager(
            openKeyStore = ::keyStore,
            currentUserId = identity::getUserId,
            accountState = accountState,
        )
        repository = AuthRepository(centralApi, identity, sessionManager, mockk(), manager)
        val agentRepository = mockk<AgentRepository> {
            every { observeAgents() } returns MutableStateFlow(emptyList())
            every { observeListReads() } returns MutableSharedFlow()
        }
        SecureChannelLifecycle(
            sessionManager,
            tokenStore,
            manager,
            mockk(relaxed = true),
            agentRepository,
            UnconfinedTestDispatcher(),
        ).start()
    }

    @After
    fun tearDown() {
        unmockkStatic(ENCRYPTED_PREFS_FILE_CLASS)
        EncryptedPrefsFiles.ALL.forEach(context::deleteSharedPreferences)
    }

    private fun keyStore() = SecureChannelKeyStore(context)

    private fun signIn(userId: String) {
        identity.saveUserSession("token-$userId", "$userId@test.local", userId, "viewer")
        sessionManager.markUserLoggedIn()
    }

    /** Signs in, pins [AGENT] and leaves one order in the queue. Returns the pinned key. */
    private fun signInWithAnEncryptedComputer(userId: String): ByteArray {
        signIn(userId)
        val agentKey = X25519KeyPair.generate().publicKey
        manager.pin(AGENT, agentKey, replace = false, enrolledWith = manager.deviceKey())
        accountState.saveOrders(userId, listOf(ORDER))
        return agentKey
    }

    private fun assertDeleted(userId: String) {
        assertNull(keyStore().deviceKey(userId))
        assertNull(keyStore().pinnedAgentKey(userId, AGENT))
        assertEquals(emptyList<QueuedOrder>(), accountState.orders(userId))
    }

    private fun assertKept(userId: String) {
        assertNotNull(keyStore().deviceKey(userId))
        assertNotNull(keyStore().pinnedAgentKey(userId, AGENT))
        assertEquals(listOf(ORDER), accountState.orders(userId))
    }

    @Test
    fun aLogOut_keepsTheComputersOfTheAccountEncrypted_alsoAfterAnotherAccountUsedTheDevice() {
        val agentKey = signInWithAnEncryptedComputer(USER)
        val deviceKey = manager.deviceKey().publicKey

        repository.userLogout()
        assertFalse(manager.snapshot.value.ready)
        assertTrue(manager.snapshot.value.pins.isEmpty())

        // The other account gets nothing of the first one, and no plaintext to its computer.
        signIn(OTHER_USER)
        assertTrue(manager.snapshot.value.pins.isEmpty())
        assertEquals(BlockReason.OtherAccount, (manager.lookup(AGENT) as AgentKeyLookup.Blocked).reason)
        assertEquals(emptyList<QueuedOrder>(), accountState.orders(OTHER_USER))
        repository.userLogout()

        signIn(USER)
        assertEquals(setOf(AGENT), manager.snapshot.value.pins.keys)
        val lookup = manager.lookup(AGENT) as AgentKeyLookup.Pinned
        assertArrayEquals(agentKey, lookup.agentKey)
        // The computer knows this device by its key: a new one is not enrolled there.
        assertArrayEquals(deviceKey, lookup.deviceKey.publicKey)
        assertEquals(listOf(ORDER), accountState.orders(USER))
    }

    @Test
    fun anAcceptedAccountDeletion_deletesTheKeysOfThatAccountOnly_alsoWhenTheRelayClosedTheSessionFirst() = runTest {
        signInWithAnEncryptedComputer(OTHER_USER)
        repository.userLogout()

        for (closedFirst in listOf(false, true)) {
            signInWithAnEncryptedComputer(USER)
            coEvery { centralApi.requestAccountDeletion(any(), any()) } answers {
                if (closedFirst) sessionManager.invalidateUserSession(SessionManager.InvalidationReason.AccountRemoved)
            }

            val result = repository.deleteAccountWithPassword("pw", DeletionMode.Scheduled)
            assertEquals(DeleteAccountResult.Submitted(DeletionMode.Scheduled), result)
            // The close code alone deletes nothing.
            assertKept(USER)
            repository.logoutDeletedAccount()

            assertEquals(SessionManager.AuthState.Unauthenticated, sessionManager.authState.value)
            assertDeleted(USER)
            assertKept(OTHER_USER)
        }
    }

    @Test
    fun aRefusedAccountDeletion_andTheLogOutAfterIt_keepTheKeys() = runTest {
        signInWithAnEncryptedComputer(USER)
        coEvery { centralApi.requestAccountDeletion(any(), any()) } throws ApiException(403, "")

        val result = repository.deleteAccountWithPassword("wrong", DeletionMode.Scheduled)
        assertTrue(result is DeleteAccountResult.ReauthFailed)
        repository.userLogout()

        assertKept(USER)
    }

    private companion object {
        const val ENCRYPTED_PREFS_FILE_CLASS = "com.mobaide.app.data.auth.EncryptedPrefsKt"
        const val USER = "user-1"
        const val OTHER_USER = "user-2"
        const val AGENT = "agent-1"
        val ORDER = QueuedOrder(
            agent_id = AGENT,
            path = "/api/secure/devices/remove",
            body = JsonObject(emptyMap()),
            request_id = "r-1",
            created_at = 1_800_000_000_000L,
        )
    }
}
