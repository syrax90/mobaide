package com.mobaide.app.data.events

import com.mobaide.app.data.analytics.AgentPairedConversion
import com.mobaide.app.data.auth.SessionManager
import com.mobaide.app.data.auth.UserIdentityStore
import com.mobaide.app.data.network.WebSocketConnection
import com.mobaide.app.data.network.WebSocketManager
import com.mobaide.app.data.network.WsEvent
import com.mobaide.app.data.network.dto.SessionKind
import com.mobaide.app.data.network.dto.SessionModeOrderDto
import com.mobaide.app.data.network.dto.TemplateDto
import com.mobaide.app.data.repository.AgentRepository
import com.mobaide.app.data.repository.CloudVoiceRepository
import com.mobaide.app.data.repository.CustomAgentTypesRepository
import com.mobaide.app.data.repository.ShortcutsRepository
import com.mobaide.app.data.repository.TemplatesRepository
import com.mobaide.app.notifications.AttentionNotifier
import io.mockk.Runs
import io.mockk.coEvery
import io.mockk.coVerify
import io.mockk.every
import io.mockk.just
import io.mockk.mockk
import io.mockk.verify
import io.mockk.verifyOrder
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.async
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.take
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * Unit tests for [UserEventBus] — the user-scoped sister of [AgentEventBus].
 *
 * Focuses on behavior unique to the user-events path:
 *   - `agent.status_changed` envelopes are forwarded to
 *     [AgentRepository.updateAgentOnline] with the correct args.
 *   - `template.created` / `template.updated` envelopes are forwarded to
 *     [TemplatesRepository.applyUpserted] with the parsed [TemplateDto].
 *   - `template.deleted` envelopes are forwarded to
 *     [TemplatesRepository.applyDeleted] with just the id.
 *   - `shortcut.created` / `shortcut.updated` / `shortcut.deleted` envelopes
 *     are forwarded to [ShortcutsRepository] the same way.
 *   - Malformed envelopes / unknown types / wrong-typed payloads are
 *     silently dropped and do not crash the collector.
 *   - `WsEvent.Connected` triggers `refreshAgents()`, `refreshTemplates()`,
 *     and `refreshShortcuts()` (reconnect resync).

 *
 * The connection state machine and auth-lifecycle wiring are already
 * covered structurally by [AgentEventBusTest]; they are not re-tested here.
 *
 * The bus's event collector runs on `Dispatchers.Default`, so verification
 * is performed with MockK's `verify(timeout = ...)` — the same pattern
 * used by the project's existing `TerminalViewModelResizeTest` — which
 * polls on real wall time rather than the `runTest { }` virtual clock.
 * A 2000 ms budget is effectively instant on CI and keeps the tests
 * deterministic on slow machines.
 */
class UserEventBusTest {

    // ---- Fixture ------------------------------------------------------------

    // New collaborators are appended LAST: tests positionally destructure
    // prefixes of this fixture, so inserting in the middle would silently
    // shift every existing destructuring.
    private data class Fixture(
        val bus: UserEventBus,
        val connEvents: MutableSharedFlow<WsEvent>,
        val conn: WebSocketConnection,
        val wsm: WebSocketManager,
        val agentRepository: AgentRepository,
        val templatesRepository: TemplatesRepository,
        val shortcutsRepository: ShortcutsRepository,
        val customAgentTypesRepository: CustomAgentTypesRepository,
        val authStateFlow: MutableStateFlow<SessionManager.AuthState>,
        val agentPairedConversion: AgentPairedConversion,
        val cloudVoiceRepository: CloudVoiceRepository,
        val attentionNotifier: AttentionNotifier,
    )

    private fun newBus(initiallyLoggedIn: Boolean = true): Fixture {
        val connEvents = MutableSharedFlow<WsEvent>(replay = 0, extraBufferCapacity = 64)
        val conn = mockk<WebSocketConnection>(relaxed = true)
        every { conn.events } returns connEvents

        val wsm = mockk<WebSocketManager>()
        every { wsm.createUserConnection("ws/user-events") } returns conn

        val sessionManager = mockk<SessionManager>(relaxed = true)
        val initial: SessionManager.AuthState =
            if (initiallyLoggedIn) SessionManager.AuthState.FullyConnected
            else SessionManager.AuthState.Unauthenticated
        val authStateFlow = MutableStateFlow<SessionManager.AuthState>(initial)
        every { sessionManager.authState } returns authStateFlow

        val userIdentityStore = mockk<UserIdentityStore>()
        every { userIdentityStore.isUserLoggedIn() } returns initiallyLoggedIn

        val agentRepository = mockk<AgentRepository>()
        every { agentRepository.updateAgentOnline(any(), any()) } just Runs
        coEvery { agentRepository.refreshAgents() } just Runs

        val templatesRepository = mockk<TemplatesRepository>()
        every { templatesRepository.applyUpserted(any()) } just Runs
        every { templatesRepository.applyDeleted(any()) } just Runs
        coEvery { templatesRepository.refreshTemplates() } just Runs

        val shortcutsRepository = mockk<ShortcutsRepository>()
        every { shortcutsRepository.applyUpserted(any()) } just Runs
        every { shortcutsRepository.applyDeleted(any()) } just Runs
        every { shortcutsRepository.purgeKind(any()) } just Runs
        every { shortcutsRepository.clear() } just Runs
        coEvery { shortcutsRepository.refreshShortcuts() } just Runs
        every { templatesRepository.clear() } just Runs

        val customAgentTypesRepository = mockk<CustomAgentTypesRepository>()
        every { customAgentTypesRepository.applyUpserted(any()) } just Runs
        every { customAgentTypesRepository.applyDeleted(any()) } just Runs
        every { customAgentTypesRepository.clear() } just Runs
        coEvery { customAgentTypesRepository.refreshTypes() } just Runs

        val agentPairedConversion = mockk<AgentPairedConversion>()
        coEvery { agentPairedConversion.onFirstAgentPairedEvent() } just Runs
        coEvery { agentPairedConversion.reconcile() } just Runs

        val cloudVoiceRepository = mockk<CloudVoiceRepository>(relaxed = true)

        val attentionNotifier = mockk<AttentionNotifier>(relaxed = true)

        val bus = UserEventBus(
            wsm, sessionManager, userIdentityStore,
            agentRepository, templatesRepository, shortcutsRepository,
            customAgentTypesRepository, agentPairedConversion,
            cloudVoiceRepository, attentionNotifier,
        )
        return Fixture(
            bus, connEvents, conn, wsm,
            agentRepository, templatesRepository, shortcutsRepository,
            customAgentTypesRepository, authStateFlow, agentPairedConversion,
            cloudVoiceRepository, attentionNotifier,
        )
    }

