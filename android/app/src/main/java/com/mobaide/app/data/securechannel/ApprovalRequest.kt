package com.mobaide.app.data.securechannel

import com.mobaide.app.data.auth.DeviceIdentityStore
import com.mobaide.app.data.auth.UserIdentityStore
import com.mobaide.app.data.auth.requireAccessToken
import com.mobaide.app.data.network.ApiException
import com.mobaide.app.data.network.CentralApi
import com.mobaide.app.data.repository.AgentRepository
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okio.ByteString.Companion.decodeHex
import okio.ByteString.Companion.toByteString

/**
 * A link that waits for an approval. It holds the link secret, only in
 * memory: it never prints, and [wipe] clears the secret at the end.
 */
class PendingApproval internal constructor(
    val linkId: String,
    /** When the link ends, on the clock of this device (milliseconds). */
    val expiresAtMs: Long,
    /** The `MOBAE` text for the QR and the Copy button. It holds the secret. */
    val code: String,
    private val linkSecret: ByteArray,
    /** The public device key of the account that started the link. */
    internal val deviceKey: ByteArray,
) {
    internal fun open(sealed: String): LinkedAgents = openLinkedAgents(sealed, linkSecret, linkId, deviceKey)

    fun wipe() = linkSecret.fill(0)

    override fun toString(): String = "PendingApproval"
}

sealed interface ApprovalStart {
    class Started(val pending: PendingApproval) : ApprovalStart

    data class Failed(val message: String) : ApprovalStart
}

sealed interface ApprovalPoll {
    data object Waiting : ApprovalPoll

    /** The relay answered 404: the link expired, or a relay restart ended it. */
    data object Expired : ApprovalPoll

    class Ready(val linked: LinkedAgents) : ApprovalPoll

    /** The sealed value did not open or broke a rule. Nothing may be pinned from it. */
    data object Invalid : ApprovalPoll

    /** No answer this time: ask again. */
    data object Unreachable : ApprovalPoll
}

sealed interface ApprovalPin {
    data object Pinned : ApprovalPin

    /** The same key was pinned already. */
    data object Same : ApprovalPin

    /** A different key is pinned for the computer on this device: ask the user first. */
    data class ConfirmReplace(val savedFingerprint: String, val newFingerprint: String) : ApprovalPin

    data class Failed(val message: String) : ApprovalPin
}

/**
 * The new device's side of "Secure channel device approval": start a link,
 * show the code, ask for the sealed agent keys, open them with the link
 * secret, pin each key, and store the approval ticket that came with it. A
 * key from an approval is pinned at once: it came from an enrolled device of
 * the account, inside a value that only the link secret opens. It reads the
 * device key and never makes one.
 */
