package com.mobaide.app.data.securechannel

import android.content.Context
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
 * [SecureChannelManager] answers "secure, plaintext or none" for each agent,
 * on a real [SecureChannelKeyStore].
 *
 * Robolectric has no AndroidKeyStore, so [openEncryptedPrefs] is replaced by
 * plain prefs over the same file. Every key is made at run time.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class SecureChannelManagerTest {

    private lateinit var context: Context
    private var userId: String? = USER
    private var storeFails = false
    private val pendingDeletes = InMemoryPendingKeyDeletes()

    @Before
    fun setUp() {
        context = RuntimeEnvironment.getApplication()
        context.deleteSharedPreferences(EncryptedPrefsFiles.SECURE_CHANNEL)
        val prefs = context.getSharedPreferences(EncryptedPrefsFiles.SECURE_CHANNEL, Context.MODE_PRIVATE)
        mockkStatic(ENCRYPTED_PREFS_FILE_CLASS)
        every { openEncryptedPrefs(any(), EncryptedPrefsFiles.SECURE_CHANNEL, any(), false) } returns prefs
    }

    @After
    fun tearDown() {
        unmockkStatic(ENCRYPTED_PREFS_FILE_CLASS)
        context.deleteSharedPreferences(EncryptedPrefsFiles.SECURE_CHANNEL)
    }

    private fun store() = SecureChannelKeyStore(context)

    private fun manager(pendingDeletes: PendingKeyDeletes = this.pendingDeletes) = SecureChannelManager(
        openKeyStore = { if (storeFails) throw IllegalStateException("cannot open") else store() },
        currentUserId = { userId },
        pendingDeletes = pendingDeletes,
    )

    private fun agentKey(): ByteArray = X25519KeyPair.generate().publicKey

    private fun blockReason(lookup: AgentKeyLookup): BlockReason? = (lookup as? AgentKeyLookup.Blocked)?.reason

    @Test
    fun signIn_makesTheDeviceKey_andAnAgentWithNoPinUsesPlaintext() {
        val manager = manager()

        manager.load()

        assertNotNull(store().deviceKey(USER))
        assertEquals(AgentKeyLookup.NotPinned, manager.lookup(AGENT))
        assertTrue(manager.snapshot.value.ready)
    }

    @Test
    fun aLookup_neverMakesADeviceKey() {
        val manager = manager()

        assertEquals(AgentKeyLookup.NotPinned, manager.lookup(AGENT))

        assertNull(store().deviceKey(USER))
        assertThrows(SecureChannelBlockedException::class.java) { manager.deviceKey() }
    }

    @Test
    fun aPinnedAgent_getsTheSecureRouteWithTheKeysOfTheAccount() {
        val manager = manager()
        manager.load()
        val key = agentKey()
        val changed = ArrayList<String?>()
        manager.addPolicyListener { changed += it }

        manager.pin(AGENT, key, replace = false, enrolledWith = manager.deviceKey())

        val lookup = manager.lookup(AGENT) as AgentKeyLookup.Pinned
        assertArrayEquals(key, lookup.agentKey)
        assertArrayEquals(store().deviceKey(USER)!!.publicKey, lookup.deviceKey.publicKey)
        assertArrayEquals(key, store().pinnedAgentKey(USER, AGENT))
        assertEquals(mapOf(AGENT to agentKeyFingerprint(key)), manager.snapshot.value.pins)
        assertEquals(listOf<String?>(AGENT), changed)
        assertEquals(AgentKeyLookup.NotPinned, manager.lookup("agent-2"))
    }

    @Test
    fun aPinOfAnotherAccountOnThisDevice_blocksPlaintextForThatAgent() {
        store().pinAgentKey("user-2", AGENT, agentKey())
        val manager = manager()
        manager.load()

        assertEquals(BlockReason.OtherAccount, blockReason(manager.lookup(AGENT)))
        assertEquals(setOf(AGENT), manager.snapshot.value.otherAccount)
        assertEquals(AgentKeyLookup.NotPinned, manager.lookup("agent-2"))
    }

    @Test
    fun aKeyStoreThatCannotBeRead_blocksEveryAgent_untilARetryReadsIt() {
        store().getOrCreateDeviceKey(USER)
        store().pinAgentKey(USER, AGENT, agentKey())
        storeFails = true
        val manager = manager()

        manager.load()
        assertEquals(BlockReason.KeysUnreadable, blockReason(manager.lookup(AGENT)))
        assertEquals(BlockReason.KeysUnreadable, blockReason(manager.lookup("agent-2")))
        assertTrue(manager.snapshot.value.keysUnreadable)

        // The file is readable again, but nothing reads it before the retry.
        storeFails = false
        assertEquals(BlockReason.KeysUnreadable, blockReason(manager.lookup(AGENT)))
        assertTrue(manager.retry())
        assertTrue(manager.lookup(AGENT) is AgentKeyLookup.Pinned)
    }

    @Test
    fun pinnedKeysWithNoDeviceKey_areAnErrorForAConnection_notAReasonToMakeAKey() {
        store().pinAgentKey(USER, AGENT, agentKey())
        val manager = manager()

        assertEquals(BlockReason.KeysUnreadable, blockReason(manager.lookup(AGENT)))
        assertNull(store().deviceKey(USER))
    }

    @Test
    fun aSignIn_makesNoDeviceKey_overPinnedKeysThatHaveNone() {
        store().pinAgentKey(USER, AGENT, agentKey())
        val manager = manager()

        manager.load()

        assertNull(store().deviceKey(USER))
        assertEquals(BlockReason.KeysUnreadable, blockReason(manager.lookup(AGENT)))
        // The store is damaged, so nobody knows which agents had a pin.
        assertEquals(BlockReason.KeysUnreadable, blockReason(manager.lookup("agent-2")))
        assertTrue(manager.snapshot.value.keysUnreadable)

        assertFalse(manager.retry())
        assertNull(store().deviceKey(USER))
    }

    @Test
    fun anIdThatIsNotValid_blocks_andNeverSelectsPlaintext() {
        val manager = manager()
        manager.load()

        assertEquals(BlockReason.InvalidAgentId, blockReason(manager.lookup("agent/../1")))
        assertEquals(BlockReason.InvalidAgentId, blockReason(manager.lookup("")))
        for (badUser in listOf(null, "", "user 1", "user/1")) {
            userId = badUser
            assertEquals(BlockReason.NoAccount, blockReason(manager.lookup(AGENT)))
        }
    }

    @Test
    fun aPin_isRefused_whenTheAccountNoLongerHasTheDeviceKeyOfTheEnrolment() {
        val manager = manager()
        manager.load()
        val enrolledWith = manager.deviceKey()

        // A sign-out and a new sign-in came between the open result and the pin.
        manager.deleteAccountKeys(USER)
        manager.load()

        assertThrows(SecureChannelBlockedException::class.java) {
            manager.pin(AGENT, agentKey(), replace = false, enrolledWith = enrolledWith)
        }
        assertNull(store().pinnedAgentKey(USER, AGENT))
        assertEquals(AgentKeyLookup.NotPinned, manager.lookup(AGENT))
    }

    @Test
    fun aDifferentKey_replacesAPin_onlyWhenTheUserConfirmed() {
        val manager = manager()
        manager.load()
        val first = agentKey()
        val second = agentKey()
        manager.pin(AGENT, first, replace = false, enrolledWith = manager.deviceKey())

        assertThrows(SecureChannelKeyStoreException::class.java) {
            manager.pin(AGENT, second, replace = false, enrolledWith = manager.deviceKey())
        }
        assertArrayEquals(first, manager.pinnedKey(AGENT))

        manager.pin(AGENT, second, replace = true, enrolledWith = manager.deviceKey())
        assertArrayEquals(second, manager.pinnedKey(AGENT))
        assertArrayEquals(second, store().pinnedAgentKey(USER, AGENT))
    }

    @Test
    fun signOut_deletesTheKeysOfThatAccountOnly() {
        store().getOrCreateDeviceKey("user-2")
        val manager = manager()
        manager.load()
        manager.pin(AGENT, agentKey(), replace = false, enrolledWith = manager.deviceKey())

        assertTrue(manager.deleteAccountKeys(USER))

        assertNull(store().deviceKey(USER))
        assertNull(store().pinnedAgentKey(USER, AGENT))
        assertNotNull(store().deviceKey("user-2"))
        assertTrue(manager.snapshot.value.pins.isEmpty())
    }

    @Test
    fun aDeleteThatFailed_finishesAtTheNextStart_beforeAnyKeyIsUsed() {
        val first = manager()
        first.load()
        val oldKey = first.deviceKey().publicKey
        first.pin(AGENT, agentKey(), replace = false, enrolledWith = first.deviceKey())

        storeFails = true
        assertTrue(manager().deleteAccountKeys(USER))
        assertNotNull(store().deviceKey(USER))
        storeFails = false

        val next = manager()
        next.load()

        assertEquals(AgentKeyLookup.NotPinned, next.lookup(AGENT))
        assertFalse(oldKey.contentEquals(next.deviceKey().publicKey))
        assertTrue(pendingDeletes.pending().isEmpty())
    }

    @Test
    fun aDeleteMarkerThatCannotBeCleared_blocksEveryAgent_andNoKeyIsMade() {
        val stuck = object : PendingKeyDeletes {
            override fun pending(): Set<String> = setOf(USER)

            override fun add(userId: String): Boolean = true

            override fun remove(userId: String): Boolean = false
        }
        store().getOrCreateDeviceKey(USER)
        store().pinAgentKey(USER, AGENT, agentKey())
        val manager = manager(stuck)

        manager.load()

        // The sign-out is not finished, so the account gets no key and no route.
        assertEquals(BlockReason.KeysUnreadable, blockReason(manager.lookup(AGENT)))
        assertEquals(BlockReason.KeysUnreadable, blockReason(manager.lookup("agent-2")))
        assertNull(store().deviceKey(USER))
        assertNull(store().pinnedAgentKey(USER, AGENT))
    }

    @Test
    fun threeFailedHandshakesInARow_markTheKeyAsChanged_andAGoodOneClearsIt() {
        val manager = manager()
        manager.load()
        manager.pin(AGENT, agentKey(), replace = false, enrolledWith = manager.deviceKey())

        manager.handshakeFailed(AGENT)
        manager.handshakeFailed(AGENT)
        assertTrue(manager.snapshot.value.keyChanged.isEmpty())
        manager.handshakeSucceeded(AGENT)
        manager.handshakeFailed(AGENT)
        manager.handshakeFailed(AGENT)
        assertTrue(manager.snapshot.value.keyChanged.isEmpty())

        manager.handshakeFailed(AGENT)
        assertEquals(setOf(AGENT), manager.snapshot.value.keyChanged)
        // The pin stays: a failed handshake never changes a key.
        assertTrue(manager.lookup(AGENT) is AgentKeyLookup.Pinned)

        manager.handshakeSucceeded(AGENT)
        assertTrue(manager.snapshot.value.keyChanged.isEmpty())
    }

    @Test
    fun onlyTheRefusalDeviceNotEnrolled_marksTheDeviceAsRemoved_untilAConnectionOpens() {
        val manager = manager()
        manager.load()
        manager.pin(AGENT, agentKey(), replace = false, enrolledWith = manager.deviceKey())

        manager.refused(AGENT, OpenRefusal.OPEN_REFUSED)
        assertTrue(manager.snapshot.value.removed.isEmpty())

        manager.refused(AGENT, OpenRefusal.DEVICE_NOT_ENROLLED)
        assertEquals(setOf(AGENT), manager.snapshot.value.removed)
        assertTrue(manager.lookup(AGENT) is AgentKeyLookup.Pinned)

        manager.opened(AGENT)
        assertTrue(manager.snapshot.value.removed.isEmpty())
    }

    @Test
    fun theStateOfAComputer_followsTheKeysFirst_andTheRelayHintsLast() {
        val pinned = SecureChannelSnapshot(ready = true, pins = mapOf(AGENT to "aaaa bbbb"))

        assertEquals(AgentSecurityState.Encrypted("aaaa bbbb"), pinned.stateOf(AGENT, agentProtocolVersion = 7))
        assertEquals(AgentSecurityState.NotEncrypted, pinned.stateOf("agent-2", agentProtocolVersion = 8))
        assertEquals(AgentSecurityState.UpdateComputer, pinned.stateOf("agent-2", agentProtocolVersion = 7))
        assertEquals(AgentSecurityState.UpdateComputer, pinned.stateOf("agent-2", agentProtocolVersion = null))
        assertEquals(
            AgentSecurityState.DeviceRemoved("aaaa bbbb"),
            pinned.copy(removed = setOf(AGENT)).stateOf(AGENT, 8),
        )
        val changed = pinned.copy(keyChanged = setOf(AGENT))
        assertEquals(AgentSecurityState.KeyChanged("aaaa bbbb"), changed.stateOf(AGENT, 8))
        assertEquals(AgentSecurityState.Encrypted("aaaa bbbb"), changed.stateOf(AGENT, 8, online = false))
        assertEquals(
            AgentSecurityState.OtherAccount,
            SecureChannelSnapshot(ready = true, otherAccount = setOf(AGENT)).stateOf(AGENT, 8),
        )
        assertEquals(AgentSecurityState.KeysUnreadable, pinned.copy(keysUnreadable = true).stateOf(AGENT, 8))
        for (blocking in listOf(
            AgentSecurityState.DeviceRemoved("f"),
            AgentSecurityState.KeyChanged("f"),
            AgentSecurityState.KeysUnreadable,
            AgentSecurityState.OtherAccount,
        )) {
            assertTrue(blocking.toString(), blocking.isBlocking)
        }
        assertFalse(AgentSecurityState.Encrypted("f").isBlocking)
        assertFalse(AgentSecurityState.NotEncrypted.isBlocking)
    }


    private fun managerAt(clock: () -> Long) = SecureChannelManager(
        openKeyStore = { store() },
        currentUserId = { userId },
        pendingDeletes = pendingDeletes,
        nowMs = clock,
    )

    @Test
    fun afterAStrictModeRefusal_onePlaintextTryGoesInEachWindow_untilTheAgentServesPlaintext() {
        var now = 1_000_000L
        val manager = managerAt { now }
        manager.load()
        assertEquals(0L, manager.claimPlaintextTry(AGENT))

        manager.secureChannelRequired(AGENT)
        now += 1_000

        assertEquals(setOf(AGENT), manager.snapshot.value.strictMode)
        assertEquals(StrictModeGate.STRICT_RETRY_MS - 1_000, manager.claimPlaintextTry(AGENT))
        assertEquals(0L, manager.claimPlaintextTry("agent-2"))
        now += StrictModeGate.STRICT_RETRY_MS
        // The first caller of the new window makes the try; the others wait for the next one.
        assertEquals(0L, manager.claimPlaintextTry(AGENT))
        assertEquals(StrictModeGate.STRICT_RETRY_MS, manager.claimPlaintextTry(AGENT))

        manager.plaintextServed(AGENT)

        assertEquals(0L, manager.claimPlaintextTry(AGENT))
        assertEquals(emptySet<String>(), manager.snapshot.value.strictMode)
    }

    @Test
    fun aClockThatMovedBack_holdsAStrictAgentForNoMoreThanOneWindow() {
        var now = 1_000_000_000L
        val manager = managerAt { now }
        manager.load()
        manager.secureChannelRequired(AGENT)

        now -= 3_600_000L

        assertEquals(0L, manager.claimPlaintextTry(AGENT))
    }
    private companion object {
        const val ENCRYPTED_PREFS_FILE_CLASS = "com.mobaide.app.data.auth.EncryptedPrefsKt"
        const val USER = "user-1"
        const val AGENT = "agent-1"
    }
}
