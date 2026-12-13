package com.mobaide.app.data.securechannel

import android.content.Context
import android.content.SharedPreferences
import com.mobaide.app.data.auth.EncryptedPrefsFiles
import com.mobaide.app.data.auth.openEncryptedPrefs
import io.mockk.every
import io.mockk.mockkStatic
import io.mockk.unmockkStatic
import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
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
 * [SecureChannelKeyStore] keeps the keys of each account apart and keeps them
 * across a new instance.
 *
 * Robolectric has no AndroidKeyStore, so [openEncryptedPrefs] is replaced by
 * plain prefs over the same file. Every key is made at run time.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class SecureChannelKeyStoreTest {

    private lateinit var context: Context
    private lateinit var prefs: SharedPreferences

    @Before
    fun setUp() {
        context = RuntimeEnvironment.getApplication()
        context.deleteSharedPreferences(EncryptedPrefsFiles.SECURE_CHANNEL)
        prefs = context.getSharedPreferences(EncryptedPrefsFiles.SECURE_CHANNEL, Context.MODE_PRIVATE)
        mockkStatic(ENCRYPTED_PREFS_FILE_CLASS)
        // The store must ask for the open that never deletes the file.
        every { openEncryptedPrefs(any(), EncryptedPrefsFiles.SECURE_CHANNEL, any(), false) } returns prefs
    }

    @After
    fun tearDown() {
        unmockkStatic(ENCRYPTED_PREFS_FILE_CLASS)
        context.deleteSharedPreferences(EncryptedPrefsFiles.SECURE_CHANNEL)
    }

    private fun agentKey(): ByteArray = X25519KeyPair.generate().publicKey

    @Test
    fun noDeviceKeyExists_beforeOneIsAskedFor() {
        val store = SecureChannelKeyStore(context)

        assertNull(store.deviceKey(USER))
        assertNull(store.pinnedAgentKey(USER, "agent-1"))
        assertTrue(prefs.all.isEmpty())
    }

    @Test
    fun deviceKey_isMadeOnce_andSurvivesANewInstance() {
        val created = SecureChannelKeyStore(context).getOrCreateDeviceKey(USER)

        val reopened = SecureChannelKeyStore(context)

        assertArrayEquals(created.privateKeyBytes(), reopened.deviceKey(USER)?.privateKeyBytes())
        assertArrayEquals(created.privateKeyBytes(), reopened.getOrCreateDeviceKey(USER).privateKeyBytes())
    }

    @Test
    fun pinnedAgentKey_survivesANewInstance_untilItIsUnpinned() {
        val pinned = agentKey()
        SecureChannelKeyStore(context).pinAgentKey(USER, "agent-1", pinned)

        val reopened = SecureChannelKeyStore(context)

        assertArrayEquals(pinned, reopened.pinnedAgentKey(USER, "agent-1"))
        assertNull(reopened.pinnedAgentKey(USER, "agent-2"))

        reopened.unpinAgentKey(USER, "agent-1")

        assertNull(SecureChannelKeyStore(context).pinnedAgentKey(USER, "agent-1"))
    }

    @Test
    fun pinAgentKey_neverReplacesADifferentKey_onlyReplaceDoes() {
        val store = SecureChannelKeyStore(context)
        val pinned = agentKey()
        val other = agentKey()
        store.pinAgentKey(USER, "agent-1", pinned)

        store.pinAgentKey(USER, "agent-1", pinned)
        assertThrows(SecureChannelKeyStoreException::class.java) { store.pinAgentKey(USER, "agent-1", other) }
        assertArrayEquals(pinned, store.pinnedAgentKey(USER, "agent-1"))

        store.replacePinnedAgentKey(USER, "agent-1", other)
        assertArrayEquals(other, SecureChannelKeyStore(context).pinnedAgentKey(USER, "agent-1"))
    }

    @Test
    fun aStoredKeyThatIsNotValid_isAnError_andIsNeverReplaced() {
        val store = SecureChannelKeyStore(context)
        store.getOrCreateDeviceKey(USER)
        store.pinAgentKey(USER, "agent-1", agentKey())
        val broken = prefs.all.mapValues { "not a key" }
        prefs.edit().apply { broken.forEach { (name, value) -> putString(name, value) } }.commit()

        assertThrows(SecureChannelKeyStoreException::class.java) { store.deviceKey(USER) }
        assertThrows(SecureChannelKeyStoreException::class.java) { store.getOrCreateDeviceKey(USER) }
        assertThrows(SecureChannelKeyStoreException::class.java) { store.pinnedAgentKey(USER, "agent-1") }
        assertThrows(SecureChannelKeyStoreException::class.java) { store.pinAgentKey(USER, "agent-1", agentKey()) }
        assertEquals(broken, prefs.all)
    }

    @Test
    fun reset_deletesEveryKey_andALaterWriteDoesNotBringOneBack() {
        val store = SecureChannelKeyStore(context)
        val old = store.getOrCreateDeviceKey(USER)
        store.getOrCreateDeviceKey(OTHER_USER)
        store.pinAgentKey(USER, "agent-1", agentKey())

        store.reset()

        assertNull(store.deviceKey(USER))
        assertNull(store.pinnedAgentKey(USER, "agent-1"))
        store.pinAgentKey(USER, "agent-2", agentKey())
        val reopened = SecureChannelKeyStore(context)
        assertNull(reopened.deviceKey(USER))
        assertNull(reopened.deviceKey(OTHER_USER))
        assertFalse(old.privateKeyBytes().contentEquals(reopened.getOrCreateDeviceKey(USER).privateKeyBytes()))
    }

    @Test
    fun eachAccount_hasItsOwnDeviceKeyAndPinnedKeys() {
        val store = SecureChannelKeyStore(context)
        val pinned = agentKey()

        val mine = store.getOrCreateDeviceKey(USER)
        store.pinAgentKey(USER, "agent-1", pinned)

        assertNull(store.deviceKey(OTHER_USER))
        assertNull(store.pinnedAgentKey(OTHER_USER, "agent-1"))
        val theirs = store.getOrCreateDeviceKey(OTHER_USER)
        assertFalse(mine.privateKeyBytes().contentEquals(theirs.privateKeyBytes()))
        assertArrayEquals(mine.privateKeyBytes(), store.deviceKey(USER)?.privateKeyBytes())
    }

    @Test
    fun deleteAccount_removesTheKeysOfThatAccountOnly() {
        val store = SecureChannelKeyStore(context)
        val theirDeviceKey = store.getOrCreateDeviceKey(OTHER_USER)
        val theirPinnedKey = agentKey()
        store.pinAgentKey(OTHER_USER, "agent-1", theirPinnedKey)
        store.getOrCreateDeviceKey(USER)
        store.pinAgentKey(USER, "agent-1", agentKey())
        store.pinAgentKey(USER, "agent-2", agentKey())

        store.deleteAccount(USER)

        val reopened = SecureChannelKeyStore(context)
        assertNull(reopened.deviceKey(USER))
        assertNull(reopened.pinnedAgentKey(USER, "agent-1"))
        assertNull(reopened.pinnedAgentKey(USER, "agent-2"))
        assertArrayEquals(theirDeviceKey.privateKeyBytes(), reopened.deviceKey(OTHER_USER)?.privateKeyBytes())
        assertArrayEquals(theirPinnedKey, reopened.pinnedAgentKey(OTHER_USER, "agent-1"))
    }

    private fun SecureChannelKeyStore.ticketsOf(userId: String): Map<String, String> =
        approvalTickets(userId).mapValues { it.value.ticket }

    @Test
    fun anApprovalTicket_isStoredOnlyWithAPinThatTheStoreTakes_andGoesAwayWithThatPin() {
        val store = SecureChannelKeyStore(context)
        val pinned = agentKey()
        val other = agentKey()
        store.pinAgentKey(USER, "agent-1", pinned)

        // The same key was pinned already: the ticket is stored all the same.
        store.pinAgentKey(USER, "agent-1", pinned, HeldTicket("dGlja2V0LTE", "Pixel 8", 1_700_000_000_000L))
        val held = SecureChannelKeyStore(context).approvalTickets(USER).getValue("agent-1")
        assertEquals(
            listOf("dGlja2V0LTE", "Pixel 8", 1_700_000_000_000L),
            listOf(held.ticket, held.approved_by, held.stored_at),
        )

        // A different key needs the answer of the user: neither the key nor its ticket is stored.
        assertThrows(SecureChannelKeyStoreException::class.java) {
            store.pinAgentKey(USER, "agent-1", other, HeldTicket("dGlja2V0LTI", "Pixel 8", 1L))
        }
        assertArrayEquals(pinned, store.pinnedAgentKey(USER, "agent-1"))
        assertEquals(mapOf("agent-1" to "dGlja2V0LTE"), store.ticketsOf(USER))

        // The ticket was for the key that goes away.
        store.replacePinnedAgentKey(USER, "agent-1", other)
        assertEquals(emptyMap<String, String>(), SecureChannelKeyStore(context).ticketsOf(USER))

        store.replacePinnedAgentKey(USER, "agent-1", pinned, HeldTicket("dGlja2V0LTM", "Pixel 8", 1L))
        assertEquals(mapOf("agent-1" to "dGlja2V0LTM"), store.ticketsOf(USER))
        store.unpinAgentKey(USER, "agent-1")
        assertEquals(emptyMap<String, String>(), SecureChannelKeyStore(context).ticketsOf(USER))
    }

    @Test
    fun deleteAccount_removesTheApprovalTicketsOfThatAccountOnly() {
        val store = SecureChannelKeyStore(context)
        store.pinAgentKey(OTHER_USER, "agent-1", agentKey(), HeldTicket("dGhlaXJz", "Pixel 7", 1L))
        store.pinAgentKey(USER, "agent-1", agentKey(), HeldTicket("bWluZS0x", "Pixel 8", 1L))
        store.pinAgentKey(USER, "agent-2", agentKey(), HeldTicket("bWluZS0y", "Pixel 8", 1L))

        store.deleteAccount(USER)

        val reopened = SecureChannelKeyStore(context)
        assertEquals(emptyMap<String, String>(), reopened.ticketsOf(USER))
        assertEquals(mapOf("agent-1" to "dGhlaXJz"), reopened.ticketsOf(OTHER_USER))
    }

    @Test
    fun deletedAccount_getsANewDeviceKey() {
        val store = SecureChannelKeyStore(context)
        val old = store.getOrCreateDeviceKey(USER)
        store.deleteAccount(USER)

        val fresh = store.getOrCreateDeviceKey(USER)

        assertNotNull(store.deviceKey(USER))
        assertFalse(old.privateKeyBytes().contentEquals(fresh.privateKeyBytes()))
    }

    private companion object {
        const val ENCRYPTED_PREFS_FILE_CLASS = "com.mobaide.app.data.auth.EncryptedPrefsKt"

        // One ID starts with the other: a delete by name prefix must not reach the longer one.
        const val USER = "user-1"
        const val OTHER_USER = "user-10"
    }
}
