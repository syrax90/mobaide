package com.mobaide.app.ui.agents

import com.mobaide.app.testing.ProtocolFixtures
import kotlinx.serialization.Serializable
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The Android arm of `tests/protocol_fixtures/pairing/qr_payload.json`. Only
 * `parse_cases` apply: the app scans a payload and never encodes one or
 * builds a pairing link.
 */
class QrPayloadFixtureTest {

    @Serializable
    private data class Fixture(val parse_cases: List<ParseCase>)

    @Serializable
    private data class ParseCase(val name: String, val raw: String, val expect: Expectation? = null)

    @Serializable
    private data class Expectation(
        val version: String,
        val relay_url: String,
        val nonce: String,
        val trust_key_fp: String,
        val exp_unix: Long,
    )

    @Test
    fun parseTable_acceptsAndRejectsLikeEveryOtherPlatform() {
        val fixture: Fixture = ProtocolFixtures.load("pairing/qr_payload.json")
        assertTrue(fixture.parse_cases.isNotEmpty())
        for (case in fixture.parse_cases) {
            val expected = case.expect?.let {
                ParsedQrPairingPayload(
                    version = it.version,
                    relayUrl = it.relay_url,
                    nonce = it.nonce,
                    trustKeyFp = it.trust_key_fp,
                    expUnix = it.exp_unix,
                )
            }
            assertEquals(case.name, expected, parseMoba1(case.raw))
        }
    }
}
