package com.mobaide.app.data.network

import app.cash.turbine.test
import com.mobaide.app.data.events.ScanProgressPayload
import io.mockk.every
import io.mockk.mockk
import io.mockk.slot
import io.mockk.verify
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.longOrNull
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Test

/**
 * Unit tests for [AutoScanWsClient] — exercises the frame parser (snapshot /
 * caught_up / event), the null-on-error resilience of [AutoScanWsClient.parseFrame],
 * and the initial config-frame generation (subscribe + resume_from_seq).
 *
 * [WebSocketManager]/[WebSocketConnection] are mocked with MockK; the
 * connection's `events` flow is a real [MutableSharedFlow] that the test
 * emits into to drive the `callbackFlow`.
 */
class AutoScanWsClientTest {

    private fun newFixture(): Fixture {
        val connEvents = MutableSharedFlow<WsEvent>(replay = 0, extraBufferCapacity = 64)
        val conn = mockk<WebSocketConnection>(relaxed = true)
        every { conn.events } returns connEvents
        val wsm = mockk<WebSocketManager>()
        every { wsm.createConnection("ws/autoscan") } returns conn
        return Fixture(AutoScanWsClient(wsm), connEvents, conn)
    }

    private data class Fixture(
        val client: AutoScanWsClient,
        val connEvents: MutableSharedFlow<WsEvent>,
        val conn: WebSocketConnection,
    )

    // ---- Connected frame + config frame generation --------------------------

    @Test
    fun connect_emitsSubscribeAndResumeFromSeq_inConfigFrame() = runTest {
        val (client, connEvents, conn) = newFixture()
        val sent = slot<String>()
        every { conn.send(capture(sent)) } returns true

        client.connect(
            subscribe = listOf("proj-a", "proj-b"),
            resumeFromSeq = mapOf("proj-a" to 42L, "proj-b" to 0L),
        ).test {
            connEvents.emit(WsEvent.Connected)
            assertEquals(AutoScanWsClient.Frame.Connected, awaitItem())
            cancelAndIgnoreRemainingEvents()
        }

        val cfg = Json.parseToJsonElement(sent.captured).jsonObject
        val subs = cfg["subscribe"]?.jsonArray
        assertNotNull(subs)
        assertEquals(2, subs!!.size)
        assertEquals("proj-a", subs[0].jsonPrimitive.content)
        assertEquals("proj-b", subs[1].jsonPrimitive.content)

        val rfs = cfg["resume_from_seq"]!!.jsonObject
        assertEquals(42L, rfs["proj-a"]!!.jsonPrimitive.longOrNull)
        assertEquals(0L, rfs["proj-b"]!!.jsonPrimitive.longOrNull)
    }

    // ---- Replay cursor across reconnects -------------------------------------

    private fun eventFrame(workspace: String, seq: Long): String =
        """{"type":"event","project_name":"$workspace","event":{"seq":$seq,"ts":"t","type":"log",""" +
            """"payload":{"line":"l$seq","level":"info","ansi":false}}}"""

    private fun logEv(seq: Long): String =
        """{"seq":$seq,"ts":"t","type":"log","payload":{"line":"l$seq","level":"info","ansi":false}}"""

    @Test
    fun reconnect_resendsResumeFromSeq_advancedPastEveryEventSeen() = runTest {
        val (client, connEvents, conn) = newFixture()
        val sent = mutableListOf<String>()
        every { conn.send(capture(sent)) } returns true

        client.connect(
            subscribe = listOf("proj-a", "proj-b"),
            resumeFromSeq = mapOf("proj-a" to 3L),
        ).test {
            connEvents.emit(WsEvent.Connected)
            awaitItem()
            connEvents.emit(
                WsEvent.Message("""{"type":"snapshot","data":{"scans":[],"events":{"proj-a":[${logEv(4)}]}}}"""),
            )
            awaitItem()
            connEvents.emit(WsEvent.Message(eventFrame("proj-a", 5)))
            connEvents.emit(WsEvent.Message(eventFrame("proj-b", 2)))
            awaitItem()
            awaitItem()

            // The socket reconnects by itself: the new config frame must carry the advanced cursor.
            connEvents.emit(WsEvent.Disconnected)
            awaitItem()
            connEvents.emit(WsEvent.Connected)
            assertEquals(AutoScanWsClient.Frame.Connected, awaitItem())
            cancelAndIgnoreRemainingEvents()
        }

        assertEquals(2, sent.size)
        val first = Json.parseToJsonElement(sent[0]).jsonObject["resume_from_seq"]!!.jsonObject
        assertEquals(mapOf("proj-a" to 3L), first.mapValues { it.value.jsonPrimitive.longOrNull })
        val second = Json.parseToJsonElement(sent[1]).jsonObject["resume_from_seq"]!!.jsonObject
        assertEquals(
            mapOf("proj-a" to 5L, "proj-b" to 2L),
            second.mapValues { it.value.jsonPrimitive.longOrNull },
        )
    }