    /** Emit a WS event from a real coroutine context.
     *
     *  The bus's collector runs on `Dispatchers.Default`; if we tried to
     *  `emit()` from the `runTest { }` virtual-time scope the SharedFlow's
     *  suspension would never be dispatched to the real dispatcher. Using
     *  `runBlocking` here hops onto the real scheduler so the collector
     *  actually sees the emission. */
    private fun emit(events: MutableSharedFlow<WsEvent>, ev: WsEvent) {
        runBlocking { events.emit(ev) }
    }

    /** Wait until the bus has actually subscribed to the events flow.
     *
     *  `MutableSharedFlow(replay = 0)` silently drops emissions that happen
     *  before any subscriber has registered. `bus.start()` launches the
     *  subscribing coroutine on `Dispatchers.Default` asynchronously, so
     *  `emit()` immediately after `start()` races against the subscription.
     *  Polling `subscriptionCount` on wall time removes that race
     *  deterministically. */
    private fun awaitSubscribed(events: MutableSharedFlow<WsEvent>) = runBlocking {
        val deadline = System.currentTimeMillis() + 2000
        while (events.subscriptionCount.value == 0 &&
            System.currentTimeMillis() < deadline
        ) {
            kotlinx.coroutines.delay(10)
        }
        check(events.subscriptionCount.value > 0) {
            "UserEventBus did not subscribe within 2s"
        }
    }

    /** Wait until the auth collector has subscribed: it applies drop(1), so an
     *  earlier flip would become the dropped first value. */
    private fun awaitAuthCollector(fx: Fixture) = runBlocking {
        val deadline = System.currentTimeMillis() + 2000
        while (fx.authStateFlow.subscriptionCount.value == 0 &&
            System.currentTimeMillis() < deadline
        ) {
            kotlinx.coroutines.delay(10)
        }
        check(fx.authStateFlow.subscriptionCount.value > 0) {
            "UserEventBus did not subscribe to authState within 2s"
        }
    }

    // ---- parse(): agent.status_changed -> updateAgentOnline -----------------

    @Test
    fun message_agentStatusChangedOnline_callsUpdateAgentOnline_withTrue() = runTest {
        val (bus, connEvents, _, _, repo, _) = newBus()
        bus.start()
        awaitSubscribed(connEvents)

        emit(
            connEvents,
            WsEvent.Message(
                """
                {
                  "type": "agent.status_changed",
                  "payload": {"agent_id":"a-42","online":true}
                }
                """.trimIndent(),
            ),
        )

        verify(timeout = 2000, exactly = 1) { repo.updateAgentOnline("a-42", true) }

        bus.stop()
    }

    @Test
    fun message_multipleAgentStatusChanges_areAllForwardedInOrder() = runTest {
        val (bus, connEvents, _, _, repo, _) = newBus()
        bus.start()
        awaitSubscribed(connEvents)

        emit(
            connEvents,
            WsEvent.Message(
                """{"type":"agent.status_changed","payload":{"agent_id":"a-1","online":true}}""",
            ),
        )
        emit(
            connEvents,
            WsEvent.Message(
                """{"type":"agent.status_changed","payload":{"agent_id":"a-2","online":false}}""",
            ),
        )
        emit(
            connEvents,
            WsEvent.Message(
                """{"type":"agent.status_changed","payload":{"agent_id":"a-1","online":false}}""",
            ),
        )

        verify(timeout = 2000, exactly = 1) { repo.updateAgentOnline("a-1", true) }
        verify(timeout = 2000, exactly = 1) { repo.updateAgentOnline("a-2", false) }
        verify(timeout = 2000, exactly = 1) { repo.updateAgentOnline("a-1", false) }

        bus.stop()
    }

    @Test
    fun message_agentStatusChangedWithProtocolVersion_forwardsTheVersion() = runTest {
        val (bus, connEvents, _, _, repo, _) = newBus()
        every { repo.updateAgentOnline(any(), any(), any()) } just Runs
        bus.start()
        awaitSubscribed(connEvents)

        emit(
            connEvents,
            WsEvent.Message(
                """{"type":"agent.status_changed","payload":{"agent_id":"a-42","online":true,"agent_protocol_version":8}}""",
            ),
        )

        verify(timeout = 2000, exactly = 1) { repo.updateAgentOnline("a-42", true, 8) }

        bus.stop()
    }

    // ---- parse(): malformed payloads are dropped silently -------------------

