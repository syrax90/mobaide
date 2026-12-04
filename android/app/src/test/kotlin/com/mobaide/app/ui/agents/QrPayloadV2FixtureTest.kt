package com.mobaide.app.ui.agents

import com.mobaide.app.testing.ProtocolFixtures
import kotlinx.serialization.Serializable
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The Android arm of `tests/protocol_fixtures/pairing/qr_payload_v2.json`.
 * `parse_cases` and `link_cases` apply: the app scans a code or a pairing
 * link and never encodes one.
 */
class QrPayloadV2FixtureTest {

    @Serializable
    private data class Fixture(val parse_cases: List<ParseCase>, val link_cases: List<LinkCase>)

    @Serializable
    private data class ParseCase(val name: String, val raw: String, val expect: Expectation? = null)

    @Serializable
    private data class Expectation(
        val relay_url: String,
        val nonce: String,
        val trust_key_fp: String,
        val exp_unix: Long,
        val agent_key: String,
        val pairing_secret: String,
        val agent_id: String,
    )

    @Serializable
    private data class LinkCase(val name: String, val payload: String, val expect: String)

    private val fixture: Fixture = ProtocolFixtures.load("pairing/qr_payload_v2.json")

    @Test
    fun parseTable_acceptsAndRejectsLikeEveryOtherPlatform() {
        assertTrue(fixture.parse_cases.isNotEmpty())
        for (case in fixture.parse_cases) {
            val expected = case.expect?.let {
                ParsedQrPairingPayload(
                    version = "MOBA2",
                    relayUrl = it.relay_url,
                    nonce = it.nonce,
                    trustKeyFp = it.trust_key_fp,
                    expUnix = it.exp_unix,
                    agentKey = it.agent_key,
                    pairingSecret = it.pairing_secret,
                    agentId = it.agent_id,
                )
            }
            assertEquals(case.name, expected, parseMoba2(case.raw))
            if (expected != null) {
                assertEquals(case.name, expected, parsePairingCode(case.raw))
                assertEquals(case.name, expected.nonce.isEmpty(), expected.isEnrolmentCode)
                assertTrue(case.name, expected.hasAgentKey)
            }
        }
    }

    @Test
    fun pairingLink_isReadLikeTheCodeItCarries() {
        assertTrue(fixture.link_cases.isNotEmpty())
        for (case in fixture.link_cases) {
            val fromCode = parseMoba2(case.payload)
            assertNotNull(case.name, fromCode)
            assertEquals(case.name, fromCode, parsePairingCode(case.expect))
        }
    }

    @Test
    fun pairingLink_withAFragmentThatIsNotACode_isRefused() {
        assertNull(parsePairingCode("https://app.mobaide.com/pair#"))
        assertNull(parsePairingCode("https://app.mobaide.com/pair#not base64!"))
        // Valid base64url of bytes that are not UTF-8.
        assertNull(parsePairingCode("https://app.mobaide.com/pair#__79"))
        // Valid base64url of a text that is not a pairing code.
        assertNull(parsePairingCode("https://app.mobaide.com/pair#aGVsbG8"))
    }

    @Test
    fun anEnrolmentCodeWithAnAgentIdThatIsNotValid_isRefused() {
        val key = "a1".repeat(32)
        val secret = "b2".repeat(32)
        fun code(agentId: String) = "MOBA2|https://relay.test||ff|100|$key|$secret|$agentId"

        assertNotNull(parseMoba2(code("agent-0123456789abcdef")))
        for (agentId in listOf("agent/1", "agent 1", "..", "a".repeat(65), "agent\n1")) {
            assertNull(agentId, parseMoba2(code(agentId)))
            assertNull(agentId, parsePairingCode(code(agentId)))
        }
    }

    @Test
    fun aVersion1Code_carriesNoAgentKey() {
        val parsed = parsePairingCode("MOBA1|https://relay.test|nonce-abc|ff|100")

        assertNotNull(parsed)
        assertFalse(parsed!!.hasAgentKey)
        assertFalse(parsed.isEnrolmentCode)
    }

    @Test
    fun theTextOfAParsedCode_holdsNoSecret() {
        val parsed = fixture.parse_cases.first { it.expect != null }.let { parseMoba2(it.raw)!! }

        assertFalse(parsed.toString().contains(parsed.pairingSecret))
        assertFalse(parsed.toString().contains(parsed.agentKey))
        assertFalse(parsed.toString().contains(parsed.nonce))
    }
}