    @Test
    fun replayedLiveEvents_atOrBelowTheCursor_areDropped_perWorkspace() = runTest {
        val (client, connEvents, _) = newFixture()

        client.connect(resumeFromSeq = mapOf("proj-a" to 5L)).test {
            connEvents.emit(WsEvent.Connected)
            awaitItem()

            connEvents.emit(WsEvent.Message(eventFrame("proj-a", 4)))
            connEvents.emit(WsEvent.Message(eventFrame("proj-a", 5)))
            connEvents.emit(WsEvent.Message(eventFrame("proj-a", 6)))
            assertEquals(6L, (awaitItem() as AutoScanWsClient.Frame.Event).event.seq)

            // The agent replays its ring after a reconnect: seen seqs must not come back.
            connEvents.emit(WsEvent.Connected)
            awaitItem()
            connEvents.emit(WsEvent.Message(eventFrame("proj-a", 6)))
            // Another workspace has its own cursor.
            connEvents.emit(WsEvent.Message(eventFrame("proj-b", 1)))
            val other = awaitItem() as AutoScanWsClient.Frame.Event
            assertEquals("proj-b", other.event.workspaceName)
            assertEquals(1L, other.event.seq)
            connEvents.emit(WsEvent.Message(eventFrame("proj-a", 7)))
            assertEquals(7L, (awaitItem() as AutoScanWsClient.Frame.Event).event.seq)
            expectNoEvents()
            cancelAndIgnoreRemainingEvents()
        }
    }

    @Test
    fun replayedSnapshot_dropsSeenEvents_keepsScans_andOmitsAFullyReplayedWorkspace() = runTest {
        val (client, connEvents, _) = newFixture()
        val scan = """{"project_name":"proj-a","status":"running","started_at":1.0,"last_activity_at":1.0}"""

        client.connect().test {
            connEvents.emit(WsEvent.Connected)
            awaitItem()
            connEvents.emit(
                WsEvent.Message(
                    """{"type":"snapshot","data":{"scans":[$scan],""" +
                        """"events":{"proj-a":[${logEv(1)},${logEv(2)}],"proj-b":[${logEv(1)}]}}}""",
                ),
            )
            val first = awaitItem() as AutoScanWsClient.Frame.Snapshot
            assertEquals(listOf(1L, 2L), first.events["proj-a"]!!.map { it.seq })

            connEvents.emit(WsEvent.Connected)
            awaitItem()
            connEvents.emit(
                WsEvent.Message(
                    """{"type":"snapshot","data":{"scans":[$scan],""" +
                        """"events":{"proj-a":[${logEv(1)},${logEv(2)},${logEv(3)}],"proj-b":[${logEv(1)}]}}}""",
                ),
            )
            val second = awaitItem() as AutoScanWsClient.Frame.Snapshot
            assertEquals(1, second.scans.size)
            assertEquals(listOf(3L), second.events["proj-a"]!!.map { it.seq })
            assertEquals(setOf("proj-a"), second.events.keys)
            cancelAndIgnoreRemainingEvents()
        }
    }

    // ---- Frame parsing: snapshot --------------------------------------------

