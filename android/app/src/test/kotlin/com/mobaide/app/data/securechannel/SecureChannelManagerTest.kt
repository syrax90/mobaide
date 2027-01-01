package com.mobaide.app.data.securechannel

import android.content.Context
import com.mobaide.app.data.auth.DeviceIdentityStore
import com.mobaide.app.data.auth.EncryptedPrefsFiles
import com.mobaide.app.data.auth.openEncryptedPrefs
import io.mockk.coEvery
import io.mockk.every
import io.mockk.mockk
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
        context.deleteSharedPreferences(STATE_PREFS)
        val prefs = context.getSharedPreferences(EncryptedPrefsFiles.SECURE_CHANNEL, Context.MODE_PRIVATE)
        mockkStatic(ENCRYPTED_PREFS_FILE_CLASS)
        every { openEncryptedPrefs(any(), EncryptedPrefsFiles.SECURE_CHANNEL, any(), false) } returns prefs
    }

    @After
    fun tearDown() {
        unmockkStatic(ENCRYPTED_PREFS_FILE_CLASS)
        context.deleteSharedPreferences(EncryptedPrefsFiles.SECURE_CHANNEL)
        context.deleteSharedPreferences(STATE_PREFS)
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

        // An account deletion and a new sign-in came between the open result and the pin.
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
    fun anAccountDeletion_deletesTheKeysOfThatAccountOnly() {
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

        // The deletion is not finished, so the account gets no key and no route.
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
        manager.agentListRead(USER, emptySet())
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
    fun aStrictModeHintOfTheAgentList_holdsBackEveryPlaintextTryToAnAgentWithNoPin_untilItGoes() {
        var now = 1_000_000L
        val manager = managerAt { now }
        manager.load()
        manager.pin(PINNED_AGENT, agentKey(), replace = false, enrolledWith = manager.deviceKey())
        val changed = ArrayList<String?>()
        manager.addPolicyListener { changed += it }
        manager.agentListRead(USER, setOf(AGENT, PINNED_AGENT))
        changed.clear()

        manager.setStrictModeHints(setOf(AGENT, PINNED_AGENT))

        // Shown at once, also while the computer is offline, before any try.
        assertEquals(AgentSecurityState.StrictMode, manager.snapshot.value.stateOf(AGENT, 8, online = false))
        assertEquals(StrictModeGate.STRICT_RETRY_MS, manager.claimPlaintextTry(AGENT))
        now += 10 * StrictModeGate.STRICT_RETRY_MS
        // No try in each window either: not one goes while the hint holds.
        assertEquals(StrictModeGate.STRICT_RETRY_MS, manager.claimPlaintextTry(AGENT))
        // A pin wins over the hint.
        assertTrue(manager.snapshot.value.stateOf(PINNED_AGENT, 8) is AgentSecurityState.Encrypted)

        manager.setStrictModeHints(emptySet())

        // The connections that the hint held back try at once.
        assertEquals(listOf<String?>(AGENT), changed)
        assertEquals(0L, manager.claimPlaintextTry(AGENT))
        assertEquals(AgentSecurityState.NotEncrypted, manager.snapshot.value.stateOf(AGENT, 8))
    }

    @Test
    fun aHintThatGoes_endsTheRefusalsOfThatAgent_andItsConnectionsTryAtOnce_butAnotherAgentKeepsItsRefusal() {
        var now = 1_000_000L
        val manager = managerAt { now }
        manager.load()
        manager.agentListRead(USER, setOf(AGENT))
        // A live plaintext connection was refused before the computer left strict mode; another computer refused too.
        manager.secureChannelRequired(AGENT)
        manager.secureChannelRequired("agent-2")
        val changed = ArrayList<String?>()
        manager.addPolicyListener { changed += it }
        now += 1_000

        // The next agent list: the relay says that the computer left strict mode.
        manager.setStrictModeHints(emptySet())

        assertEquals(listOf<String?>(AGENT), changed)
        assertEquals(setOf("agent-2"), manager.snapshot.value.strictMode)
        assertEquals(AgentSecurityState.NotEncrypted, manager.snapshot.value.stateOf(AGENT, 8))
        assertEquals(0L, manager.claimPlaintextTry(AGENT))
        assertEquals(StrictModeGate.STRICT_RETRY_MS - 1_000, manager.claimPlaintextTry("agent-2"))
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

    @Test
    fun beforeTheFirstAgentList_aPlaintextTryToAnAgentWithNoPinWaits_andTheListOfTheAccountDecidesAtOnce() {
        val manager = managerAt { NOW }
        manager.load()
        manager.attachAgentListReads()
        manager.pin(PINNED_AGENT, agentKey(), replace = false, enrolledWith = manager.deviceKey())
        val changed = ArrayList<String?>()
        manager.addPolicyListener { changed += it }

        // A short wait, not a refusal: no strict state shows and no try window starts.
        assertEquals(StrictModeGate.STRICT_HINT_RETRY_MS, manager.claimPlaintextTry(AGENT))
        assertEquals(StrictModeGate.STRICT_HINT_RETRY_MS, manager.claimPlaintextTry("agent-2"))
        assertEquals(StrictModeGate.STRICT_HINT_RETRY_MS, manager.strictHintWaitMs(AGENT))
        assertEquals(AgentSecurityState.NotEncrypted, manager.snapshot.value.stateOf(AGENT, 8))
        // A pin needs no agent list.
        assertEquals(0L, manager.claimPlaintextTry(PINNED_AGENT))
        // The list of another account is not the list of this one.
        manager.agentListRead("user-2", emptySet())
        assertEquals(StrictModeGate.STRICT_HINT_RETRY_MS, manager.claimPlaintextTry(AGENT))

        manager.agentListRead(USER, setOf(AGENT))

        // The waiting connections try again at once, and the hint decides.
        assertEquals(setOf<String?>(AGENT, "agent-2"), changed.toSet())
        assertEquals(StrictModeGate.STRICT_RETRY_MS, manager.claimPlaintextTry(AGENT))
        assertEquals(AgentSecurityState.StrictMode, manager.snapshot.value.stateOf(AGENT, 8))
        assertEquals(0L, manager.claimPlaintextTry("agent-2"))
        assertEquals(0L, manager.strictHintWaitMs("agent-2"))
    }

    @Test
    fun aManagerThatWasNeverAttachedToTheAgentListReads_waitsForNoHint() {
        val manager = managerAt { NOW }
        manager.load()

        assertEquals(0L, manager.strictHintWaitMs(AGENT))
        assertEquals(0L, manager.claimPlaintextTry(AGENT))
    }

    @Test
    fun withNoAgentList_aPlaintextTryWaitsNoLongerThanFiveSecondsAfterTheKeysWereRead() {
        var now = NOW
        val manager = managerAt { now }
        manager.load()
        manager.attachAgentListReads()

        now += StrictModeGate.STRICT_HINT_WAIT_MS - 200
        assertEquals(200L, manager.claimPlaintextTry(AGENT))
        now += 200

        assertEquals(0L, manager.claimPlaintextTry(AGENT))
        assertEquals(0L, manager.strictHintWaitMs(AGENT))
        // A list that comes later still holds the agent back by its hint.
        manager.agentListRead(USER, setOf(AGENT))
        assertEquals(StrictModeGate.STRICT_RETRY_MS, manager.claimPlaintextTry(AGENT))
    }

    @Test
    fun aSignOutOrAnotherAccount_waitsAgainForTheAgentListOfTheAccountThatIsSignedIn() {
        val manager = managerAt { NOW }
        manager.load()
        manager.attachAgentListReads()
        manager.agentListRead(USER, emptySet())
        assertEquals(0L, manager.claimPlaintextTry(AGENT))

        // The same account signs out and in again.
        assertTrue(manager.deleteAccountKeys(USER))
        manager.load()
        assertEquals(StrictModeGate.STRICT_HINT_RETRY_MS, manager.claimPlaintextTry(AGENT))

        // Another account signs in: the list of the first one does not count for it.
        manager.agentListRead(USER, emptySet())
        userId = "user-2"
        assertEquals(StrictModeGate.STRICT_HINT_RETRY_MS, manager.claimPlaintextTry(AGENT))

        // The list of an account can arrive before its keys are read.
        userId = "user-3"
        manager.agentListRead("user-3", emptySet())
        assertEquals(0L, manager.claimPlaintextTry(AGENT))
    }

    private fun SecureChannelManager.pinWithTicket(key: ByteArray, ticket: String, storedAt: Long) =
        pinForDevice(AGENT, key, replace = false, deviceKey().publicKey, HeldTicket(ticket, "Pixel 8", storedAt))

    private fun SecureChannelManager.ticketFor(agentId: String): String? =
        (lookup(agentId) as AgentKeyLookup.Pinned).approvalTicket

    private fun ticketsInTheStore(): Map<String, String> =
        store().approvalTickets(USER).mapValues { it.value.ticket }

    @Test
    fun anApprovalTicket_goesOnTheRequestsConnectionOnly_andEndsOnlyWithTheAnswerToTheConnectionThatCarriedIt() {
        val manager = managerAt { NOW }
        manager.load()
        val key = agentKey()
        val fingerprint = agentKeyFingerprint(key)
        val answered = ArrayList<String>()
        manager.addTicketListener { answered += it }
        val deviceIdentityStore = mockk<DeviceIdentityStore>()
        every { deviceIdentityStore.getDeviceName() } returns "Pixel 9"
        coEvery { deviceIdentityStore.getOrCreateDeviceId() } returns "0f8fad5b-d9cb-469f-a165-70867728950e"
        val dialer = SecureDialer(manager, deviceIdentityStore)

        manager.pinWithTicket(key, TICKET, storedAt = NOW)

        for (purpose in Purpose.entries) {
            val sessionId = if (purpose == Purpose.SESSION_IO) "s-1" else ""
            assertEquals(
                purpose.name,
                TICKET.takeIf { purpose == Purpose.REQUESTS },
                dialer.paramsFor(AGENT, purpose, sessionId)!!.approvalTicket,
            )
        }
        assertTrue(dialer.holdsApprovalTicket(AGENT))
        assertFalse(dialer.holdsApprovalTicket("agent-2"))
        assertEquals(
            AgentSecurityState.ApprovalCarried(fingerprint, "Pixel 8", online = true),
            manager.snapshot.value.stateOf(AGENT, 8),
        )

        // None of these is the answer of the agent to this ticket.
        manager.handshakeFailed(AGENT)
        manager.refused(AGENT, OpenRefusal.OPEN_REFUSED)
        manager.refused(AGENT, OpenRefusal.BROWSERS_REFUSED)
        manager.refused(AGENT, OpenRefusal.APPROVAL_REFUSED)
        manager.refused(AGENT, OpenRefusal.DEVICE_NOT_ENROLLED)
        manager.ticketAccepted(AGENT, OLDER_TICKET)
        manager.ticketRefused(AGENT, OLDER_TICKET, ApprovalRefusal.TICKET_INVALID)

        assertEquals(mapOf(AGENT to TICKET), ticketsInTheStore())
        assertEquals(TICKET, dialer.paramsFor(AGENT, Purpose.REQUESTS)!!.approvalTicket)
        assertTrue(answered.isEmpty())
        // device_not_enrolled for a connection with a ticket: the computer is too old to read it.
        assertEquals(
            AgentSecurityState.ApprovalNeedsUpdate(fingerprint, "Pixel 8"),
            manager.snapshot.value.stateOf(AGENT, 8),
        )

        manager.ticketRefused(AGENT, TICKET, ApprovalRefusal.DEVICE_REMOVED_LATER)

        assertEquals(emptyMap<String, String>(), ticketsInTheStore())
        assertFalse(dialer.holdsApprovalTicket(AGENT))
        // The pin stays: only the ticket is gone.
        assertNull(manager.ticketFor(AGENT))
        assertArrayEquals(key, store().pinnedAgentKey(USER, AGENT))
        assertEquals(listOf(AGENT), answered)
        assertEquals(
            AgentSecurityState.ApprovalRefused(fingerprint, ApprovalRefusal.DEVICE_REMOVED_LATER),
            manager.snapshot.value.stateOf(AGENT, 8),
        )

        // A new approval for the same key: the refusal is out of date, and the agent takes the new ticket.
        manager.pinWithTicket(key, NEWER_TICKET, storedAt = NOW)
        assertEquals(NEWER_TICKET, manager.ticketFor(AGENT))
        manager.opened(AGENT)
        manager.ticketAccepted(AGENT, NEWER_TICKET)

        assertEquals(emptyMap<String, String>(), ticketsInTheStore())
        assertNull(manager.ticketFor(AGENT))
        assertEquals(listOf(AGENT, AGENT), answered)
        assertEquals(AgentSecurityState.Encrypted(fingerprint), manager.snapshot.value.stateOf(AGENT, 8))
    }

    @Test
    fun anApprovalTicket_isDeletedThirtyDaysAfterItWasStored_alsoWhenTheAppWasNotRunning() {
        var now = NOW
        val manager = managerAt { now }
        manager.load()
        val key = agentKey()
        manager.pinWithTicket(key, TICKET, storedAt = NOW)

        now = NOW + TICKET_MAX_AGE_MS - 1
        // A new start of the app reads the ticket from the store.
        assertEquals(TICKET, managerAt { now }.ticketFor(AGENT))
        assertTrue(manager.holdsApprovalTicket(AGENT))

        now = NOW + TICKET_MAX_AGE_MS
        assertFalse(manager.holdsApprovalTicket(AGENT))
        assertNull(manager.ticketFor(AGENT))
        assertTrue(manager.snapshot.value.approvalTickets.isEmpty())
        assertEquals(emptyMap<String, String>(), ticketsInTheStore())

        // The time passed while no manager ran: the next start deletes the ticket.
        manager.pinWithTicket(key, NEWER_TICKET, storedAt = now)
        now += TICKET_MAX_AGE_MS
        val restarted = managerAt { now }
        assertNull(restarted.ticketFor(AGENT))
        assertTrue(restarted.snapshot.value.approvalTickets.isEmpty())
        assertEquals(emptyMap<String, String>(), ticketsInTheStore())
        assertArrayEquals(key, store().pinnedAgentKey(USER, AGENT))
    }

    @Test
    fun anApprovalTicket_belongsToOneAccountAndOnePinnedKey_andGoesWithEitherOfThem() {
        val manager = managerAt { NOW }
        manager.load()
        manager.pinWithTicket(agentKey(), TICKET, storedAt = NOW)

        // Another account on this device does not bring the ticket of this one.
        userId = "user-2"
        manager.load()
        assertFalse(manager.holdsApprovalTicket(AGENT))
        assertTrue(manager.snapshot.value.approvalTickets.isEmpty())
        userId = USER
        assertEquals(TICKET, manager.ticketFor(AGENT))

        // The user paired the computer again with another key: the ticket was for the old key.
        val paired = agentKey()
        manager.pin(AGENT, paired, replace = true, enrolledWith = manager.deviceKey())
        assertNull(manager.ticketFor(AGENT))
        assertEquals(emptyMap<String, String>(), ticketsInTheStore())

        manager.pinWithTicket(paired, NEWER_TICKET, storedAt = NOW)
        assertTrue(manager.deleteAccountKeys(USER))

        assertEquals(emptyMap<String, String>(), ticketsInTheStore())
        assertTrue(manager.snapshot.value.approvalTickets.isEmpty())
        manager.load()
        assertFalse(manager.holdsApprovalTicket(AGENT))
    }

    private fun statePrefs() = context.getSharedPreferences(STATE_PREFS, Context.MODE_PRIVATE)

    private fun accountStore() = SecureChannelAccountStore { statePrefs() }

    /** A new start of the app: the manager and its account store read everything from the files. */
    private fun startedManager() = SecureChannelManager(
        openKeyStore = { store() },
        currentUserId = { userId },
        pendingDeletes = pendingDeletes,
        accountState = accountStore(),
        nowMs = { NOW },
    ).also { it.load() }

    private fun SecureChannelManager.refuseTicket(key: ByteArray, ticket: String, reason: String) {
        pinWithTicket(key, ticket, storedAt = NOW)
        ticketRefused(AGENT, ticket, reason)
    }

    @Test
    fun theReasonOfARefusedApproval_staysOverARestart_andOnlyItsCodeIsStored() {
        val key = agentKey()
        val fingerprint = agentKeyFingerprint(key)
        startedManager().refuseTicket(key, TICKET, ApprovalRefusal.DEVICE_REMOVED_LATER)

        assertEquals(
            AgentSecurityState.ApprovalRefused(fingerprint, ApprovalRefusal.DEVICE_REMOVED_LATER),
            startedManager().snapshot.value.stateOf(AGENT, 8),
        )
        assertEquals(mapOf(AGENT to ApprovalRefusal.DEVICE_REMOVED_LATER), accountStore().approvalRefusals(USER))
        assertFalse(statePrefs().all.toString().contains(TICKET))

        // A reason of a newer agent that this client does not know: from the agent, then from the file.
        startedManager().refuseTicket(key, NEWER_TICKET, UNKNOWN_REASON)
        assertEquals(mapOf(AGENT to ApprovalRefusal.TICKET_INVALID), accountStore().approvalRefusals(USER))
        accountStore().saveApprovalRefusals(USER, mapOf(AGENT to UNKNOWN_REASON))
        assertEquals(
            AgentSecurityState.ApprovalRefused(fingerprint, ApprovalRefusal.TICKET_INVALID),
            startedManager().snapshot.value.stateOf(AGENT, 8),
        )
    }

    @Test
    fun theReasonOfARefusedApproval_leavesTheStore_whenAConnectionOpensOrAPinComes() {
        val key = agentKey()
        val manager = startedManager()
        val ends = listOf<Pair<String, () -> Unit>>(
            "an open result ok" to { manager.opened(AGENT) },
            "a pairing" to { manager.pin(AGENT, key, replace = false, enrolledWith = manager.deviceKey()) },
            "a new approval" to { manager.pinWithTicket(key, NEWER_TICKET, storedAt = NOW) },
        )

        for ((name, end) in ends) {
            manager.refuseTicket(key, TICKET, ApprovalRefusal.APPROVER_NOT_ENROLLED)
            assertEquals(
                name,
                mapOf(AGENT to ApprovalRefusal.APPROVER_NOT_ENROLLED),
                accountStore().approvalRefusals(USER),
            )

            end()

            assertEquals(name, emptyMap<String, String>(), manager.snapshot.value.approvalRefused)
            assertEquals(name, emptyMap<String, String>(), accountStore().approvalRefusals(USER))
            assertEquals(name, emptyMap<String, String>(), startedManager().snapshot.value.approvalRefused)
        }
        // The new approval is the last end: its ticket waits now.
        assertEquals(
            AgentSecurityState.ApprovalCarried(agentKeyFingerprint(key), "Pixel 8", online = true),
            startedManager().snapshot.value.stateOf(AGENT, 8),
        )
    }

    @Test
    fun anAccountDeletion_deletesTheRefusalReasonsOfThatAccountOnly() {
        val manager = startedManager()
        manager.refuseTicket(agentKey(), TICKET, ApprovalRefusal.ORDER_OUT_OF_DATE)
        userId = "user-2"
        manager.load()
        manager.refuseTicket(agentKey(), OLDER_TICKET, ApprovalRefusal.APPROVER_IS_BROWSER)

        // The other account signs in on this device: it reads its own reason, and changes neither.
        userId = USER
        manager.load()
        assertEquals(mapOf(AGENT to ApprovalRefusal.ORDER_OUT_OF_DATE), manager.snapshot.value.approvalRefused)

        assertTrue(manager.deleteAccountKeys(USER))

        assertEquals(emptyMap<String, String>(), accountStore().approvalRefusals(USER))
        manager.load()
        assertEquals(emptyMap<String, String>(), manager.snapshot.value.approvalRefused)
        userId = "user-2"
        assertEquals(
            mapOf(AGENT to ApprovalRefusal.APPROVER_IS_BROWSER),
            startedManager().snapshot.value.approvalRefused,
        )
    }

    @Test
    fun anAccountDeletion_deletesTheComputersThatTheEnrolmentPromptNamed_forThatAccountOnly() {
        val manager = startedManager()
        accountStore().addAskedAgents(USER, listOf(AGENT))
        accountStore().addAskedAgents("user-2", listOf("agent-2"))

        assertTrue(manager.deleteAccountKeys(USER))

        // The next sign-in of the account names its computers again.
        assertEquals(emptySet<String>(), accountStore().askedAgents(USER))
        assertEquals(setOf("agent-2"), accountStore().askedAgents("user-2"))
    }

    @Test
    fun aStart_keepsAStoredRefusalReason_onlyForAPinnedAgentThatHasNoTicket() {
        val key = agentKey()
        val manager = startedManager()
        manager.pinWithTicket(key, TICKET, storedAt = NOW)
        manager.pin(PINNED_AGENT, agentKey(), replace = false, enrolledWith = manager.deviceKey())
        accountStore().saveApprovalRefusals(
            USER,
            mapOf(
                AGENT to ApprovalRefusal.DEVICE_REMOVED_LATER,
                "agent-2" to ApprovalRefusal.APPROVER_NOT_ENROLLED,
                PINNED_AGENT to ApprovalRefusal.ORDER_OUT_OF_DATE,
            ),
        )

        val restarted = startedManager()

        val kept = mapOf(PINNED_AGENT to ApprovalRefusal.ORDER_OUT_OF_DATE)
        assertEquals(kept, restarted.snapshot.value.approvalRefused)
        assertEquals(kept, accountStore().approvalRefusals(USER))
        // The ticket is newer than the reason: the agent has not answered it yet.
        assertEquals(
            AgentSecurityState.ApprovalCarried(agentKeyFingerprint(key), "Pixel 8", online = true),
            restarted.snapshot.value.stateOf(AGENT, 8),
        )
    }

    private companion object {
        const val ENCRYPTED_PREFS_FILE_CLASS = "com.mobaide.app.data.auth.EncryptedPrefsKt"
        const val STATE_PREFS = "secure-channel-manager-test-state"
        const val PINNED_AGENT = "agent-3"
        const val UNKNOWN_REASON = "reason_of_a_newer_agent"
        const val USER = "user-1"
        const val AGENT = "agent-1"
        const val NOW = 1_800_000_000_000L
        const val TICKET = "dGlja2V0LTI"
        const val OLDER_TICKET = "dGlja2V0LTE"
        const val NEWER_TICKET = "dGlja2V0LTM"
    }
}