    @Test
    fun message_malformedEnvelopeJson_isSilentlySkipped_noRepoCall() = runTest {
        val (bus, connEvents, _, _, repo, _) = newBus()
        bus.start()
        awaitSubscribed(connEvents)

        emit(connEvents, WsEvent.Message("this is not json at all {{{"))

        // A subsequent well-formed envelope must still be processed —
        // proves the bus didn't crash or stop consuming. Using the
        // positive verification as the synchronization point (waits for
        // the collector to actually process the follow-up message)
        // guarantees that by the time we assert the negative path above,
        // the malformed message has been fully handled.
        emit(
            connEvents,
            WsEvent.Message(
                """{"type":"agent.status_changed","payload":{"agent_id":"a-1","online":true}}""",
            ),
        )
        verify(timeout = 2000, exactly = 1) { repo.updateAgentOnline("a-1", true) }

        // The malformed message must NOT have produced any other call.
        verify(exactly = 0) { repo.updateAgentOnline(neq("a-1"), any()) }

        bus.stop()
    }

    @Test
    fun message_agentStatusChangedPayloadWrongTypes_isSilentlySkipped() = runTest {
        // `online` as a string, not a bool — deserialization must fail
        // and the bus must remain alive for the next message.
        val (bus, connEvents, _, _, repo, _) = newBus()
        bus.start()
        awaitSubscribed(connEvents)

        emit(
            connEvents,
            WsEvent.Message(
                """{"type":"agent.status_changed","payload":{"agent_id":"a-1","online":"yes"}}""",
            ),
        )

        emit(
            connEvents,
            WsEvent.Message(
                """{"type":"agent.status_changed","payload":{"agent_id":"sync","online":true}}""",
            ),
        )
        verify(timeout = 2000, exactly = 1) { repo.updateAgentOnline("sync", true) }
        verify(exactly = 1) { repo.updateAgentOnline(any(), any()) }

        bus.stop()
    }

    // ---- parse(): unknown event types are ignored ---------------------------

    @Test
    fun message_unknownEventType_isIgnored_noRepoCall() = runTest {
        // Forward-compatibility: any type other than agent.status_changed
        // must fall through the `else -> Unit` branch.
        val (bus, connEvents, _, _, repo, _) = newBus()
        bus.start()
        awaitSubscribed(connEvents)

        emit(
            connEvents,
            WsEvent.Message(
                """{"type":"some.future.event","payload":{"whatever":1}}""",
            ),
        )
        emit(
            connEvents,
            WsEvent.Message(
                """{"type":"sessions.changed","payload":{"sessions":[]}}""",
            ),
        )

        // Synchronize on a valid message, then assert nothing else fired.
        emit(
            connEvents,
            WsEvent.Message(
                """{"type":"agent.status_changed","payload":{"agent_id":"sync","online":true}}""",
            ),
        )
        verify(timeout = 2000, exactly = 1) { repo.updateAgentOnline("sync", true) }
        verify(exactly = 1) { repo.updateAgentOnline(any(), any()) }

        bus.stop()
    }

    // ---- parse(): account.first_agent_paired -> conversion ------------------

    @Test
    fun message_firstAgentPaired_callsConversion() = runTest {
        val f = newBus()
        f.bus.start()
        awaitSubscribed(f.connEvents)

        emit(
            f.connEvents,
            WsEvent.Message(
                """{"type":"account.first_agent_paired","payload":{"agent_id":"a1b2c3d4e5f6"}}""",
            ),
        )

        coVerify(timeout = 2000, exactly = 1) { f.agentPairedConversion.onFirstAgentPairedEvent() }

        f.bus.stop()
    }

    @Test
    fun message_firstAgentPaired_conversionFailure_doesNotBreakTheCollector() = runTest {
        val f = newBus()
        coEvery { f.agentPairedConversion.onFirstAgentPairedEvent() } throws RuntimeException("boom")
        f.bus.start()
        awaitSubscribed(f.connEvents)

        emit(
            f.connEvents,
            WsEvent.Message(
                """{"type":"account.first_agent_paired","payload":{"agent_id":"a1b2c3d4e5f6"}}""",
            ),
        )
        emit(
            f.connEvents,
            WsEvent.Message(
                """{"type":"agent.status_changed","payload":{"agent_id":"sync","online":true}}""",
            ),
        )

        verify(timeout = 2000, exactly = 1) { f.agentRepository.updateAgentOnline("sync", true) }

        f.bus.stop()
    }

    @Test
    fun connected_event_triggersConversionReconcile() = runTest {
        val f = newBus()
        f.bus.start()
        awaitSubscribed(f.connEvents)

        emit(f.connEvents, WsEvent.Connected)

        coVerify(timeout = 2000, exactly = 1) { f.agentPairedConversion.reconcile() }

        f.bus.stop()
    }

    @Test
    fun connected_reconcileFailure_doesNotBreakTheHandler() = runTest {
        val f = newBus()
        coEvery { f.agentPairedConversion.reconcile() } throws RuntimeException("boom")
        f.bus.start()
        awaitSubscribed(f.connEvents)

        emit(f.connEvents, WsEvent.Connected)
        emit(
            f.connEvents,
            WsEvent.Message(
                """{"type":"agent.status_changed","payload":{"agent_id":"sync","online":true}}""",
            ),
        )

        verify(timeout = 2000, exactly = 1) { f.agentRepository.updateAgentOnline("sync", true) }
        assertEquals(UserEventBus.ConnState.Connected, f.bus.connection.value)

        f.bus.stop()
    }

    // ---- Non-Message WsEvents: Connected refreshes -------------------------

