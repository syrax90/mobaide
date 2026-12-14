package com.mobaide.app.data.securechannel

import com.mobaide.app.data.auth.DeviceIdentityStore
import com.mobaide.app.data.auth.UserIdentityStore
import com.mobaide.app.data.auth.requireAccessToken
import com.mobaide.app.data.network.ApiException
import com.mobaide.app.data.network.CentralApi
import com.mobaide.app.data.network.dto.AgentSummaryResponse
import com.mobaide.app.data.repository.AgentRepository
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import okio.ByteString.Companion.decodeHex
import okio.ByteString.Companion.toByteString

sealed interface ApprovalCodeCheck {
    /** [code] holds the link secret: keep it out of every UI state. */
    class Accepted(val code: ApprovalCode) : ApprovalCodeCheck

    data class Refused(val message: String) : ApprovalCodeCheck
}

enum class ComputerApprovalStatus {
    APPROVED,

    /**
     * The new device got an approval ticket for the computer and brings it
     * there itself. No order went out and none waits on this device.
     */
    TICKET,
    WAITING,
    BROWSERS_REFUSED,
    UPDATE_COMPUTER,
    FAILED,

    /** This device has no pinned key for the computer under this account: no order went to it. */
    NOT_INCLUDED,
}

/** What the approval did for one computer. [detail] is set for [ComputerApprovalStatus.FAILED]. */
data class ComputerApproval(
    val agentId: String,
    val agentName: String,
    val status: ComputerApprovalStatus,
    val detail: String? = null,
)

sealed interface ApprovalResult {
    data class Done(val computers: List<ComputerApproval>) : ApprovalResult

    /** This device has no pinned computer under the account: nothing was sent and nothing sealed. */
    data object NoComputers : ApprovalResult

    data class Failed(val message: String, val computers: List<ComputerApproval> = emptyList()) : ApprovalResult

    /** Add orders went out or wait in the queue, but the relay did not take the sealed keys. */
    data class KeysNotDelivered(val computers: List<ComputerApproval>) : ApprovalResult
}

/**
 * The approving device's side of "Secure channel device approval": check the
 * code, then handle each computer of the account that this device has a
 * pinned key for. A computer that reads approval tickets gets none of this
 * device's work: the new device gets a ticket for it and brings it there
 * itself. Another computer gets an add order, sent now or queued. Then seal
 * the keys and the tickets with the link secret of the code, and leave the
 * sealed value at the relay.
 *
 * The code and its secret go nowhere else: not to a log and not to storage.
 */
