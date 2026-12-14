package com.mobaide.app.data.securechannel

import com.mobaide.app.data.auth.DeviceIdentityStore
import com.mobaide.app.data.auth.UserIdentityStore
import com.mobaide.app.data.network.ApiException
import com.mobaide.app.data.network.CentralApi
import com.mobaide.app.data.network.dto.AgentSummaryResponse
import com.mobaide.app.data.repository.AgentRepository
import io.mockk.Runs
import io.mockk.coEvery
import io.mockk.every
import io.mockk.just
import io.mockk.mockk
import javax.crypto.Cipher
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.runBlocking
import okio.ByteString.Companion.toByteString
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * What [DeviceApproval] does for each computer (PROTOCOL.md "Secure channel approval ticket"): a
 * ticket, an add order, or nothing. The sealed value is opened as the new device opens it, and a
 * ticket as its agent opens it.
 */
class DeviceApprovalTest {

    private val approver = X25519KeyPair.generate()
    private val newDevice = X25519KeyPair.generate()
    private val linkSecret = newLinkSecret()
    private val agentKeys = HashMap<String, X25519KeyPair>()
    private val agents = MutableStateFlow(emptyList<AgentSummaryResponse>())
    private val managerState = MutableStateFlow(SecureChannelSnapshot())

    /** The agent ID of each add order that went to the order queue. */
    private val ordered = ArrayList<String>()
    private val sealed = ArrayList<String>()
    private var sealFailsWith: Exception? = null

    /** A computer of the account that this device has a pinned key for. */
    private fun computer(agentId: String, readsTickets: Boolean, online: Boolean = true): AgentSummaryResponse {
        agentKeys[agentId] = X25519KeyPair.generate()
        return AgentSummaryResponse(
            agent_id = agentId,
            name = agentId,
            online = online,
            created_at = "2026-12-01T00:00:00Z",
            supports_device_orders = true,
            supports_approval_tickets = readsTickets,
        )
    }

    private fun approve(caps: List<String>): ApprovalResult {
        val manager = mockk<SecureChannelManager>()
        every { manager.deviceKey() } returns approver
        every { manager.pinnedKey(any()) } answers { agentKeys[firstArg<String>()]?.publicKey }
        every { manager.snapshot } returns managerState
        val orders = mockk<SecureOrders>()
        every { orders.newRequestId() } returns "0102030405060708090a0b0c0d0e0f10"
        coEvery { orders.sendOrQueue(any(), SecureOrderPaths.DEVICES, any(), any(), any(), any()) } answers {
            val agentId = firstArg<String>()
            ordered += agentId
            if (agents.value.first { it.agent_id == agentId }.online) {
                OrderResult.Answered(SecureResponse(201, null, fromAgent = true))
            } else {
                OrderResult.Queued
            }
        }
        val agentRepository = mockk<AgentRepository>()
        coEvery { agentRepository.refreshAgents() } just Runs
        every { agentRepository.observeAgents() } returns agents
        val centralApi = mockk<CentralApi>()
        coEvery { centralApi.sealDeviceLink("user-token", LINK_ID, any()) } answers {
            sealFailsWith?.let { throw it }
            sealed += thirdArg<String>()
        }
        val userIdentityStore = mockk<UserIdentityStore>()
        every { userIdentityStore.getUserAccessToken() } returns "user-token"
        val deviceIdentityStore = mockk<DeviceIdentityStore>()
        every { deviceIdentityStore.getDeviceName() } returns "Pixel 8"
        val approval = DeviceApproval(
            manager = manager,
            orders = orders,
            agentRepository = agentRepository,
            centralApi = centralApi,
            userIdentityStore = userIdentityStore,
            deviceIdentityStore = deviceIdentityStore,
            nowSeconds = { NOW },
            io = Dispatchers.Unconfined,
        )
        val code = ApprovalCode(
            linkId = LINK_ID,
            expUnix = NOW + 600,
            deviceKey = newDevice.publicKey.toByteString().hex(),
            linkSecret = linkSecret.toByteString().hex(),
            deviceId = DEVICE_ID,
            platform = "ios",
            name = "iPhone 17",
            caps = caps,
        )
        return runBlocking { approval.approve(code) }
    }

    private fun ApprovalResult.statuses(): Map<String, ComputerApprovalStatus> =
        (this as ApprovalResult.Done).computers.associate { it.agentId to it.status }

    /** The agents of the one sealed value that the relay took, as the new device reads them. */
    private fun linked(): Map<String, LinkedAgent> =
        openLinkedAgents(sealed.single(), linkSecret, LINK_ID, newDevice.publicKey).agents.associateBy { it.agentId }