    @Test
    fun connected_event_triggersRefreshAgents() = runTest {
        // On every WS reconnect, the bus must call refreshAgents() to
        // reconcile any transitions that happened while disconnected.
        val (bus, connEvents, _, _, repo, _) = newBus()
        bus.start()
        awaitSubscribed(connEvents)

        emit(connEvents, WsEvent.Connected)

        coVerify(timeout = 2000, exactly = 1) { repo.refreshAgents() }

        bus.stop()
    }

    @Test
    fun connected_event_alsoTriggersRefreshTemplates() = runTest {
        // On WS reconnect the bus must reconcile templates as well as
        // agents — otherwise template.* events that fired while offline
        // would be lost.
        val (bus, connEvents, _, _, _, templates) = newBus()
        bus.start()
        awaitSubscribed(connEvents)

        emit(connEvents, WsEvent.Connected)

        coVerify(timeout = 2000, exactly = 1) { templates.refreshTemplates() }

        bus.stop()
    }

    // ---- parse(): template.* envelopes -> TemplatesRepository --------------

    private fun templateJson(
        id: String = "t-1",
        name: String = "tpl",
        body: String = "body",
        favorite: Boolean = false,
        version: Int = 1,
    ): String =
        """
        {
          "template_id": "$id",
          "name": "$name",
          "body": "$body",
          "is_favorite": $favorite,
          "last_used_at": null,
          "created_at": "2026-04-30T12:00:00Z",
          "updated_at": "2026-04-30T12:00:00Z",
          "version": $version
        }
        """.trimIndent()

    @Test
    fun message_templateCreated_callsApplyUpserted_withParsedDto() = runTest {
        val (bus, connEvents, _, _, _, templates) = newBus()
        bus.start()
        awaitSubscribed(connEvents)

        emit(
            connEvents,
            WsEvent.Message(
                """{"type":"template.created","payload":${templateJson(id = "t-42", name = "explain")}}""",
            ),
        )

        // Using the equals-based matcher rather than a CapturingSlot keeps
        // the verify path consistent with the existing
        // `message_agentStatusChangedOnline_callsUpdateAgentOnline_withTrue`
        // pattern in this file. TemplateDto is a data class so structural
        // equality on the parsed payload is deterministic.
        verify(timeout = 2000, exactly = 1) {
            templates.applyUpserted(
                match {
                    it.template_id == "t-42" &&
                        it.name == "explain" &&
                        it.body == "body"
                },
            )
        }
        verify(exactly = 1) { templates.applyUpserted(any()) }

        bus.stop()
    }

    @Test
    fun message_templateUpdated_callsApplyUpserted_withParsedDto() = runTest {
        val (bus, connEvents, _, _, _, templates) = newBus()
        bus.start()
        awaitSubscribed(connEvents)

        emit(
            connEvents,
            WsEvent.Message(
                """{"type":"template.updated","payload":${templateJson(id = "t-9", favorite = true, version = 7)}}""",
            ),
        )

        verify(timeout = 2000, exactly = 1) {
            templates.applyUpserted(
                match {
                    it.template_id == "t-9" &&
                        it.is_favorite &&
                        it.version == 7
                },
            )
        }

        bus.stop()
    }

    @Test
    fun message_templateDeleted_callsApplyDeleted_withTemplateId() = runTest {
        val (bus, connEvents, _, _, _, templates) = newBus()
        bus.start()
        awaitSubscribed(connEvents)

        emit(
            connEvents,
            WsEvent.Message(
                """
                {
                  "type": "template.deleted",
                  "payload": {
                    "template_id": "t-doomed",
                    "version": 5,
                    "updated_at": "2026-04-30T13:00:00Z"
                  }
                }
                """.trimIndent(),
            ),
        )

        verify(timeout = 2000, exactly = 1) { templates.applyDeleted("t-doomed") }
        // applyUpserted must NOT fire for the delete envelope.
        verify(exactly = 0) { templates.applyUpserted(any()) }

        bus.stop()
    }

    @Test
    fun message_templateCreatedMalformedPayload_isSilentlySkipped() = runTest {
        // Wrong-typed inner payload (`is_favorite` as a string) — the inner
        // decode must fail and the bus must remain alive for the next
        // message. Mirrors the agent.status_changed wrong-type test above.
        val (bus, connEvents, _, _, agentRepo, templates) = newBus()
        bus.start()
        awaitSubscribed(connEvents)

        emit(
            connEvents,
            WsEvent.Message(
                """
                {
                  "type": "template.created",
                  "payload": {
                    "template_id": "t-1",
                    "name": "x",
                    "body": "y",
                    "is_favorite": "not-a-bool",
                    "created_at": "2026-04-30T12:00:00Z",
                    "updated_at": "2026-04-30T12:00:00Z",
                    "version": 1
                  }
                }
                """.trimIndent(),
            ),
        )

        // Synchronize on a valid follow-up agent.status_changed message —
        // by the time it's processed the malformed template payload has
        // also been observed by the collector. Then assert no template
        // method was called.
        emit(
            connEvents,
            WsEvent.Message(
                """{"type":"agent.status_changed","payload":{"agent_id":"sync","online":true}}""",
            ),
        )
        verify(timeout = 2000, exactly = 1) { agentRepo.updateAgentOnline("sync", true) }
        verify(exactly = 0) { templates.applyUpserted(any()) }
        verify(exactly = 0) { templates.applyDeleted(any()) }

        bus.stop()
    }

