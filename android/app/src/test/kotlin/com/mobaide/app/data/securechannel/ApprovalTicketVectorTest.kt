package com.mobaide.app.data.securechannel

import com.mobaide.app.testing.ProtocolFixtures
import com.mobaide.app.testing.toFixtureHex
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonObject
import okio.ByteString.Companion.decodeHex
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The Android arm of `tests/protocol_fixtures/secure_channel/approval_ticket.json`
 * (PROTOCOL.md "Secure channel approval ticket"), shared with the agent's
 * Python reference, iOS and web. Only the agent opens a ticket, so
 * `agent_cases` does not run here.
 */
class ApprovalTicketVectorTest {

    @Serializable
    private data class KeyCase(
        val name: String,
        val private_key_hex: String,
        val public_key_hex: String,
        val shared_secret_hex: String,
        val ticket_key_hex: String,
    )

    @Serializable
    private data class TicketCase(
        val name: String,
        val agent_id: String,
        val approver_private_hex: String,
        val approver_public_hex: String,
        val agent_public_hex: String,
        val device_key_hex: String,
        val platform: String,
        val device_id: String,
        val ordered_at: Long,
        val nonce_hex: String,
        val associated_data_hex: String,
        val plaintext_json: String,
        val ticket: String,
        val open_request: JsonObject,
    )

    @Serializable
    private data class ApprovalTicketFile(val ticket_keys: List<KeyCase>, val tickets: List<TicketCase>)

    private val file: ApprovalTicketFile = ProtocolFixtures.load("secure_channel/approval_ticket.json")

    private fun String.bytes(): ByteArray = decodeHex().toByteArray()

    @Test
    fun ticketKeys_comeFromTheKeyAgreementAndTheHkdfOfTheVectors() {
        assertTrue(file.ticket_keys.isNotEmpty())
        for (case in file.ticket_keys) {
            val own = X25519KeyPair.fromPrivateKey(case.private_key_hex.bytes())
            val peer = case.public_key_hex.bytes()

            assertEquals(case.name, case.shared_secret_hex, own.agree(peer).toFixtureHex())
            assertEquals(case.name, case.ticket_key_hex, ticketKey(own, peer).toFixtureHex())
        }
    }

    @Test
    fun tickets_areMadeAsTheVectorTicket_andGoIntoTheVectorOpenRequest() {
        assertTrue(file.tickets.isNotEmpty())
        for (case in file.tickets) {
            val approver = X25519KeyPair.fromPrivateKey(case.approver_private_hex.bytes())
            val deviceKey = case.device_key_hex.bytes()

            val ticket = makeApprovalTicket(
                approverKey = approver,
                agentPublicKey = case.agent_public_hex.bytes(),
                agentId = case.agent_id,
                deviceKey = deviceKey,
                platform = case.platform,
                deviceId = case.device_id,
                orderedAt = case.ordered_at,
                nonce = case.nonce_hex.bytes(),
            )

            assertEquals(case.name, case.approver_public_hex, approver.publicKey.toFixtureHex())
            assertEquals(
                case.name,
                case.associated_data_hex,
                ticketAssociatedData(case.agent_id, approver.publicKey, deviceKey).toFixtureHex(),
            )
            assertEquals(
                case.name,
                case.plaintext_json,
                ticketPlaintext(case.platform, case.device_id, case.ordered_at).toString(Charsets.UTF_8),
            )
            assertEquals(case.name, case.ticket, ticket)
            assertTrue(case.name, isTicketText(ticket))
            assertEquals(case.name, case.open_request, openRequestJson(case.device_id, null, ticket))
        }
    }
}
