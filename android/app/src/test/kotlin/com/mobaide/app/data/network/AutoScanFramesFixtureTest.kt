package com.mobaide.app.data.network

import com.mobaide.app.data.events.ScanProgressPayload
import com.mobaide.app.testing.ProtocolFixtures
import io.mockk.mockk
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The Android arm of `tests/protocol_fixtures/frames/autoscan_frames.json`,
 * decoded one case at a time through [AutoScanWsClient.decodeFrame], so the
 * stream's replay cursor does not drop a case whose seq an earlier case used.
 */
class AutoScanFramesFixtureTest {

    @Serializable
    private data class Fixture(val cases: List<Case>)

    @Serializable
    private data class Case(val name: String, val wire: JsonObject, val expect: Expectation)

    @Serializable
    private data class Expectation(
        val kind: String,
        val project_name: String? = null,
        val seq: Long? = null,
        val payload_type: String? = null,
        val scan_count: Int? = null,
        val event_count: Int? = null,
    )

    private fun payloadType(payload: ScanProgressPayload): String = when (payload) {
        is ScanProgressPayload.Phase -> "phase"
        is ScanProgressPayload.Issue -> "issue"
        is ScanProgressPayload.Worktree -> "worktree"
        is ScanProgressPayload.Session -> "session"
        is ScanProgressPayload.Log -> "log"
        is ScanProgressPayload.Unknown -> "unknown"
    }

    @Test
    fun everyFrame_decodesToTheGoldenExpectation() {
        val fixture: Fixture = ProtocolFixtures.load("frames/autoscan_frames.json")
        assertTrue(fixture.cases.isNotEmpty())
        val client = AutoScanWsClient(mockk<WebSocketManager>())

        for (case in fixture.cases) {
            val expect = case.expect
            when (val frame = client.decodeFrame(case.wire.toString())) {
                null -> assertEquals(case.name, "null", expect.kind)
                is AutoScanWsClient.Frame.CaughtUp -> assertEquals(case.name, "caught_up", expect.kind)
                is AutoScanWsClient.Frame.Event -> {
                    assertEquals(case.name, "event", expect.kind)
                    assertEquals(case.name, expect.project_name, frame.event.workspaceName)
                    assertEquals(case.name, expect.seq, frame.event.seq)
                    assertEquals(case.name, expect.payload_type, payloadType(frame.event.payload))
                }
                is AutoScanWsClient.Frame.Snapshot -> {
                    assertEquals(case.name, "snapshot", expect.kind)
                    assertEquals(case.name, expect.scan_count, frame.scans.size)
                    assertEquals(case.name, expect.event_count, frame.events.values.sumOf { it.size })
                }
                else -> error("${case.name}: unexpected frame $frame")
            }
        }
    }
}