    private fun shortcutJson(
        id: String = "s-1",
        kind: String = "claude",
        chordToken: String = "ctrl+x",
        name: String? = null,
        position: Int = 0,
        version: Int = 1,
    ): String =
        """
        {
          "shortcut_id": "$id",
          "kind": "$kind",
          "chord_token": "$chordToken",
          "name": ${if (name != null) "\"$name\"" else "null"},
          "position": $position,
          "created_at": "2026-07-20T12:00:00Z",
          "updated_at": "2026-07-20T12:00:00Z",
          "version": $version
        }
        """.trimIndent()

    @Test
    fun connected_event_alsoTriggersRefreshShortcuts() = runTest {
        // On WS reconnect the bus must reconcile saved shortcuts as well —
        // otherwise shortcut.* events that fired while offline would be lost.
        val (bus, connEvents, _, _, _, _, shortcuts) = newBus()
        bus.start()
        awaitSubscribed(connEvents)

        emit(connEvents, WsEvent.Connected)

        coVerify(timeout = 2000, exactly = 1) { shortcuts.refreshShortcuts() }

        bus.stop()
    }

    @Test
    fun message_shortcutCreated_callsApplyUpserted_withParsedDto() = runTest {
        val (bus, connEvents, _, _, _, _, shortcuts) = newBus()
        bus.start()
        awaitSubscribed(connEvents)

        emit(
            connEvents,
            WsEvent.Message(
                """{"type":"shortcut.created","payload":${shortcutJson(id = "s-42", kind = "codex", chordToken = "ctrl+k", name = "Klear")}}""",
            ),
        )

        verify(timeout = 2000, exactly = 1) {
            shortcuts.applyUpserted(
                match {
                    it.shortcut_id == "s-42" &&
                        it.kind == "codex" &&
                        it.chord_token == "ctrl+k" &&
                        it.name == "Klear"
                },
            )
        }
        verify(exactly = 1) { shortcuts.applyUpserted(any()) }

        bus.stop()
    }

    @Test
    fun message_shortcutUpdated_callsApplyUpserted_withParsedDto() = runTest {
        val (bus, connEvents, _, _, _, _, shortcuts) = newBus()
        bus.start()
        awaitSubscribed(connEvents)

        emit(
            connEvents,
            WsEvent.Message(
                """{"type":"shortcut.updated","payload":${shortcutJson(id = "s-9", name = null, version = 7)}}""",
            ),
        )

        verify(timeout = 2000, exactly = 1) {
            shortcuts.applyUpserted(
                match {
                    it.shortcut_id == "s-9" &&
                        it.name == null &&
                        it.version == 7
                },
            )
        }

        bus.stop()
    }

    @Test
    fun message_shortcutDeleted_callsApplyDeleted_withShortcutId() = runTest {
        val (bus, connEvents, _, _, _, _, shortcuts) = newBus()
        bus.start()
        awaitSubscribed(connEvents)

        emit(
            connEvents,
            WsEvent.Message(
                """
                {
                  "type": "shortcut.deleted",
                  "payload": {
                    "shortcut_id": "s-doomed",
                    "version": 5,
                    "updated_at": "2026-07-20T13:00:00Z"
                  }
                }
                """.trimIndent(),
            ),
        )

        verify(timeout = 2000, exactly = 1) { shortcuts.applyDeleted("s-doomed") }
        // applyUpserted must NOT fire for the delete envelope.
        verify(exactly = 0) { shortcuts.applyUpserted(any()) }

        bus.stop()
    }

    // ---- parse(): custom_type.* envelopes -> CustomAgentTypesRepository -----

    private fun customTypeJson(
        id: String = "ab12cd34ef56",
        name: String = "Aider",
        command: String = "aider --model sonnet",
    ): String =
        """
        {
          "id": "$id",
          "name": "$name",
          "command": "$command",
          "created_at": "2026-07-28T12:00:00Z",
          "updated_at": "2026-07-28T12:00:00Z"
        }
        """.trimIndent()

    @Test
    fun connected_event_alsoTriggersRefreshTypes() = runTest {
        // On WS reconnect the bus must reconcile custom agent types as well —
        // otherwise custom_type.* events that fired while offline would be lost.
        val (bus, connEvents, _, _, _, _, _, customTypes) = newBus()
        bus.start()
        awaitSubscribed(connEvents)

        emit(connEvents, WsEvent.Connected)

        coVerify(timeout = 2000, exactly = 1) { customTypes.refreshTypes() }

        bus.stop()
    }

    @Test
    fun message_customTypeCreated_callsApplyUpserted_withParsedDto() = runTest {
        val (bus, connEvents, _, _, _, _, _, customTypes) = newBus()
        bus.start()
        awaitSubscribed(connEvents)

        emit(
            connEvents,
            WsEvent.Message(
                """{"type":"custom_type.created","payload":${customTypeJson(id = "ab12cd34ef56", name = "Aider")}}""",
            ),
        )

        verify(timeout = 2000, exactly = 1) {
            customTypes.applyUpserted(
                match {
                    it.id == "ab12cd34ef56" &&
                        it.name == "Aider" &&
                        it.command == "aider --model sonnet"
                },
            )
        }
        verify(exactly = 1) { customTypes.applyUpserted(any()) }

        bus.stop()
    }

    @Test
    fun message_customTypeUpdated_callsApplyUpserted_withParsedDto() = runTest {
        val (bus, connEvents, _, _, _, _, _, customTypes) = newBus()
        bus.start()
        awaitSubscribed(connEvents)

        emit(
            connEvents,
            WsEvent.Message(
                """{"type":"custom_type.updated","payload":${customTypeJson(id = "ab12cd34ef56", name = "Renamed")}}""",
            ),
        )

        verify(timeout = 2000, exactly = 1) {
            customTypes.applyUpserted(
                match { it.id == "ab12cd34ef56" && it.name == "Renamed" },
            )
        }

        bus.stop()
    }