class DeviceApproval(
    private val manager: SecureChannelManager,
    private val orders: SecureOrders,
    private val agentRepository: AgentRepository,
    private val centralApi: CentralApi,
    private val userIdentityStore: UserIdentityStore,
    private val deviceIdentityStore: DeviceIdentityStore,
    private val nowSeconds: () -> Long = { System.currentTimeMillis() / 1000L },
    private val io: CoroutineDispatcher = Dispatchers.IO,
) {
    suspend fun check(text: String): ApprovalCodeCheck = withContext(io) {
        val code = parseApprovalCode(text) ?: return@withContext ApprovalCodeCheck.Refused(CODE_INVALID)
        if (code.expUnix < nowSeconds() - EXPIRY_GRACE_SECONDS) {
            return@withContext ApprovalCodeCheck.Refused(CODE_EXPIRED)
        }
        val ownKey = try {
            manager.deviceKey().publicKey.toByteString().hex()
        } catch (e: SecureChannelBlockedException) {
            return@withContext ApprovalCodeCheck.Refused(blockMessage(e.reason))
        }
        if (code.deviceKey == ownKey) return@withContext ApprovalCodeCheck.Refused(OWN_CODE)
        ApprovalCodeCheck.Accepted(code)
    }

    /** False when the keys were read and the signed-in account has no pinned computer on this device. */
    fun hasComputers(): Boolean {
        val snapshot = manager.snapshot.value
        return !snapshot.ready || snapshot.keysUnreadable || snapshot.pins.isNotEmpty()
    }

    suspend fun approve(code: ApprovalCode): ApprovalResult = withContext(io) {
        // The time of the user's approval goes into each add order, also a queued one.
        val orderedAt = nowSeconds()
        try {
            run(code, orderedAt)
        } catch (e: CancellationException) {
            throw e
        } catch (e: SecureChannelBlockedException) {
            ApprovalResult.Failed(blockMessage(e.reason))
        } catch (e: SecureChannelKeyStoreException) {
            ApprovalResult.Failed(SecureRequestInterceptor.KEYS_UNREADABLE_DETAIL)
        }
    }

    private suspend fun run(code: ApprovalCode, orderedAt: Long): ApprovalResult {
        // An approving device must be able to read its keys.
        val approverKey = manager.deviceKey()
        try {
            agentRepository.refreshAgents()
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            return ApprovalResult.Failed(SecureChannelEnrolment.SERVER_UNREACHABLE)
        }
        val listed = agentRepository.observeAgents().value
            .filter { isValidAgentId(it.agent_id) }
            // One order and one sealed key for each agent ID, also when the relay names an agent twice.
            .distinctBy { it.agent_id }
        val pinned = listed.mapNotNull { agent -> manager.pinnedKey(agent.agent_id)?.let { agent to it } }
        val agents = pinned.take(MAX_SEALED_AGENTS)
        if (agents.isEmpty()) return ApprovalResult.NoComputers
        val pinnedIds = pinned.mapTo(HashSet()) { (agent, _) -> agent.agent_id }
        val notIncluded = listed
            .filter { it.agent_id !in pinnedIds && (it.agent_protocol_version ?: 0) >= SECURE_CHANNEL_MIN_AGENT_PROTOCOL }
            .map { ComputerApproval(it.agent_id, it.name, ComputerApprovalStatus.NOT_INCLUDED) }

        // An agent whose open result says that this device cannot use it gets no ticket and no order.
        val before = manager.snapshot.value
        val (blockedBefore, usable) = agents.partition { (agent, _) -> before.cannotUse(agent.agent_id) }
        // The caps come from the code in hand, the capability of the agent from the list of the relay.
        val (ticketed, reachable) = usable.partition { (agent, _) -> code.readsTickets && agent.supports_approval_tickets }

        val order = buildJsonObject {
            put("device_key", code.deviceKey)
            put("name", code.name)
            put("platform", code.platform)
            put("device_id", code.deviceId)
            put("ordered_at", orderedAt)
        }
        val outcomes = coroutineScope {
            reachable.map { (agent, key) ->
                async {
                    val requestId = orders.newRequestId()
                    val result = orders.sendOrQueue(
                        agent.agent_id,
                        SecureOrderPaths.DEVICES,
                        order,
                        requestId,
                        deviceName = code.name,
                    )
                    Sent(agent, key, result, requestId)
                }
            }.awaitAll()
        }
        val after = manager.snapshot.value
        val computers = ArrayList<ComputerApproval>()
        val linked = ArrayList<LinkedAgent>()
        for ((agent, _) in blockedBefore) {
            computers += ComputerApproval(agent.agent_id, agent.name, ComputerApprovalStatus.FAILED, NOT_ENROLLED_HERE)
        }
        // A ticket needs no connection: the agent can be offline. No order goes out and none is queued.
        val newDeviceKey = code.deviceKey.decodeHex().toByteArray()
        for ((agent, key) in ticketed) {
            val ticket = try {
                makeApprovalTicket(
                    approverKey, key, agent.agent_id, newDeviceKey, code.platform, code.deviceId, orderedAt,
                )
            } catch (e: NoiseException) {
                computers += ComputerApproval(agent.agent_id, agent.name, ComputerApprovalStatus.FAILED, TICKET_FAILED)
                continue
            }
            computers += ComputerApproval(agent.agent_id, agent.name, ComputerApprovalStatus.TICKET)
            linked += LinkedAgent(agent.agent_id, key.toByteString().hex(), LINK_ORDER_TICKET, ticket)
        }
        for ((agent, key, result, requestId) in outcomes) {
            val (status, detail) = statusOf(result)
            // The attempt showed that this device cannot use the agent: the order leaves the queue.
            if (result == OrderResult.Queued && after.cannotUse(agent.agent_id)) {
                orders.withdraw(requestId)
                computers += ComputerApproval(agent.agent_id, agent.name, ComputerApprovalStatus.FAILED, NOT_ENROLLED_HERE)
                continue
            }
            computers += ComputerApproval(agent.agent_id, agent.name, status, detail)
            val linkOrder = when (status) {
                ComputerApprovalStatus.APPROVED -> LINK_ORDER_SENT
                ComputerApprovalStatus.WAITING -> LINK_ORDER_QUEUED
                else -> null
            } ?: continue
            linked += LinkedAgent(agent.agent_id, key.toByteString().hex(), linkOrder)
        }
        computers += notIncluded

        val sealed = sealLinkedAgents(
            LinkedAgents(cleanDeviceName(deviceIdentityStore.getDeviceName()), DeviceHello.PLATFORM_ANDROID, linked),
            linkSecret = code.linkSecret.decodeHex().toByteArray(),
            linkId = code.linkId,
            deviceKey = newDeviceKey,
        )
        try {
            centralApi.sealDeviceLink(userIdentityStore.requireAccessToken(), code.linkId, sealed)
        } catch (e: CancellationException) {
            throw e
        } catch (e: ApiException) {
            val message = when (e.code) {
                404 -> LINK_EXPIRED
                409 -> LINK_USED
                else -> SecureChannelEnrolment.SERVER_UNREACHABLE
            }
            return sealFailed(message, linked, computers)
        } catch (e: Exception) {
            return sealFailed(SecureChannelEnrolment.SERVER_UNREACHABLE, linked, computers)
        }
        return ApprovalResult.Done(computers)
    }

    // A ticket that did not reach the new device approved nothing. An add order that went out did.
    private fun sealFailed(message: String, linked: List<LinkedAgent>, computers: List<ComputerApproval>): ApprovalResult {
        val result = computers.map {
            if (it.status == ComputerApprovalStatus.TICKET) {
                it.copy(status = ComputerApprovalStatus.FAILED, detail = TICKET_NOT_DELIVERED)
            } else {
                it
            }
        }
        return if (linked.any { it.order != LINK_ORDER_TICKET }) {
            ApprovalResult.KeysNotDelivered(result)
        } else {
            ApprovalResult.Failed(message, result)
        }
    }

    private fun statusOf(result: OrderResult): Pair<ComputerApprovalStatus, String?> = when (result) {
        OrderResult.Queued -> ComputerApprovalStatus.WAITING to null
        OrderResult.UpdateComputer -> ComputerApprovalStatus.UPDATE_COMPUTER to null
        is OrderResult.NotSent -> ComputerApprovalStatus.FAILED to result.detail
        is OrderResult.Answered -> {
            val status = result.response.status
            val detail = SecureOrders.detailOf(result.response)
            when {
                status == 200 || status == 201 -> ComputerApprovalStatus.APPROVED to null
                status == 403 && detail == BROWSERS_REFUSED_ERROR -> ComputerApprovalStatus.BROWSERS_REFUSED to null
                status == 404 -> ComputerApprovalStatus.UPDATE_COMPUTER to null
                status == 400 && detail == DEVICE_LIST_FULL_ERROR -> ComputerApprovalStatus.FAILED to DEVICE_LIST_FULL
                status == 403 && detail == BROWSERS_CANNOT_APPROVE_ERROR ->
                    ComputerApprovalStatus.FAILED to BROWSERS_CANNOT_APPROVE
                status == 409 && detail == ORDER_OUT_OF_DATE_ERROR -> ComputerApprovalStatus.FAILED to ORDER_OUT_OF_DATE
                status == 409 && detail == DEVICE_REMOVED_LATER_ERROR ->
                    ComputerApprovalStatus.FAILED to DEVICE_REMOVED_LATER
                else -> ComputerApprovalStatus.FAILED to REFUSED
            }
        }
    }

    private data class Sent(
        val agent: AgentSummaryResponse,
        val key: ByteArray,
        val result: OrderResult,
        val requestId: String,
    )

    /**
     * Removed from the agent, its key changed, or this device's own approval
     * is on the way to it: a queued order, or a ticket of its own that the
     * agent did not take yet or refused.
     */
    private fun SecureChannelSnapshot.cannotUse(agentId: String): Boolean =
        agentId in removed || agentId in keyChanged || agentId in approvalPending ||
            agentId in approvalTickets || agentId in approvalRefused

    companion object {
        /** A code whose time passed this long ago is refused. */
        const val EXPIRY_GRACE_SECONDS = 60L
        private const val MAX_SEALED_AGENTS = 64
        private const val BROWSERS_REFUSED_ERROR = "browsers_refused"
        private const val DEVICE_LIST_FULL_ERROR = "device_list_full"
        private const val BROWSERS_CANNOT_APPROVE_ERROR = "browsers_cannot_approve"
        private const val ORDER_OUT_OF_DATE_ERROR = "order_out_of_date"
        private const val DEVICE_REMOVED_LATER_ERROR = "device_removed_later"

        const val CODE_INVALID = "This is not a valid approval code."
        const val CODE_EXPIRED = "This approval code expired. Make a new code on the new device."
        const val OWN_CODE =
            "This is the approval code of this device. Scan it on another phone that already uses your computers."
        const val LINK_EXPIRED = "The approval code expired before the approval reached the new device. " +
            "Make a new code on the new device."
        const val LINK_USED = "This approval code was used already. Make a new code on the new device."
        const val NOT_ENROLLED_HERE = "This device cannot reach this computer."
        const val TICKET_FAILED = "The approval for this computer could not be made."
        const val TICKET_NOT_DELIVERED = "The approval did not reach the new device."
        const val DEVICE_LIST_FULL = "This computer has the most devices it allows. Remove one first."
        const val REFUSED = "The computer refused the new device."
        const val BROWSERS_CANNOT_APPROVE = "This computer lists this device as a browser, and a browser cannot approve."
        const val ORDER_OUT_OF_DATE = "The clock of this device or of the computer is wrong."
        const val DEVICE_REMOVED_LATER = "The new device was removed from this computer after this approval."

        fun blockMessage(reason: BlockReason): String = when (reason) {
            BlockReason.NoAccount -> SecureRequestInterceptor.NO_ACCOUNT_DETAIL
            else -> SecureRequestInterceptor.KEYS_UNREADABLE_DETAIL
        }
    }
}