    /**
     * The plaintext of [ticket] as the agent [agentId] gets it: with its own
     * private key, and bound to its ID, the approving key and the key of the
     * new device. It throws when one of them does not fit.
     */
    private fun openedByAgent(agentId: String, ticket: String): String {
        val raw = checkNotNull(b64urlDecode(ticket))
        // Version (1 byte), approver key (32), nonce (12), then the sealed text.
        val key = ticketKey(agentKeys.getValue(agentId), raw.copyOfRange(1, 33))
        return Cipher.getInstance("AES/GCM/NoPadding").run {
            init(Cipher.DECRYPT_MODE, SecretKeySpec(key, "AES"), GCMParameterSpec(128, raw, 33, 12))
            updateAAD(ticketAssociatedData(agentId, approver.publicKey, newDevice.publicKey))
            doFinal(raw, 45, raw.size - 45)
        }.toString(Charsets.UTF_8)
    }

    @Test
    fun aComputerGetsATicketAndNoAddOrder_onlyWhenItReadsTickets_andTheNewDeviceReadsThem_andThisDeviceCanUseIt() {
        agents.value = listOf(
            computer("reads-tickets", readsTickets = true, online = false),
            computer("older-agent", readsTickets = false),
            computer("own-ticket-waits", readsTickets = true),
            computer("own-ticket-refused", readsTickets = true),
        )
        // This device is new at two computers itself: it cannot approve there yet.
        managerState.value = SecureChannelSnapshot(
            approvalTickets = mapOf("own-ticket-waits" to "Pixel 7"),
            approvalRefused = mapOf("own-ticket-refused" to ApprovalRefusal.APPROVER_NOT_ENROLLED),
        )

        val result = approve(caps = listOf(APPROVAL_CAP_TICKET))

        assertEquals(
            mapOf(
                "reads-tickets" to ComputerApprovalStatus.TICKET,
                "older-agent" to ComputerApprovalStatus.APPROVED,
                "own-ticket-waits" to ComputerApprovalStatus.FAILED,
                "own-ticket-refused" to ComputerApprovalStatus.FAILED,
            ),
            result.statuses(),
        )
        // The ticket computer is offline, and still no order waits for it.
        assertEquals(listOf("older-agent"), ordered)
        val linked = linked()
        assertEquals(
            mapOf("reads-tickets" to LINK_ORDER_TICKET, "older-agent" to LINK_ORDER_SENT),
            linked.mapValues { it.value.order },
        )
        assertNull(linked.getValue("older-agent").ticket)
        val ticketed = linked.getValue("reads-tickets")
        assertEquals(agentKeys.getValue("reads-tickets").publicKey.toByteString().hex(), ticketed.agentKey)
        assertEquals(
            ticketPlaintext("ios", DEVICE_ID, NOW).toString(Charsets.UTF_8),
            openedByAgent("reads-tickets", checkNotNull(ticketed.ticket)),
        )
    }

    @Test
    fun aNewDeviceFromBeforeTickets_getsNoTicket_andEachComputerGetsTheAddOrder() {
        agents.value = listOf(
            computer("online", readsTickets = true),
            computer("offline", readsTickets = true, online = false),
        )

        val result = approve(caps = emptyList())

        assertEquals(
            mapOf("online" to ComputerApprovalStatus.APPROVED, "offline" to ComputerApprovalStatus.WAITING),
            result.statuses(),
        )
        assertEquals(listOf("offline", "online"), ordered.sorted())
        val linked = linked()
        assertEquals(
            mapOf("online" to LINK_ORDER_SENT, "offline" to LINK_ORDER_QUEUED),
            linked.mapValues { it.value.order },
        )
        assertEquals(listOf<String?>(null, null), linked.values.map { it.ticket })
    }

    @Test
    fun aTicketThatDidNotReachTheNewDevice_approvedNothing_andOnlyAnAddOrderThatWentOutStillCounts() {
        sealFailsWith = ApiException(404, "")
        agents.value = listOf(computer("reads-tickets", readsTickets = true))

        val onlyATicket = approve(caps = listOf(APPROVAL_CAP_TICKET))
        agents.value += computer("older-agent", readsTickets = false)
        val withAnAddOrder = approve(caps = listOf(APPROVAL_CAP_TICKET))

        val notDelivered = ComputerApproval(
            "reads-tickets",
            "reads-tickets",
            ComputerApprovalStatus.FAILED,
            DeviceApproval.TICKET_NOT_DELIVERED,
        )
        assertEquals(ApprovalResult.Failed(DeviceApproval.LINK_EXPIRED, listOf(notDelivered)), onlyATicket)
        assertEquals(
            ApprovalResult.KeysNotDelivered(
                listOf(notDelivered, ComputerApproval("older-agent", "older-agent", ComputerApprovalStatus.APPROVED)),
            ),
            withAnAddOrder,
        )
    }

    private companion object {
        const val LINK_ID = "000102030405060708090a0b0c0d0e0f"
        const val DEVICE_ID = "0f8fad5b-d9cb-469f-a165-70867728950e"
        const val NOW = 1_800_000_000L
    }
}