    @Test
    fun message_customTypeDeleted_appliesDeleted_andPurgesShortcutKind() = runTest {
        // The server cascades the type's saved shortcuts in the same
        // transaction WITHOUT per-shortcut shortcut.deleted events — the bus
        // must mirror that locally via purgeKind on the full wire kind, and
        // must NOT route through the per-shortcut applyDeleted path.
        val fx = newBus()
        fx.bus.start()
        awaitSubscribed(fx.connEvents)

        emit(
            fx.connEvents,
            WsEvent.Message(
                """{"type":"custom_type.deleted","payload":{"id":"ab12cd34ef56"}}""",
            ),
        )

        verify(timeout = 2000, exactly = 1) {
            fx.customAgentTypesRepository.applyDeleted("ab12cd34ef56")
        }
        verify(timeout = 2000, exactly = 1) {
            fx.shortcutsRepository.purgeKind("custom_ab12cd34ef56")
        }
        verify(exactly = 0) { fx.shortcutsRepository.applyDeleted(any()) }

        fx.bus.stop()
    }

    @Test
    fun message_customTypeDeletedMissingId_isSilentlySkipped() = runTest {
        // custom_type.deleted without the required `id` field — the payload
        // decode must throw, be swallowed, and neither the type delete nor
        // the shortcut cascade may run on a guessed id.
        val fx = newBus()
        fx.bus.start()
        awaitSubscribed(fx.connEvents)

        emit(
            fx.connEvents,
            WsEvent.Message("""{"type":"custom_type.deleted","payload":{}}"""),
        )

        emit(
            fx.connEvents,
            WsEvent.Message(
                """{"type":"agent.status_changed","payload":{"agent_id":"sync","online":true}}""",
            ),
        )
        verify(timeout = 2000, exactly = 1) {
            fx.agentRepository.updateAgentOnline("sync", true)
        }
        verify(exactly = 0) { fx.customAgentTypesRepository.applyDeleted(any()) }
        verify(exactly = 0) { fx.shortcutsRepository.purgeKind(any()) }

        fx.bus.stop()
    }

    // ---- Auth lifecycle: logout clears the account-scoped caches ------------

    @Test
    fun unauthenticated_transition_clearsAccountScopedCaches() = runTest {
        // Every logout/account-switch path funnels through
        // AuthState.Unauthenticated — the single seam where the previous
        // account's templates/shortcuts/custom-type caches must be dropped.
        val fx = newBus(initiallyLoggedIn = true)
        awaitAuthCollector(fx)

        fx.authStateFlow.value = SessionManager.AuthState.Unauthenticated

        verify(timeout = 2000, exactly = 1) { fx.templatesRepository.clear() }
        verify(timeout = 2000, exactly = 1) { fx.shortcutsRepository.clear() }
        verify(timeout = 2000, exactly = 1) { fx.customAgentTypesRepository.clear() }
        verify(timeout = 2000, exactly = 1) { fx.cloudVoiceRepository.clear() }
    }

    @Test
    fun authTransitions_onlySignOutRemovesTheSessionAlerts() = runTest {
        // An agent switch passes through UserOnly: the alerts of the computer
        // left behind must stay. Sign-out removes the alerts of every computer.
        val fx = newBus(initiallyLoggedIn = true)
        awaitAuthCollector(fx)

        // The bus has not started yet, so each UserOnly below opens the socket:
        // the sign that the collector saw that state.
        fx.authStateFlow.value = SessionManager.AuthState.UserOnly
        verify(timeout = 2000, exactly = 1) { fx.wsm.createUserConnection("ws/user-events") }

        fx.authStateFlow.value = SessionManager.AuthState.Unauthenticated
        verify(timeout = 2000, exactly = 1) { fx.templatesRepository.clear() }

        fx.authStateFlow.value = SessionManager.AuthState.UserOnly
        // The collector runs one state at a time: by the second socket, the
        // switch and the sign-out are done.
        verify(timeout = 2000, exactly = 2) { fx.wsm.createUserConnection("ws/user-events") }

        verify(exactly = 1) { fx.attentionNotifier.cancelAll() }
        verifyOrder {
            fx.templatesRepository.clear()
            fx.attentionNotifier.cancelAll()
        }

        fx.bus.stop()
    }


    /** The fixture predates the mode order, so stub its two hooks per test. */
    private fun Fixture.stubModeOrderHooks() {
        every { customAgentTypesRepository.applyModeOrder(any()) } just Runs
        coEvery { customAgentTypesRepository.refreshModeOrder() } just Runs
    }

    @Test
    fun connected_event_alsoTriggersRefreshModeOrder() = runTest {
        // A session_mode_order.updated that fired while offline is only
        // recovered by the reconnect reconcile.
        val fx = newBus()
        fx.stubModeOrderHooks()
        fx.bus.start()
        awaitSubscribed(fx.connEvents)

        emit(fx.connEvents, WsEvent.Connected)

        coVerify(timeout = 2000, exactly = 1) { fx.customAgentTypesRepository.refreshModeOrder() }

        fx.bus.stop()
    }

