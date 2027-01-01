package com.mobaide.app.data.securechannel

import android.util.Log
import java.security.MessageDigest
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import okio.ByteString.Companion.toByteString

/** Why no connection to an agent can open and no call can go out. Never a reason to use plaintext. */
enum class BlockReason {
    /** The key store cannot be read, or a pending key deletion could not finish. */
    KeysUnreadable,

    /** The user ID of the signed-in account is missing, empty or malformed. */
    NoAccount,

    /** Another account on this device has a pinned key for the agent. */
    OtherAccount,

    InvalidAgentId,

    /** The account has no device key: only a sign-in or a start makes one. */
    NoDeviceKey,
}

class SecureChannelBlockedException(val reason: BlockReason) :
    Exception("the secure channel state blocks this connection: $reason")

interface SecureChannelMonitor {
    fun handshakeSucceeded(agentId: String)

    /** The handshake failed while the agent was online. */
    fun handshakeFailed(agentId: String)

    fun opened(agentId: String)

    /** The open result was a refusal. It came inside the channel. */
    fun refused(agentId: String, error: String)

    /** The open result `ok` of a `requests` connection whose open request had [ticket]. It comes after [opened]. */
    fun ticketAccepted(agentId: String, ticket: String) {}

    /** The open result `approval_refused` for [ticket], with its reason. It comes after [refused]. */
    fun ticketRefused(agentId: String, ticket: String, reason: String) {}
}

/**
 * What the screens show for the secure channel of the signed-in account.
 * [pins] maps the ID of each agent that has a pinned key to the fingerprint
 * of that key. [otherAccount] holds the agents that only another account on
 * this device has pinned.
 */
data class SecureChannelSnapshot(
    /** False until the keys of the signed-in account were read: show no state before that. */
    val ready: Boolean = false,
    val keysUnreadable: Boolean = false,
    val pins: Map<String, String> = emptyMap(),
    val otherAccount: Set<String> = emptySet(),
    val removed: Set<String> = emptySet(),
    val keyChanged: Set<String> = emptySet(),
    /** The agents whose open result was `browsers_refused`. */
    val browsersRefused: Set<String> = emptySet(),
    /**
     * The agents with no pin that refused a plaintext connection of this
     * device, or that the agent list of the relay shows in strict mode.
     */
    val strictMode: Set<String> = emptySet(),
    /**
     * Agent ID → the name of the device that approved this device while the
     * agent was offline. Until the agent's first open result `ok`, a
     * `device_not_enrolled` means that the order has not reached it yet.
     */
    val approvalPending: Map<String, String> = emptyMap(),
    /**
     * Agent ID → the name of the device whose approval ticket this device
     * holds for the agent. The agent has not taken the ticket yet.
     */
    val approvalTickets: Map<String, String> = emptyMap(),
    /**
     * Agent ID → the reason of the open result `approval_refused` for the
     * ticket of this device. It stays over a restart of the app.
     */
    val approvalRefused: Map<String, String> = emptyMap(),
)

class PinsOnDevice(val own: ByteArray?, val others: List<ByteArray>) {
    /**
     * A pinned key that is not [agentKey], or null. The key of the signed-in
     * account comes first. A pairing that brings [agentKey] must ask the user
     * before it sends anything when this is not null.
     */
    fun differentFrom(agentKey: ByteArray): ByteArray? =
        (listOfNotNull(own) + others).firstOrNull { !it.contentEquals(agentKey) }
}

sealed interface AgentKeyLookup {
    /** [approvalTicket] is the ticket that the account holds for the agent, or null. */
    class Pinned(
        val agentKey: ByteArray,
        val deviceKey: X25519KeyPair,
        val approvalTicket: String? = null,
    ) : AgentKeyLookup

    /** No account on this device has a pinned key for the agent: the proto-v7 plaintext paths are in use. */
    data object NotPinned : AgentKeyLookup

    /** An error, never "no key": open no connection and make no call. */
    data class Blocked(val reason: BlockReason) : AgentKeyLookup
}

