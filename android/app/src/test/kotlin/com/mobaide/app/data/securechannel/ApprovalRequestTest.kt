package com.mobaide.app.data.securechannel

import android.content.Context
import com.mobaide.app.data.auth.EncryptedPrefsFiles
import com.mobaide.app.data.auth.openEncryptedPrefs
import io.mockk.every
import io.mockk.mockk
import io.mockk.mockkStatic
import io.mockk.unmockkStatic
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.runBlocking
import okio.ByteString.Companion.toByteString
import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

/**
 * [ApprovalRequest.pin] on a real key store and manager: which key and approval ticket the new
 * device keeps. Robolectric has no AndroidKeyStore, so [openEncryptedPrefs] is replaced by plain
 * prefs over the same file.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class ApprovalRequestTest {

    private lateinit var context: Context
    private lateinit var manager: SecureChannelManager
    private lateinit var request: ApprovalRequest
    private var userId = USER

    @Before
    fun setUp() {
        context = RuntimeEnvironment.getApplication()
        context.deleteSharedPreferences(EncryptedPrefsFiles.SECURE_CHANNEL)
        val prefs = context.getSharedPreferences(EncryptedPrefsFiles.SECURE_CHANNEL, Context.MODE_PRIVATE)
        mockkStatic(ENCRYPTED_PREFS_FILE_CLASS)
        every { openEncryptedPrefs(any(), EncryptedPrefsFiles.SECURE_CHANNEL, any(), false) } returns prefs
        manager = SecureChannelManager(openKeyStore = ::store, currentUserId = { userId }, nowMs = { NOW })
        manager.load()
        request = ApprovalRequest(
            manager = manager,
            centralApi = mockk(),
            userIdentityStore = mockk(),
            deviceIdentityStore = mockk(),
            agentRepository = mockk(),
            scope = CoroutineScope(Dispatchers.Unconfined),
            nowMs = { NOW },
            io = Dispatchers.Unconfined,
        )
    }

    @After
    fun tearDown() {
        unmockkStatic(ENCRYPTED_PREFS_FILE_CLASS)
        context.deleteSharedPreferences(EncryptedPrefsFiles.SECURE_CHANNEL)
    }

    private fun store() = SecureChannelKeyStore(context)

    private fun agentKey(): ByteArray = X25519KeyPair.generate().publicKey

    /** The link of the account that is signed in now. */
    private fun pending() =
        PendingApproval("0a".repeat(16), NOW + 600_000L, "", ByteArray(LINK_SECRET_LEN), manager.deviceKey().publicKey)

    /** One computer of an approval by "Pixel 8": with [ticket], or with an add order that went out. */
    private fun pin(pending: PendingApproval, agentKey: ByteArray, ticket: String?, replace: Boolean = false): ApprovalPin {
        val order = if (ticket != null) LINK_ORDER_TICKET else LINK_ORDER_SENT
        val agent = LinkedAgent(AGENT, agentKey.toByteString().hex(), order, ticket)
        return runBlocking { request.pin(pending, agent, "Pixel 8", replace) }
    }

    private fun ticketsInTheStore(user: String = USER): Map<String, String> =
        store().approvalTickets(user).mapValues { it.value.ticket }

    @Test
    fun aTicketIsStoredWithTheKeyOfItsApproval_alsoWhenThatKeyWasPinnedAlready() {
        val pending = pending()
        val key = agentKey()

        assertEquals(ApprovalPin.Pinned, pin(pending, key, FIRST_TICKET))

        val held = store().approvalTickets(USER).getValue(AGENT)
        assertEquals(listOf(FIRST_TICKET, "Pixel 8", NOW), listOf(held.ticket, held.approved_by, held.stored_at))
        assertArrayEquals(key, store().pinnedAgentKey(USER, AGENT))
        assertTrue(manager.holdsApprovalTicket(AGENT))

        // A second approval for the same key: no new pin, and its ticket takes the place of the first.
        assertEquals(ApprovalPin.Same, pin(pending, key, SECOND_TICKET))
        assertEquals(mapOf(AGENT to SECOND_TICKET), ticketsInTheStore())
    }

    @Test
    fun aDifferentKeyThatTheUserDidNotAccept_storesNoKeyAndNoTicket_andAnAcceptedKeyKeepsOnlyItsOwnTicket() {
        val pending = pending()
        val saved = agentKey()
        val fresh = agentKey()
        pin(pending, saved, FIRST_TICKET)

        val asked = pin(pending, fresh, SECOND_TICKET)

        assertEquals(ApprovalPin.ConfirmReplace(agentKeyFingerprint(saved), agentKeyFingerprint(fresh)), asked)
        assertArrayEquals(saved, store().pinnedAgentKey(USER, AGENT))
        assertEquals(mapOf(AGENT to FIRST_TICKET), ticketsInTheStore())

        assertEquals(ApprovalPin.Pinned, pin(pending, fresh, SECOND_TICKET, replace = true))
        assertArrayEquals(fresh, store().pinnedAgentKey(USER, AGENT))
        assertEquals(mapOf(AGENT to SECOND_TICKET), ticketsInTheStore())
        assertEquals(SECOND_TICKET, (manager.lookup(AGENT) as AgentKeyLookup.Pinned).approvalTicket)

        // The user accepted a key that came with an add order: the ticket for the old key goes.
        assertEquals(ApprovalPin.Pinned, pin(pending, saved, ticket = null, replace = true))
        assertEquals(emptyMap<String, String>(), ticketsInTheStore())
        assertFalse(manager.holdsApprovalTicket(AGENT))
    }

    @Test
    fun anApprovalForAnAccountThatIsNoLongerSignedIn_storesNoKeyAndNoTicketForEitherAccount() {
        val pending = pending()
        userId = OTHER_USER
        manager.load()

        val result = pin(pending, agentKey(), FIRST_TICKET)

        assertEquals(ApprovalPin.Failed(ApprovalRequest.ACCOUNT_CHANGED), result)
        assertNull(store().pinnedAgentKey(OTHER_USER, AGENT))
        assertEquals(emptyMap<String, String>(), ticketsInTheStore(OTHER_USER))
        assertEquals(emptyMap<String, String>(), ticketsInTheStore(USER))
    }

    private companion object {
        const val ENCRYPTED_PREFS_FILE_CLASS = "com.mobaide.app.data.auth.EncryptedPrefsKt"
        const val USER = "user-1"
        const val OTHER_USER = "user-2"
        const val AGENT = "agent-1"
        const val NOW = 1_800_000_000_000L
        const val FIRST_TICKET = "dGlja2V0LTE"
        const val SECOND_TICKET = "dGlja2V0LTI"
    }
}