class ApprovalRequest(
    private val manager: SecureChannelManager,
    private val centralApi: CentralApi,
    private val userIdentityStore: UserIdentityStore,
    private val deviceIdentityStore: DeviceIdentityStore,
    private val agentRepository: AgentRepository,
    /** The app scope: a link is deleted also after the screen that showed it closed. */
    private val scope: CoroutineScope,
    private val nowMs: () -> Long = System::currentTimeMillis,
    private val io: CoroutineDispatcher = Dispatchers.IO,
) {
    suspend fun start(): ApprovalStart = withContext(io) {
        val deviceKey = try {
            manager.deviceKey().publicKey
        } catch (e: SecureChannelBlockedException) {
            return@withContext ApprovalStart.Failed(DeviceApproval.blockMessage(e.reason))
        }
        val created = try {
            centralApi.createDeviceLink(userIdentityStore.requireAccessToken())
        } catch (e: CancellationException) {
            throw e
        } catch (e: ApiException) {
            return@withContext ApprovalStart.Failed(if (e.code == 429) TOO_MANY_CODES else SecureChannelEnrolment.SERVER_UNREACHABLE)
        } catch (e: Exception) {
            return@withContext ApprovalStart.Failed(SecureChannelEnrolment.SERVER_UNREACHABLE)
        }
        if (!LINK_ID.matches(created.link_id)) {
            return@withContext ApprovalStart.Failed(SecureChannelEnrolment.SERVER_UNREACHABLE)
        }
        val secret = newLinkSecret()
        val code = encodeApprovalCode(
            ApprovalCode(
                linkId = created.link_id,
                expUnix = created.expires_at,
                deviceKey = deviceKey.toByteString().hex(),
                linkSecret = secret.toByteString().hex(),
                deviceId = deviceIdentityStore.getOrCreateDeviceId(),
                platform = DeviceHello.PLATFORM_ANDROID,
                name = cleanDeviceName(deviceIdentityStore.getDeviceName()),
                caps = listOf(APPROVAL_CAP_TICKET),
            ),
        )
        // The relay's clock gives the end; a clock that differs from it falls back to the link's 10 minutes.
        val now = nowMs()
        val seconds = (created.expires_at - now / 1000L).takeIf { it in 1..LINK_SECONDS } ?: LINK_SECONDS
        ApprovalStart.Started(PendingApproval(created.link_id, now + seconds * 1000L, code, secret, deviceKey))
    }

    suspend fun poll(pending: PendingApproval): ApprovalPoll = withContext(io) {
        val state = try {
            centralApi.getDeviceLink(userIdentityStore.requireAccessToken(), pending.linkId)
        } catch (e: CancellationException) {
            throw e
        } catch (e: ApiException) {
            return@withContext if (e.code == 404) ApprovalPoll.Expired else ApprovalPoll.Unreachable
        } catch (e: Exception) {
            return@withContext ApprovalPoll.Unreachable
        }
        when (state.status) {
            "waiting" -> ApprovalPoll.Waiting
            "ready" -> try {
                ApprovalPoll.Ready(pending.open(state.sealed ?: throw DeviceLinkException("no sealed value")))
            } catch (e: DeviceLinkException) {
                ApprovalPoll.Invalid
            }
            else -> ApprovalPoll.Waiting
        }
    }

    /**
     * Pins the key of one approved computer for the account that started
     * [pending], and stores the approval ticket of [agent] in the same write.
     * Only the pin of that account counts: pins of other accounts on this
     * device do not. [replace] is true only after the user confirmed that a
     * different pinned key must go, as for a pairing: a key that the user did
     * not accept stores no ticket. [approverName] is the device that approved.
     */
    suspend fun pin(
        pending: PendingApproval,
        agent: LinkedAgent,
        approverName: String,
        replace: Boolean,
    ): ApprovalPin = withContext(io) {
        try {
            val agentId = agent.agentId
            val agentKey = agent.agentKey.decodeHex().toByteArray()
            // Another account signed in since the code was shown: pin nothing.
            if (!manager.deviceKey().publicKey.contentEquals(pending.deviceKey)) {
                return@withContext ApprovalPin.Failed(ACCOUNT_CHANGED)
            }
            val ticket = agent.ticket?.takeIf { agent.order == LINK_ORDER_TICKET }
                ?.let { HeldTicket(it, approverName, nowMs()) }
            val own = manager.pinnedKey(agentId)
            val same = own?.contentEquals(agentKey) == true
            if (same && ticket == null) return@withContext ApprovalPin.Same
            if (own != null && !same && !replace) {
                return@withContext ApprovalPin.ConfirmReplace(agentKeyFingerprint(own), agentKeyFingerprint(agentKey))
            }
            // The device key is checked again under the manager's lock, at the write.
            manager.pinForDevice(
                agentId,
                agentKey,
                replace = own != null && !same,
                devicePublicKey = pending.deviceKey,
                ticket = ticket,
            )
            if (same) ApprovalPin.Same else ApprovalPin.Pinned
        } catch (e: CancellationException) {
            throw e
        } catch (e: SecureChannelBlockedException) {
            ApprovalPin.Failed(DeviceApproval.blockMessage(e.reason))
        } catch (e: SecureChannelKeyStoreException) {
            ApprovalPin.Failed(SecureChannelEnrolment.SAVE_FAILED)
        } catch (e: IllegalArgumentException) {
            ApprovalPin.Failed(SecureChannelEnrolment.SAVE_FAILED)
        }
    }

    /**
     * The approval brought the key that the account has already pinned for
     * [agentId], and the agent took the add order: earlier refusals of this
     * device by that agent no longer hold.
     */
    suspend fun forgetFaults(pending: PendingApproval, agentId: String) = withContext(io) {
        manager.forgetAgentFaults(agentId, pending.deviceKey)
    }

    /** The approval of [agentId] waits in the queue of [approverName]. */
    fun markWaiting(pending: PendingApproval, agentId: String, approverName: String) =
        manager.markApprovalPending(agentId, approverName, pending.deviceKey)

    /** Ends the link at the relay (best effort) and clears the secret. */
    suspend fun close(pending: PendingApproval) {
        pending.wipe()
        withContext(io) {
            try {
                centralApi.deleteDeviceLink(userIdentityStore.requireAccessToken(), pending.linkId)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                // The relay ends the link after 10 minutes anyway.
            }
        }
    }

    /** [close] on the app scope, for a screen that goes away. */
    fun cancel(pending: PendingApproval) {
        pending.wipe()
        scope.launch { close(pending) }
    }

    /** The computers show their new state: the list is read again. */
    suspend fun refreshComputers() {
        try {
            agentRepository.refreshAgents()
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            // The list refreshes at the next pull or event.
        }
    }

    companion object {
        private val LINK_ID = Regex("[0-9a-f]{32}")
        private const val LINK_SECONDS = 600L

        const val TOO_MANY_CODES = "Too many approval codes wait for this account. Try again in a few minutes."
        const val NOT_CHECKED = "The approval could not be checked. Make a new code and try again."
        const val ACCOUNT_CHANGED = "You signed in with another account. Make a new code and try again."
    }
}
