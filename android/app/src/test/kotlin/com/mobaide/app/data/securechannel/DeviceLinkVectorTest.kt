package com.mobaide.app.data.securechannel

import com.mobaide.app.testing.ProtocolFixtures
import kotlinx.serialization.Serializable
import okio.ByteString.Companion.decodeHex
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The Android arm of `tests/protocol_fixtures/secure_channel/device_link.json`
 * (PROTOCOL.md "Secure channel device approval"), shared with the agent's
 * Python reference, iOS and web.
 */
class DeviceLinkVectorTest {

    @Serializable
    private data class CodeFields(
        val link_id: String,
        val exp_unix: Long,
        val device_key: String,
        val link_secret: String,
        val device_id: String,
        val platform: String,
        val device_name: String,
        val caps: List<String>,
    )

    @Serializable
    private data class EncodeCase(
        val name: String,
        val link_id: String,
        val exp_unix: Long,
        val device_key: String,
        val link_secret: String,
        val device_id: String,
        val platform: String,
        val device_name: String,
        val caps: List<String>,
        val expect: String,
    )

    @Serializable
    private data class ParseCase(val name: String, val raw: String, val expect: CodeFields? = null)

    @Serializable
    private data class ApprovedBy(val name: String, val platform: String)

    @Serializable
    private data class AgentEntry(val agent_id: String, val agent_key: String, val order: String, val ticket: String? = null)

    @Serializable
    private data class Linked(val approved_by: ApprovedBy, val agents: List<AgentEntry>)

    @Serializable
    private data class SealCase(
        val name: String,
        val link_id: String,
        val device_key_hex: String,
        val link_secret_hex: String,
        val nonce_hex: String,
        val plaintext_json: String,
        val sealed: String,
        val expect: Linked,
    )

    @Serializable
    private data class RejectedCase(
        val name: String,
        val link_id: String,
        val device_key_hex: String,
        val link_secret_hex: String,
        val sealed: String,
    )

    @Serializable
    private data class DeviceLinkFile(
        val code_encode_cases: List<EncodeCase>,
        val code_parse_cases: List<ParseCase>,
        val seal_cases: List<SealCase>,
        val rejected_sealed: List<RejectedCase>,
    )

    private val file: DeviceLinkFile = ProtocolFixtures.load("secure_channel/device_link.json")

    private fun String.bytes(): ByteArray = decodeHex().toByteArray()

    private fun ApprovalCode.fields() =
        CodeFields(linkId, expUnix, deviceKey, linkSecret, deviceId, platform, name, caps)

    private fun LinkedAgents.json() = Linked(
        ApprovedBy(approvedByName, approvedByPlatform),
        agents.map { AgentEntry(it.agentId, it.agentKey, it.order, it.ticket) },
    )

    @Test
    fun approvalCodes_encodeToTheVectorText() {
        assertTrue(file.code_encode_cases.isNotEmpty())
        for (case in file.code_encode_cases) {
            val code = ApprovalCode(
                case.link_id,
                case.exp_unix,
                case.device_key,
                case.link_secret,
                case.device_id,
                case.platform,
                case.device_name,
                case.caps,
            )

            assertEquals(case.name, case.expect, encodeApprovalCode(code))
        }
    }

    @Test
    fun approvalCodes_parseToTheVectorFields_orAreRefused() {
        assertTrue("no case to refuse", file.code_parse_cases.any { it.expect == null })
        for (case in file.code_parse_cases) {
            assertEquals(case.name, case.expect, parseApprovalCode(case.raw)?.fields())
        }
    }

    @Test
    fun sealCases_sealToTheVectorValue_andOpenBack() {
        assertTrue(file.seal_cases.isNotEmpty())
        for (case in file.seal_cases) {
            val secret = case.link_secret_hex.bytes()
            val deviceKey = case.device_key_hex.bytes()

            val sealed = sealLinkPlaintext(
                case.plaintext_json.toByteArray(Charsets.UTF_8),
                secret,
                case.link_id,
                deviceKey,
                nonce = case.nonce_hex.bytes(),
            )

            assertEquals(case.name, case.sealed, sealed)
            assertEquals(case.name, case.expect, openLinkedAgents(case.sealed, secret, case.link_id, deviceKey).json())
        }
    }

    @Test
    fun rejectedSealedValues_areRefusedAsAWhole() {
        assertTrue(file.rejected_sealed.isNotEmpty())
        for (case in file.rejected_sealed) {
            assertThrows(case.name, DeviceLinkException::class.java) {
                openLinkedAgents(case.sealed, case.link_secret_hex.bytes(), case.link_id, case.device_key_hex.bytes())
            }
        }
    }
}
