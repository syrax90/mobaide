package com.mobaide.app.data.network

import app.cash.turbine.test
import com.mobaide.app.data.events.ScanProgressPayload
import com.mobaide.app.testing.ProtocolFixtures
import io.mockk.every
import io.mockk.mockk
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The Android arm of `tests/protocol_fixtures/frames/autoscan_frames.json`,
 * driven through [AutoScanWsClient.connect] because the frame parser is private.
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
    fun everyFrame_decodesToTheGoldenExpectation() = runTest {
        val fixture: Fixture = ProtocolFixtures.load("frames/autoscan_frames.json")
        assertTrue(fixture.cases.isNotEmpty())
        val socketEvents = MutableSharedFlow<WsEvent>(replay = 0, extraBufferCapacity = 64)
        val connection = mockk<WebSocketConnection>(relaxed = true)
        every { connection.events } returns socketEvents
        val manager = mockk<WebSocketManager>()
        every { manager.createConnection("ws/autoscan") } returns connection

        AutoScanWsClient(manager).connect().test {
            socketEvents.emit(WsEvent.Connected)
            assertEquals(AutoScanWsClient.Frame.Connected, awaitItem())

            for (case in fixture.cases) {
                // A dropped frame emits nothing, so each case is followed by a
                // frame that always decodes: what arrives first tells the two apart.
                socketEvents.emit(WsEvent.Message(case.wire.toString()))
                socketEvents.emit(WsEvent.Message("""{"type":"caught_up"}"""))
                val expect = case.expect
                if (expect.kind != "null") {
                    when (val frame = awaitItem()) {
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
                assertEquals(case.name, AutoScanWsClient.Frame.CaughtUp, awaitItem())
            }
            cancelAndIgnoreRemainingEvents()
        }
    }
}