    @Test
    fun message_sessionModeOrderUpdated_callsApplyModeOrder_withParsedDto() = runTest {
        val fx = newBus()
        fx.stubModeOrderHooks()
        fx.bus.start()
        awaitSubscribed(fx.connEvents)

        emit(
            fx.connEvents,
            WsEvent.Message(
                """{"type":"session_mode_order.updated","payload":{"order":["shell","custom_ab12cd34ef56","claude"],"version":4,"updated_at":"2026-11-04T10:00:00Z"}}""",
            ),
        )

        verify(timeout = 2000, exactly = 1) {
            fx.customAgentTypesRepository.applyModeOrder(
                SessionModeOrderDto(
                    order = listOf("shell", "custom_ab12cd34ef56", "claude"),
                    version = 4,
                    updated_at = "2026-11-04T10:00:00Z",
                ),
            )
        }

        fx.bus.stop()
    }

    @Test
    fun message_sessionModeOrderUpdatedMalformedPayload_isSilentlySkipped() = runTest {
        // `order` must be a list of strings; a guessed default would wipe the
        // user's arrangement on every device.
        val fx = newBus()
        fx.stubModeOrderHooks()
        fx.bus.start()
        awaitSubscribed(fx.connEvents)

        emit(
            fx.connEvents,
            WsEvent.Message(
                """{"type":"session_mode_order.updated","payload":{"order":"shell","version":4}}""",
            ),
        )
        emit(
            fx.connEvents,
            WsEvent.Message(
                """{"type":"agent.status_changed","payload":{"agent_id":"sync","online":true}}""",
            ),
        )
        verify(timeout = 2000, exactly = 1) {
            fx.agentRepository.updateAgentOnline("sync", true)
        }
        verify(exactly = 0) { fx.customAgentTypesRepository.applyModeOrder(any()) }

        fx.bus.stop()
    }

    // ---- Cloud voice input: cloud_voice.changed and the reconnect reconcile --

    @Test
    fun connected_event_alsoRefreshesCloudVoice() = runTest {
        // A cloud_voice.changed that fired while offline is only recovered
        // by the reconnect reconcile.
        val fx = newBus()
        fx.stubModeOrderHooks()
        fx.bus.start()
        awaitSubscribed(fx.connEvents)

        emit(fx.connEvents, WsEvent.Connected)

        coVerify(timeout = 2000, exactly = 1) { fx.cloudVoiceRepository.refresh(any()) }

        fx.bus.stop()
    }

    @Test
    fun message_cloudVoiceChanged_refreshesCloudVoice() = runTest {
        val fx = newBus()
        fx.bus.start()
        awaitSubscribed(fx.connEvents)

        emit(
            fx.connEvents,
            WsEvent.Message(
                """{"type":"cloud_voice.changed","payload":{"engines":{"a1b2c3d4e5f6":"cloud","0f9e8d7c6b5a":"local"}}}""",
            ),
        )

        coVerify(timeout = 2000, exactly = 1) { fx.cloudVoiceRepository.refresh(any()) }

        fx.bus.stop()
    }

    @Test
    fun message_cloudVoiceChanged_slowRefreshDoesNotHoldBackLaterEvents() = runTest {
        // The status read can wait on the speech service; the events behind
        // it must be applied meanwhile.
        val fx = newBus()
        val answered = CompletableDeferred<Unit>()
        coEvery { fx.cloudVoiceRepository.refresh(any()) } coAnswers { answered.await() }
        fx.bus.start()
        awaitSubscribed(fx.connEvents)

        emit(
            fx.connEvents,
            WsEvent.Message("""{"type":"cloud_voice.changed","payload":{"engines":{"a1b2c3d4e5f6":"cloud"}}}"""),
        )
        emit(
            fx.connEvents,
            WsEvent.Message(
                """{"type":"agent.status_changed","payload":{"agent_id":"sync","online":true}}""",
            ),
        )

        coVerify(timeout = 2000, exactly = 1) { fx.cloudVoiceRepository.refresh(any()) }
        verify(timeout = 2000, exactly = 1) {
            fx.agentRepository.updateAgentOnline("sync", true)
        }

        answered.complete(Unit)
        fx.bus.stop()
    }

    @Test
    fun message_cloudVoiceChangedMalformedPayload_isSilentlySkipped() = runTest {
        val fx = newBus()
        fx.bus.start()
        awaitSubscribed(fx.connEvents)

        emit(
            fx.connEvents,
            WsEvent.Message("""{"type":"cloud_voice.changed","payload":{"engines":["cloud"]}}"""),
        )
        emit(
            fx.connEvents,
            WsEvent.Message(
                """{"type":"agent.status_changed","payload":{"agent_id":"sync","online":true}}""",
            ),
        )
        verify(timeout = 2000, exactly = 1) {
            fx.agentRepository.updateAgentOnline("sync", true)
        }
        coVerify(exactly = 0) { fx.cloudVoiceRepository.refresh(any()) }

        fx.bus.stop()
    }

    /** The first attention the bus emits once [envelopes] arrive, in order.
     *  [UserEventBus.attentionEvents] does not replay, so the UNDISPATCHED
     *  start subscribes before the first envelope goes out. */
    private fun firstAttentionAfter(fx: Fixture, vararg envelopes: String): AttentionUserEvent =
        attentionsAfter(fx, 1, *envelopes).single()

    /** The first [count] attention events the bus emits once [envelopes] arrive. */
    private fun attentionsAfter(fx: Fixture, count: Int, vararg envelopes: String): List<AttentionUserEvent> =
        runBlocking {
            val first = async(start = CoroutineStart.UNDISPATCHED) {
                fx.bus.attentionEvents.take(count).toList()
            }
            envelopes.forEach { fx.connEvents.emit(WsEvent.Message(it)) }
            withTimeout(2000) { first.await() }
        }

    private fun attentionEnvelope(agentId: String = "a1b2c3d4e5f6", sessionId: String = "s-1"): String =
        """{"type":"session.attention","payload":{"session_id":"$sessionId","reason":"turn_finished","agent_id":"$agentId"}}"""