    @Test
    fun message_snapshot_parsesScans_andNestedEvents() = runTest {
        val (client, connEvents, _) = newFixture()

        client.connect().test {
            connEvents.emit(WsEvent.Connected)
            awaitItem()  // Frame.Connected

            connEvents.emit(
                WsEvent.Message(
                    """
                    {
                      "type": "snapshot",
                      "data": {
                        "scans": [
                          {
                            "project_name": "proj-a",
                            "status": "running",
                            "started_at": 1712822400.0,
                            "last_activity_at": 1712822460.0
                          }
                        ],
                        "events": {
                          "proj-a": [
                            {
                              "seq": 1,
                              "ts": "2026-04-11T10:00:00Z",
                              "type": "issue",
                              "payload": {
                                "identifier": "ISS-1",
                                "title": "Fix bug",
                                "step": "state_update",
                                "status": "started"
                              }
                            }
                          ]
                        }
                      }
                    }
                    """.trimIndent(),
                ),
            )
            val frame = awaitItem() as AutoScanWsClient.Frame.Snapshot
            assertEquals(1, frame.scans.size)
            assertEquals("proj-a", frame.scans[0].workspace_name)
            assertEquals("running", frame.scans[0].status)

            val projEvents = frame.events["proj-a"]
            assertNotNull(projEvents)
            assertEquals(1, projEvents!!.size)
            val parsed = projEvents[0]
            assertEquals("proj-a", parsed.workspaceName)
            assertEquals(1L, parsed.seq)
            assertEquals("2026-04-11T10:00:00Z", parsed.ts)
            assertEquals("issue", parsed.type)
            val issue = parsed.payload as ScanProgressPayload.Issue
            assertEquals("ISS-1", issue.identifier)
            assertEquals("Fix bug", issue.title)
            assertEquals("state_update", issue.step)
            assertEquals("started", issue.status)

            cancelAndIgnoreRemainingEvents()
        }
    }

    // ---- Frame parsing: event -----------------------------------------------

    @Test
    fun message_event_parsesWorkspaceAndPayload() = runTest {
        val (client, connEvents, _) = newFixture()

        client.connect().test {
            connEvents.emit(WsEvent.Connected)
            awaitItem()

            connEvents.emit(
                WsEvent.Message(
                    """
                    {
                      "type": "event",
                      "project_name": "proj-a",
                      "event": {
                        "seq": 7,
                        "ts": "2026-04-11T11:00:00Z",
                        "type": "worktree",
                        "payload": {
                          "identifier": "ISS-2",
                          "path": "/w/ISS-2"
                        }
                      }
                    }
                    """.trimIndent(),
                ),
            )
            val frame = awaitItem() as AutoScanWsClient.Frame.Event
            assertEquals("proj-a", frame.event.workspaceName)
            assertEquals(7L, frame.event.seq)
            assertEquals("2026-04-11T11:00:00Z", frame.event.ts)
            assertEquals("worktree", frame.event.type)
            val wt = frame.event.payload as ScanProgressPayload.Worktree
            assertEquals("ISS-2", wt.identifier)
            assertEquals("/w/ISS-2", wt.path)
            cancelAndIgnoreRemainingEvents()
        }
    }

    // ---- Malformed / unknown frames -----------------------------------------

    @Test
    fun message_malformedJson_returnsNull_andDoesNotCrashStream() = runTest {
        val (client, connEvents, _) = newFixture()

        client.connect().test {
            connEvents.emit(WsEvent.Connected)
            awaitItem()

            connEvents.emit(WsEvent.Message("not-json {"))
            expectNoEvents()

            // Still processing afterwards.
            connEvents.emit(WsEvent.Message("""{"type":"caught_up"}"""))
            assertEquals(AutoScanWsClient.Frame.CaughtUp, awaitItem())
            cancelAndIgnoreRemainingEvents()
        }
    }

    // ---- Disconnected / Error -----------------------------------------------

    @Test
    fun wsError_emitsDisconnectedFrame_withThrowable() = runTest {
        val (client, connEvents, _) = newFixture()
        val boom = RuntimeException("kaboom")

        client.connect().test {
            connEvents.emit(WsEvent.Connected)
            awaitItem()

            connEvents.emit(WsEvent.Error(boom))
            val frame = awaitItem() as AutoScanWsClient.Frame.Disconnected
            assertEquals(boom, frame.cause)
            cancelAndIgnoreRemainingEvents()
        }
    }

    // ---- Teardown -----------------------------------------------------------

    @Test
    fun flowCancellation_disconnectsUnderlyingConnection() = runTest {
        val (client, connEvents, conn) = newFixture()

        client.connect().test {
            connEvents.emit(WsEvent.Connected)
            awaitItem()
            cancelAndIgnoreRemainingEvents()
        }

        // awaitClose { conn.disconnect() } fires on flow cancellation.
        verify(exactly = 1) { conn.disconnect() }
    }
}
