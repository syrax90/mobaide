package com.mobaide.app.testing

import com.mobaide.app.data.chat.CardActionFixtureTest
import com.mobaide.app.data.chat.ChatFramesFixtureTest
import com.mobaide.app.data.network.AutoScanFramesFixtureTest
import com.mobaide.app.data.network.RelayMappingFixtureTest
import com.mobaide.app.data.network.TerminalFramesFixtureTest
import com.mobaide.app.data.network.dto.DtoFixtureRegistry
import com.mobaide.app.data.network.dto.DtoFixtureRoundTripTest
import com.mobaide.app.data.securechannel.ApprovalTicketVectorTest
import com.mobaide.app.data.securechannel.DeviceLinkVectorTest
import com.mobaide.app.data.securechannel.SecureChannelVectorTest
import com.mobaide.app.data.voice.Pcm16GoldenTest
import com.mobaide.app.ui.agents.QrPayloadFixtureTest
import com.mobaide.app.ui.agents.QrPayloadV2FixtureTest
import com.mobaide.app.ui.autoscan.AnsiSgrFixtureTest
import com.mobaide.app.ui.terminal.KeyChordFixtureTest

/**
 * Which golden fixtures the Android unit tests assert, and why the rest are
 * not asserted. [ProtocolFixtureCoverageTest] fails for a fixture file that
 * this object does not classify.
 */
internal object ProtocolFixtureCoverage {

    /**
     * Fixture path to the test class that reads it. A key that ends in `/`
     * claims every file below that directory. A file of the `dto/` tree needs
     * no entry: [DtoFixtureRegistry] claims it for [DtoFixtureRoundTripTest].
     */
    val covered: Map<String, String> = mapOf(
        "ansi/ansi_sgr.json" to AnsiSgrFixtureTest::class.java.name,
        "cards/actions.json" to CardActionFixtureTest::class.java.name,
        "frames/autoscan_frames.json" to AutoScanFramesFixtureTest::class.java.name,
        "frames/chat_frames.json" to ChatFramesFixtureTest::class.java.name,
        "frames/terminal_frames.json" to TerminalFramesFixtureTest::class.java.name,
        "keys/key_chords.json" to KeyChordFixtureTest::class.java.name,
        "pairing/qr_payload.json" to QrPayloadFixtureTest::class.java.name,
        "pairing/qr_payload_v2.json" to QrPayloadV2FixtureTest::class.java.name,
        "relay/relay_mapping.json" to RelayMappingFixtureTest::class.java.name,
        "voice/pcm16_chunks.json" to Pcm16GoldenTest::class.java.name,
        "secure_channel/approval_ticket.json" to ApprovalTicketVectorTest::class.java.name,
        "secure_channel/device_link.json" to DeviceLinkVectorTest::class.java.name,
        "secure_channel/handshake.json" to SecureChannelVectorTest::class.java.name,
        "secure_channel/low_order_keys.json" to SecureChannelVectorTest::class.java.name,
        "secure_channel/noise_ik_public.json" to SecureChannelVectorTest::class.java.name,
        "secure_channel/records.json" to SecureChannelVectorTest::class.java.name,
    )

    /** Fixture path to the reason no Android test reads it. */
    val deferred: Map<String, String> = mapOf(
        "dto/agent/TokenRequest.json" to
            "Password sign-in to an agent: the app pairs through the relay and has no class for this body.",
        "dto/agent/TokenResponse.json" to
            "The app reads this body only in a private class of SessionManager, which no test can reach.",
        "dto/central/RegisterPushTokenRequest.json" to
            "Push-token registration for APNs: the app registers no push token and has no class for this body.",
    )

    /** Every claim on [path]; a classified file has exactly one. */
    fun claimsOn(path: String): List<String> = buildList {
        if (path.startsWith("dto/") && path.substringAfterLast('/').removeSuffix(".json") in DtoFixtureRegistry.types) {
            add(DtoFixtureRoundTripTest::class.java.name)
        }
        covered.forEach { (key, test) ->
            if (key == path || (key.endsWith("/") && path.startsWith(key))) add(test)
        }
        deferred[path]?.let { add("deferred: $it") }
    }
}