    private fun clearedEnvelope(agentId: String = "a1b2c3d4e5f6", sessionId: String = "s-1"): String =
        """{"type":"session.attention_cleared","payload":{"session_id":"$sessionId","agent_id":"$agentId"}}"""

    @Test
    fun message_sessionAttention_isEmittedForTheAlertService() = runTest {
        val fx = newBus()
        fx.bus.start()
        awaitSubscribed(fx.connEvents)

        val event = firstAttentionAfter(
            fx,
            """
            {"type":"session.attention","payload":{
              "session_id":"s-1","reason":"awaiting_permission","agent_id":"a1b2c3d4e5f6",
              "title":"api refactor","project_name":"mobaide","kind":"codex",
              "request_id":"r:3:a1b2c3","request_tool_kind":"execute","future_field":1
            }}
            """.trimIndent(),
        )

        assertEquals(
            AttentionUserEvent.Raised(
                SessionAttentionUserEvent(
                    session_id = "s-1",
                    reason = "awaiting_permission",
                    agent_id = "a1b2c3d4e5f6",
                    title = "api refactor",
                    workspace_name = "mobaide",
                    kind = SessionKind.Codex,
                    request_id = "r:3:a1b2c3",
                    request_tool_kind = "execute",
                ),
            ),
            event,
        )

        fx.bus.stop()
    }

    @Test
    fun message_sessionAttentionWithAnUnsafeOrMissingId_isDropped() = runTest {
        // Both IDs go into the alert's tap intent, and from there into routes
        // and the agent switch.
        val fx = newBus()
        fx.bus.start()
        awaitSubscribed(fx.connEvents)

        val event = firstAttentionAfter(
            fx,
            attentionEnvelope(agentId = "../a1b2c3"),
            attentionEnvelope(sessionId = "s-1/../../x"),
            attentionEnvelope(sessionId = ".."),
            """{"type":"session.attention","payload":{"session_id":"s-1","reason":"turn_finished"}}""",
            attentionEnvelope(sessionId = "sync"),
        )

        assertEquals("sync", event.sessionId)

        fx.bus.stop()
    }

    @Test
    fun message_sessionAttentionCleared_followsItsAlertOnTheSameStream() = runTest {
        // One ordered stream: the clear must not overtake the alert it removes,
        // nor the next alert of the same session.
        val fx = newBus()
        fx.bus.start()
        awaitSubscribed(fx.connEvents)

        val events = attentionsAfter(
            fx,
            3,
            attentionEnvelope(),
            """{"type":"session.attention_cleared","payload":{"session_id":"s-1","agent_id":"a1b2c3d4e5f6","reason":"x"}}""",
            attentionEnvelope(),
        )

        assertEquals(
            listOf(
                AttentionUserEvent.Raised::class,
                AttentionUserEvent.Cleared::class,
                AttentionUserEvent.Raised::class,
            ),
            events.map { it::class },
        )
        assertEquals(AttentionUserEvent.Cleared("a1b2c3d4e5f6", "s-1"), events[1])

        fx.bus.stop()
    }

    @Test
    fun message_sessionAttentionClearedWithAnUnsafeOrMissingId_isDropped() = runTest {
        // The IDs pick the alert to cancel by its tag.
        val fx = newBus()
        fx.bus.start()
        awaitSubscribed(fx.connEvents)

        val event = firstAttentionAfter(
            fx,
            clearedEnvelope(agentId = "../a1b2c3"),
            clearedEnvelope(sessionId = "s-1/../../x"),
            """{"type":"session.attention_cleared","payload":{"session_id":"s-1"}}""",
            """{"type":"session.attention_cleared","payload":{"agent_id":"a1b2c3d4e5f6"}}""",
            clearedEnvelope(sessionId = "sync"),
        )

        assertEquals(AttentionUserEvent.Cleared("a1b2c3d4e5f6", "sync"), event)

        fx.bus.stop()
    }

    @Test
    fun message_nonObjectPayload_doesNotStopTheCollector() = runTest {
        // It used to throw out of the collector and crash the app.
        val fx = newBus()
        fx.bus.start()
        awaitSubscribed(fx.connEvents)

        emit(fx.connEvents, WsEvent.Message("""{"type":"session.attention","payload":"s-1"}"""))
        emit(
            fx.connEvents,
            WsEvent.Message(
                """{"type":"agent.status_changed","payload":{"agent_id":"sync","online":true}}""",
            ),
        )

        verify(timeout = 2000, exactly = 1) { fx.agentRepository.updateAgentOnline("sync", true) }

        fx.bus.stop()
    }

    // ---- parse(): agent_order.updated -> applyRemoteAgentOrder ---------------

    @Test
    fun message_agentOrderUpdated_appliesTheOrder_andSkipsOneItCannotRead() = runTest {
        val (bus, connEvents, _, _, repo) = newBus()
        every { repo.applyRemoteAgentOrder(any()) } just Runs
        bus.start()
        awaitSubscribed(connEvents)

        emit(connEvents, WsEvent.Message("""{"type":"agent_order.updated","payload":{"agent_ids":"a-1"}}"""))
        emit(connEvents, WsEvent.Message("""{"type":"agent_order.updated","payload":{"agent_ids":["a-2","a-1"]}}"""))

        // Messages are handled in order, so the first was skipped by now.
        verify(timeout = 2000, exactly = 1) { repo.applyRemoteAgentOrder(listOf("a-2", "a-1")) }
        verify(exactly = 1) { repo.applyRemoteAgentOrder(any()) }

        bus.stop()
    }
}
