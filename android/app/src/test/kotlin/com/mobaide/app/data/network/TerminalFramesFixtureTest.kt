package com.mobaide.app.data.network

import com.mobaide.app.testing.ProtocolFixtures
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import okio.ByteString.Companion.decodeHex
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** The Android arm of `tests/protocol_fixtures/frames/terminal_frames.json`. */
class TerminalFramesFixtureTest {

    @Serializable
    private data class Fixture(val encode: List<EncodeCase>, val decode: List<DecodeCase>)

    @Serializable
    private data class EncodeCase(val name: String, val frame: FrameSpec, val bytes_hex: String)

    @Serializable
    private data class FrameSpec(
        val kind: String,
        val rows: Int? = null,
        val cols: Int? = null,
        val text: String? = null,
    )

    @Serializable
    private data class DecodeCase(val name: String, val bytes_hex: String, val expect: Expectation? = null)

    @Serializable
    private data class Expectation(
        val kind: String,
        val payload_hex: String? = null,
        val status: String? = null,
        val pid: Int? = null,
    )

    private val fixture: Fixture = ProtocolFixtures.load("frames/terminal_frames.json")

    @Test
    fun outboundFrames_encodeToTheGoldenBytes() {
        assertTrue(fixture.encode.isNotEmpty())
        for (case in fixture.encode) {
            val frame = case.frame
            val encoded = when (frame.kind) {
                "resize" -> TerminalProtocol.encodeResize(frame.rows!!, frame.cols!!)
                "input" -> TerminalProtocol.encodeInput(frame.text!!.toByteArray())
                "execute" -> TerminalProtocol.encodeExecute(frame.text!!.toByteArray())
                "submit" -> TerminalProtocol.encodeSubmit(frame.text!!.toByteArray())
                else -> error("${case.name}: unknown frame kind ${frame.kind}")
            }
            assertEquals(case.name, case.bytes_hex, encoded.hex())
        }
    }

    @Test
    fun inboundFrames_decodeToTheGoldenExpectation() {
        assertTrue(fixture.decode.isNotEmpty())
        for (case in fixture.decode) {
            val decoded = TerminalProtocol.decode(case.bytes_hex.decodeHex())
            val expect = case.expect
            when (expect?.kind) {
                null -> assertNull(case.name, decoded)
                "output" ->
                    assertEquals(case.name, TerminalFrame.Output(expect.payload_hex!!.decodeHex().toByteArray()), decoded)
                "state" -> {
                    val expected = buildJsonObject {
                        expect.status?.let { put("status", it) }
                        expect.pid?.let { put("pid", it) }
                    }
                    assertEquals(case.name, expected, Json.parseToJsonElement((decoded as TerminalFrame.State).json))
                }
                "replay_start" -> assertEquals(case.name, TerminalFrame.ReplayMarker, decoded)
                "replay_end" -> assertEquals(case.name, TerminalFrame.ReplayEndMarker, decoded)
                else -> error("${case.name}: unknown expectation kind ${expect.kind}")
            }
        }
    }
}