/**
 * The fingerprint that every client and `mobaide-agent key` show for an agent
 * key: the SHA-256 hash of the 32 key bytes as 64 lowercase hex characters in
 * 16 groups of four.
 */
fun agentKeyFingerprint(agentKey: ByteArray): String =
    MessageDigest.getInstance("SHA-256").digest(agentKey).toByteString().hex().chunked(4).joinToString(" ")

/**
 * The secure channel keys and states of this device.
 *
 * It answers one question for every connection to an agent: secure, plaintext,
 * or none. Plaintext is the answer only when the keys were read and no account
 * on this device has a pinned key for the agent. The relay chooses the user ID
 * of a sign-in, so a pin under any user ID counts; a user ID that is missing or
 * malformed, an agent ID that is not valid, and a key store that cannot be
 * read all give "none". A close code never changes a key and never selects
 * plaintext.
 *
 * Only [load] (sign-in and start) and [retry] make a device key. Every other
 * call reads: an enrolment that runs across an account deletion cannot bring a key back.
 *
 * [openKeyStore] throws when the key file cannot be opened. That state stays
 * until [retry]: this class makes no new key over a store that it cannot read.
 */
class SecureChannelManager(
    private val openKeyStore: () -> SecureChannelKeyStore,
    private val currentUserId: () -> String?,
    private val handshakeFailureLimit: Int = 3,
    private val pendingDeletes: PendingKeyDeletes = InMemoryPendingKeyDeletes(),
    /** The order queue, the approval marks and the refusal reasons of each account: deleted with its keys. */
    private val accountState: SecureChannelAccountStore? = null,
    private val nowMs: () -> Long = System::currentTimeMillis,
) : SecureChannelMonitor, StrictModeGate {

    private class Loaded(
        val userId: String,
        val deviceKey: X25519KeyPair?,
        val pins: Map<String, ByteArray>,
        val pinnedByAnyAccount: Set<String>,
    )

    private val lock = Any()
    private var keyStore: SecureChannelKeyStore? = null
    private var loaded: Loaded? = null
    private var unreadable = false
    private var accountForDeletion: String? = null
    private val handshakeFailures = HashMap<String, Int>()
    private var removed = emptySet<String>()
    private var keyChanged = emptySet<String>()
    private var browsersRefused = emptySet<String>()
    private var approvalPending = emptyMap<String, String>()
    private var strictMode = emptySet<String>()

    // The approval tickets of the loaded account, by agent ID.
    private var tickets = emptyMap<String, HeldTicket>()

    // Agent ID → the reason code of a refused ticket. setApprovalRefused changes one entry and saves it.
    private var approvalRefused = emptyMap<String, String>()

    // Agent ID → when the last plaintext try to that agent in strict mode started.
    private val strictTries = HashMap<String, Long>()

    // The agents that the agent list of the relay shows in strict mode.
    private var strictHints = emptySet<String>()

    // The user ID whose agent list was read: the strict mode hints of that account are known.
    private var strictHintsReadFor: String? = null

    // Until then a plaintext try to an agent with no pin waits for the agent list of the loaded account.
    private var strictHintsUntil: Long? = null

    // The agents whose last plaintext try waited for the agent list: they try again once it is read.
    private val strictHintWaiters = HashSet<String>()

    // Whether anything reads the agent list in this process: a process with no activity never does.
    private var agentListReadsAttached = false
    private val listeners = ArrayList<(String?) -> Unit>()
    private val ticketListeners = ArrayList<(String) -> Unit>()

    private val _snapshot = MutableStateFlow(SecureChannelSnapshot())
    val snapshot: StateFlow<SecureChannelSnapshot> = _snapshot.asStateFlow()

    /**
     * Called after a pin changed, a strict hint went away, a waited-for agent
     * list was read (with the agent ID) or the key store became readable
     * (with null): connections must open again, as [lookup] or
     * [claimPlaintextTry] now answers differently.
     */
    fun addPolicyListener(listener: (agentId: String?) -> Unit) {
        synchronized(lock) { listeners += listener }
    }

    /**
     * Called with the agent ID after the agent took or refused the approval
     * ticket of this device: the connections that waited for the `requests`
     * connection with the ticket open now.
     */
    fun addTicketListener(listener: (agentId: String) -> Unit) {
        synchronized(lock) { ticketListeners += listener }
    }

    /**
     * For a sign-in and a start only: reads the keys of the signed-in account
     * and makes its device key when it has none. Blocks on disk: do not call
     * it on the main thread.
     */
    fun load() {
        synchronized(lock) { keys(create = true) }
    }

    fun lookup(agentId: String): AgentKeyLookup = synchronized(lock) {
        if (!isValidAgentId(agentId)) return AgentKeyLookup.Blocked(BlockReason.InvalidAgentId)
        if (!isValidUserId(currentUserId())) return AgentKeyLookup.Blocked(BlockReason.NoAccount)
        val keys = keys(create = false) ?: return AgentKeyLookup.Blocked(BlockReason.KeysUnreadable)
        val pinned = keys.pins[agentId]
        when {
            pinned != null && keys.deviceKey != null ->
                AgentKeyLookup.Pinned(pinned, keys.deviceKey, liveTicket(agentId))
            pinned != null -> AgentKeyLookup.Blocked(BlockReason.NoDeviceKey)
            agentId in keys.pinnedByAnyAccount -> AgentKeyLookup.Blocked(BlockReason.OtherAccount)
            else -> AgentKeyLookup.NotPinned
        }
    }

    /**
     * True while the signed-in account holds an approval ticket for the
     * agent. Then only the `requests` connection opens: its open request
     * brings the ticket, and every other connection waits for its result.
     */
    fun holdsApprovalTicket(agentId: String): Boolean = synchronized(lock) {
        isValidUserId(currentUserId()) && keys(create = false) != null && liveTicket(agentId) != null
    }

    /** The device key of the signed-in account. It reads: an account with no key gets an error, not a new key. */
    fun deviceKey(): X25519KeyPair = synchronized(lock) {
        readKeys().deviceKey ?: throw SecureChannelBlockedException(BlockReason.NoDeviceKey)
    }

    /** The key that the signed-in account has pinned for the agent, or null. */
    fun pinnedKey(agentId: String): ByteArray? = synchronized(lock) {
        if (!isValidAgentId(agentId)) throw SecureChannelBlockedException(BlockReason.InvalidAgentId)
        readKeys().pins[agentId]?.copyOf()
    }

    /**
     * The keys that are pinned for the agent on this device: [PinsOnDevice.own]
     * by the signed-in account, [PinsOnDevice.others] by other accounts. It
     * reads the store, not a cache: the answer decides a question to the user.
     */
    fun pinsOnDevice(agentId: String): PinsOnDevice = synchronized(lock) {
        if (!isValidAgentId(agentId)) throw SecureChannelBlockedException(BlockReason.InvalidAgentId)
        val keys = readKeys()
        val pins = try {
            checkNotNull(keyStore).pinnedKeysForAgent(agentId)
        } catch (e: Exception) {
            throw SecureChannelBlockedException(BlockReason.KeysUnreadable)
        }
        PinsOnDevice(own = pins[keys.userId], others = (pins - keys.userId).values.toList())
    }

    /**
     * Pins the key of an agent after its open result `ok`. [replace] is true
     * only after the user confirmed that a different pinned key must go.
     * [enrolledWith] is the device key of that connection: when the account
     * has a different key now, or none (it was deleted in between), the pin
     * is refused.
     */
    fun pin(agentId: String, agentKey: ByteArray, replace: Boolean, enrolledWith: X25519KeyPair) =
        pinForDevice(agentId, agentKey, replace, enrolledWith.publicKey)

    /**
     * [pin] for the account whose device key is [devicePublicKey]: an
     * approval pins under the account that showed its code, never under an
     * account that signed in since. [ticket] is the approval ticket that came
     * with the key: it is stored in the same write as the pin, also when the
     * same key was pinned already. A pin that changes deletes the ticket for
     * the key that goes away.
     */
    fun pinForDevice(
        agentId: String,
        agentKey: ByteArray,
        replace: Boolean,
        devicePublicKey: ByteArray,
        ticket: HeldTicket? = null,
    ) {
        val notify = synchronized(lock) {
            if (!isValidAgentId(agentId)) throw SecureChannelBlockedException(BlockReason.InvalidAgentId)
            val keys = readKeys()
            if (keys.deviceKey?.publicKey?.contentEquals(devicePublicKey) != true) {
                throw SecureChannelBlockedException(BlockReason.NoDeviceKey)
            }
            val store = checkNotNull(keyStore)
            if (replace) {
                store.replacePinnedAgentKey(keys.userId, agentId, agentKey, ticket)
            } else {
                store.pinAgentKey(keys.userId, agentId, agentKey, ticket)
            }
            when {
                ticket != null -> tickets = tickets + (agentId to ticket)
                replace -> tickets = tickets - agentId
            }
            loaded = Loaded(
                keys.userId,
                keys.deviceKey,
                keys.pins + (agentId to agentKey.copyOf()),
                keys.pinnedByAnyAccount + agentId,
            )
            clearFaults(agentId)
            listeners.toList()
        }
        notify.forEach { it(agentId) }
    }

    /**
     * An approval brought the key that the account of [devicePublicKey] has
     * already pinned for [agentId], and the agent took the add order: what
     * the earlier open results and handshakes said about this device is out
     * of date. The pin does not change.
     */
    fun forgetAgentFaults(agentId: String, devicePublicKey: ByteArray) {
        val notify = synchronized(lock) {
            if (!isValidAgentId(agentId)) return
            val keys = try {
                readKeys()
            } catch (e: SecureChannelBlockedException) {
                return
            }
            if (keys.deviceKey?.publicKey?.contentEquals(devicePublicKey) != true) return
            if (agentId !in keys.pins) return
            // No fault to forget: healthy connections must not reconnect.
            val hadFault = agentId in removed || agentId in keyChanged || agentId in approvalRefused ||
                agentId in browsersRefused || handshakeFailures.containsKey(agentId)
            if (!hadFault) return
            clearFaults(agentId)
            listeners.toList()
        }
        notify.forEach { it(agentId) }
    }

    private fun clearFaults(agentId: String) {
        handshakeFailures.remove(agentId)
        removed = removed - agentId
        keyChanged = keyChanged - agentId
        browsersRefused = browsersRefused - agentId
        setApprovalRefused(agentId, null)
        strictMode = strictMode - agentId
        strictTries.remove(agentId)
        publish()
    }

    /**
     * The IDs of the agents that the signed-in account has a pinned key for.
     * Empty when the keys cannot be read: then nothing goes to any agent.
     */
    fun pinnedAgentIds(): Set<String> = synchronized(lock) {
        if (!isValidUserId(currentUserId())) return emptySet()
        keys(create = false)?.pins?.keys?.toSet().orEmpty()
    }

    /**
     * An approval reached this device, but its add order waits in the queue
     * of the approving device ([approverName]) for [agentId]. Kept for the
     * account until the agent's first open result `ok`.
     */
    fun markApprovalPending(agentId: String, approverName: String, devicePublicKey: ByteArray) {
        synchronized(lock) {
            if (!isValidAgentId(agentId)) return
            val keys = try {
                readKeys()
            } catch (e: SecureChannelBlockedException) {
                return
            }
            // Only for the account that showed the approval code.
            if (keys.deviceKey?.publicKey?.contentEquals(devicePublicKey) != true) return
            approvalPending = approvalPending + (agentId to approverName)
            saveApprovalMarks(keys.userId)
            publish()
        }
    }

    /**
     * Deletes the device key and the pinned agent keys of one account. Call
     * it only for an account deletion that the user asked for on this device:
     * no sign-out, no close code and no server message leads here.
     *
     * The marker goes first, so a delete that fails finishes at the next
     * [load], before any key is made or used. False when neither the delete
     * nor the marker could be written.
     */
    fun deleteAccountKeys(userId: String): Boolean = synchronized(lock) {
        // No key is ever stored under a user ID that is not valid.
        if (!isValidUserId(userId)) return true
        val marked = pendingDeletes.add(userId)
        val deleted = try {
            val store = keyStore ?: openKeyStore().also { keyStore = it }
            store.deleteAccount(userId)
            true
        } catch (e: Exception) {
            Log.w(TAG, "Cannot delete the keys of the account now (${e.javaClass.name})")
            false
        }
        // Not a key: a state that cannot be deleted now does not block the sign-out.
        try {
            accountState?.deleteAccount(userId)
        } catch (e: Exception) {
            Log.w(TAG, "Cannot delete the secure channel state of the account now (${e.javaClass.name})")
        }
        if (deleted) pendingDeletes.remove(userId)
        loaded = null
        handshakeFailures.clear()
        removed = emptySet()
        keyChanged = emptySet()
        browsersRefused = emptySet()
        approvalPending = emptyMap()
        tickets = emptyMap()
        approvalRefused = emptyMap()
        clearStrictMode()
        strictHintsReadFor = null
        publish()
        deleted || marked
    }

    /**
     * The user asked, on this device, to delete the signed-in account. The
     * relay can end the session before the app signs out, so the user ID is
     * kept from now: [takeAccountForDeletion] gives it to the sign-out that
     * follows. A close code alone never sets it.
     */
    fun rememberAccountForDeletion() {
        synchronized(lock) { accountForDeletion = currentUserId()?.takeIf(::isValidUserId) }
    }

    /** The ID from [rememberAccountForDeletion], one time. Call it also when the request was refused. */
    fun takeAccountForDeletion(): String? = synchronized(lock) {
        accountForDeletion.also { accountForDeletion = null }
    }

    /**
     * Drops what was read for an account that is no longer signed in, so that
     * the next account never sees its state. The stored keys stay.
     */
    fun signedOut() = synchronized(lock) {
        if (loaded != null && !isValidUserId(currentUserId())) forget()
    }

    /** Reads the key store again after it could not be read. True when the keys are readable now. */
    fun retry(): Boolean {
        val notify = synchronized(lock) {
            if (!unreadable) return true
            unreadable = false
            keyStore = null
            keys(create = true)
            if (unreadable) return false
            listeners.toList()
        }
        notify.forEach { it(null) }
        return true
    }

    override fun handshakeSucceeded(agentId: String) = synchronized(lock) {
        handshakeFailures.remove(agentId)
        if (agentId in keyChanged) {
            keyChanged = keyChanged - agentId
            publish()
        }
    }

    override fun handshakeFailed(agentId: String) = synchronized(lock) {
        val failures = (handshakeFailures[agentId] ?: 0) + 1
        handshakeFailures[agentId] = failures
        if (failures >= handshakeFailureLimit && agentId !in keyChanged) {
            keyChanged = keyChanged + agentId
            publish()
        }
    }

    override fun opened(agentId: String) = synchronized(lock) {
        if (agentId in removed || agentId in browsersRefused || agentId in approvalPending ||
            agentId in approvalRefused
        ) {
            removed = removed - agentId
            browsersRefused = browsersRefused - agentId
            setApprovalRefused(agentId, null)
            if (agentId in approvalPending) {
                approvalPending = approvalPending - agentId
                currentUserId()?.takeIf(::isValidUserId)?.let(::saveApprovalMarks)
            }
            publish()
        }
    }

    override fun refused(agentId: String, error: String) = synchronized(lock) {
        when {
            error == OpenRefusal.DEVICE_NOT_ENROLLED && agentId !in removed -> {
                removed = removed + agentId
                publish()
            }
            error == OpenRefusal.BROWSERS_REFUSED && agentId !in browsersRefused -> {
                browsersRefused = browsersRefused + agentId
                publish()
            }
        }
    }

    // The agent enrolled this device: the ticket did its work.
    override fun ticketAccepted(agentId: String, ticket: String) = endTicket(agentId, ticket, refusedFor = null)

    override fun ticketRefused(agentId: String, ticket: String, reason: String) =
        endTicket(agentId, ticket, refusedFor = reason)

    // Only the ticket that the connection carried goes away: a newer ticket
    // for the agent, or the ticket of an account that signed in since, stays.
    private fun endTicket(agentId: String, ticket: String, refusedFor: String?) {
        val notify = synchronized(lock) {
            if (tickets[agentId]?.ticket != ticket) return
            dropTicket(agentId)
            if (refusedFor != null) setApprovalRefused(agentId, ApprovalRefusal.code(refusedFor))
            publish()
            ticketListeners.toList()
        }
        notify.forEach { it(agentId) }
    }

    /** Called under the lock. The ticket of the agent, unless it is 30 days old: such a ticket goes away here. */
    private fun liveTicket(agentId: String): String? {
        val held = tickets[agentId] ?: return null
        if (!isExpired(held)) return held.ticket
        dropTicket(agentId)
        publish()
        return null
    }

    private fun isExpired(ticket: HeldTicket): Boolean = nowMs() - ticket.stored_at >= TICKET_MAX_AGE_MS

    private fun dropTicket(agentId: String) {
        tickets = tickets - agentId
        val userId = loaded?.userId ?: return
        try {
            keyStore?.deleteApprovalTicket(userId, agentId)
        } catch (e: Exception) {
            Log.w(TAG, "Cannot delete an approval ticket (${e.javaClass.name})")
        }
    }

    // A ticket lives only next to the pin of its agent, and for 30 days.
    private fun loadTickets(store: SecureChannelKeyStore, userId: String, pins: Map<String, ByteArray>): Map<String, HeldTicket> {
        val stored = try {
            store.approvalTickets(userId)
        } catch (e: Exception) {
            Log.w(TAG, "Cannot read the approval tickets (${e.javaClass.name})")
            return emptyMap()
        }
        val live = stored.filter { (agentId, ticket) -> agentId in pins && !isExpired(ticket) }
        (stored.keys - live.keys).forEach { store.deleteApprovalTicket(userId, it) }
        return live
    }

    override fun secureChannelRequired(agentId: String) {
        if (!isValidAgentId(agentId)) return
        synchronized(lock) {
            strictTries[agentId] = nowMs()
            if (agentId !in strictMode) {
                strictMode = strictMode + agentId
                publish()
            }
        }
    }

    override fun plaintextServed(agentId: String) {
        synchronized(lock) {
            strictTries.remove(agentId)
            if (agentId in strictMode) {
                strictMode = strictMode - agentId
                publish()
            }
        }
    }

    /**
     * The agents that the agent list of the relay shows with `strict_mode`:
     * no plaintext try goes to such an agent with no pin on this device. When
     * the hint goes, the agent left strict mode: its refusals end and its
     * connections try at once.
     */
    fun setStrictModeHints(agentIds: Set<String>) {
        val (cleared, notify) = synchronized(lock) {
            val next = agentIds.filterTo(HashSet(), ::isValidAgentId)
            if (next == strictHints) return
            val left = strictHints - next
            val cleared = left.filterTo(HashSet()) { holdsByHint(it) || it in strictMode }
            strictHints = next
            strictTries.keys.removeAll(left)
            strictMode = strictMode - left
            publish()
            cleared to listeners.toList()
        }
        for (agentId in cleared) notify.forEach { it(agentId) }
    }

    /** The agent list is read in this process; before this call, nothing waits for it. */
    fun attachAgentListReads() = synchronized(lock) { agentListReadsAttached = true }

    /**
     * The agent list of [userId] was read, or its read failed: a plaintext try
     * no longer waits for it. [strictAgentIds] are the hints of the list.
     */
    fun agentListRead(userId: String, strictAgentIds: Set<String>) {
        if (userId != currentUserId()) return
        setStrictModeHints(strictAgentIds)
        val (held, notify) = synchronized(lock) {
            if (userId != currentUserId() || userId == strictHintsReadFor) return
            strictHintsReadFor = userId
            val held = strictHintWaiters.toList()
            strictHintWaiters.clear()
            held to listeners.toList()
        }
        for (agentId in held) notify.forEach { it(agentId) }
    }

    override fun strictHintWaitMs(agentId: String): Long = synchronized(lock) { strictHintWait(agentId) }

    override fun claimPlaintextTry(agentId: String): Long = synchronized(lock) {
        val hintWait = strictHintWait(agentId)
        if (hintWait > 0) return hintWait
        if (holdsByHint(agentId)) return StrictModeGate.STRICT_RETRY_MS
        val last = strictTries[agentId] ?: return 0L
        val now = nowMs()
        val wait = last + StrictModeGate.STRICT_RETRY_MS - now
        // A clock that moved back must not hold the agent for longer than one window.
        if (wait in 1..StrictModeGate.STRICT_RETRY_MS) return wait
        strictTries[agentId] = now
        0L
    }

    /** Called under the lock. A pin under any account wins over the hint; before the keys are loaded, it holds nothing. */
    private fun holdsByHint(agentId: String): Boolean {
        val keys = loaded ?: return false
        return agentId in strictHints && agentId !in keys.pinnedByAnyAccount
    }

    /** Called under the lock. A pin under any account needs no agent list; with no keys, [lookup] decides. */
    private fun strictHintWait(agentId: String): Long {
        val keys = if (isValidAgentId(agentId)) keys(create = false) else null
        val left = (strictHintsUntil ?: 0L) - nowMs()
        // A clock that moved back must not hold the agent for longer than one wait.
        if (!agentListReadsAttached || keys == null || strictHintsReadFor == keys.userId ||
            agentId in keys.pinnedByAnyAccount ||
            left !in 1..StrictModeGate.STRICT_HINT_WAIT_MS
        ) {
            strictHintWaiters -= agentId
            return 0L
        }
        strictHintWaiters += agentId
        return minOf(left, StrictModeGate.STRICT_HINT_RETRY_MS)
    }

    private fun saveApprovalMarks(userId: String) {
        try {
            accountState?.saveApprovalMarks(userId, approvalPending)
        } catch (e: Exception) {
            Log.w(TAG, "Cannot save the approval marks (${e.javaClass.name})")
        }
    }

    private fun loadApprovalMarks(userId: String): Map<String, String> = try {
        accountState?.approvalMarks(userId).orEmpty().filterKeys(::isValidAgentId)
    } catch (e: Exception) {
        Log.w(TAG, "Cannot read the approval marks (${e.javaClass.name})")
        emptyMap()
    }

    /**
     * Called under the lock. Sets the refusal reason of an agent, or clears
     * it with null, and saves the reasons of the loaded account: the screens
     * show the reason again after a restart.
     */
    private fun setApprovalRefused(agentId: String, reason: String?) {
        if (approvalRefused[agentId] == reason) return
        approvalRefused = if (reason == null) approvalRefused - agentId else approvalRefused + (agentId to reason)
        val userId = loaded?.userId ?: return
        try {
            accountState?.saveApprovalRefusals(userId, approvalRefused)
        } catch (e: Exception) {
            Log.w(TAG, "Cannot save the approval refusals (${e.javaClass.name})")
        }
    }

    // A reason holds only next to the pin of its agent, and a newer ticket
    // for the agent ends it. A code that this client does not know reads as
    // ticket_invalid.
    private fun loadApprovalRefusals(userId: String, pins: Map<String, ByteArray>): Map<String, String> = try {
        val stored = accountState?.approvalRefusals(userId).orEmpty()
        val kept = stored.filterKeys { it in pins && it !in tickets }
        if (kept.size != stored.size) accountState?.saveApprovalRefusals(userId, kept)
        kept.mapValues { ApprovalRefusal.code(it.value) }
    } catch (e: Exception) {
        Log.w(TAG, "Cannot read the approval refusals (${e.javaClass.name})")
        emptyMap()
    }

    private fun readKeys(): Loaded {
        if (!isValidUserId(currentUserId())) throw SecureChannelBlockedException(BlockReason.NoAccount)
        return keys(create = false) ?: throw SecureChannelBlockedException(BlockReason.KeysUnreadable)
    }

    /**
     * The keys of the signed-in account. Null when no valid user ID is signed
     * in or the store cannot be read: both block every connection.
     */
    private fun keys(create: Boolean): Loaded? {
        val userId = currentUserId()?.takeIf(::isValidUserId)
        if (userId == null) {
            if (loaded != null) forget()
            return null
        }
        if (unreadable) return null
        loaded?.takeIf { it.userId == userId && (it.deviceKey != null || !create) }?.let { return it }
        if (loaded != null && loaded?.userId != userId) forget()
        loaded = try {
            val store = keyStore ?: openKeyStore().also { keyStore = it }
            finishPendingDeletes(store)
            val pins = store.pinnedAgentKeys(userId)
            val stored = store.deviceKey(userId)
            // A pin is made only with a device key. Pins with no device key
            // mean a damaged store: an error, and no reason to make a key.
            if (stored == null && pins.isNotEmpty()) {
                throw SecureChannelKeyStoreException("pinned keys with no device key")
            }
            val deviceKey = stored ?: if (create) store.getOrCreateDeviceKey(userId) else null
            approvalPending = loadApprovalMarks(userId)
            tickets = loadTickets(store, userId, pins)
            approvalRefused = loadApprovalRefusals(userId, pins)
            Loaded(userId, deviceKey, pins, store.agentIdsPinnedByAnyAccount())
        } catch (e: Exception) {
            Log.w(TAG, "Cannot read the secure channel keys (${e.javaClass.name})")
            unreadable = true
            null
        }
        if (loaded != null && strictHintsUntil == null) {
            strictHintsUntil = nowMs() + StrictModeGate.STRICT_HINT_WAIT_MS
        }
        publish()
        return loaded
    }

    // An account deletion whose delete did not finish: its keys go before any key is made or read.
    private fun finishPendingDeletes(store: SecureChannelKeyStore) {
        for (userId in pendingDeletes.pending()) {
            if (isValidUserId(userId)) {
                store.deleteAccount(userId)
                // Not a key: a state file that cannot be written does not block the keys.
                try {
                    accountState?.deleteAccount(userId)
                } catch (e: Exception) {
                    Log.w(TAG, "Cannot delete the secure channel state of an account (${e.javaClass.name})")
                }
            }
            if (!pendingDeletes.remove(userId)) {
                throw SecureChannelKeyStoreException("a key deletion could not be completed")
            }
        }
    }

    private fun forget() {
        loaded = null
        handshakeFailures.clear()
        removed = emptySet()
        keyChanged = emptySet()
        browsersRefused = emptySet()
        approvalPending = emptyMap()
        tickets = emptyMap()
        approvalRefused = emptyMap()
        clearStrictMode()
        // The list of the account that signs in now can be read before its keys.
        strictHintsReadFor = strictHintsReadFor?.takeIf { it == currentUserId() }
        publish()
    }

    private fun clearStrictMode() {
        strictMode = emptySet()
        strictTries.clear()
        strictHintsUntil = null
        strictHintWaiters.clear()
    }

    private fun publish() {
        val keys = loaded
        val blocked = unreadable && isValidUserId(currentUserId())
        _snapshot.value = SecureChannelSnapshot(
            ready = keys != null || blocked,
            keysUnreadable = blocked,
            pins = keys?.pins?.mapValues { agentKeyFingerprint(it.value) }.orEmpty(),
            otherAccount = keys?.let { it.pinnedByAnyAccount - it.pins.keys }.orEmpty(),
            removed = removed,
            keyChanged = keyChanged,
            browsersRefused = browsersRefused,
            approvalPending = if (keys != null) approvalPending else emptyMap(),
            approvalTickets = if (keys != null) {
                tickets.filterValues { !isExpired(it) }.mapValues { it.value.approved_by }
            } else {
                emptyMap()
            },
            approvalRefused = if (keys != null) approvalRefused else emptyMap(),
            strictMode = strictMode + (keys?.let { strictHints - it.pinnedByAnyAccount }.orEmpty()),
        )
    }

    private companion object {
        const val TAG = "SecureChannel"
    }
}
