package com.mobaide.app.ui.chat

import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.SavedStateHandle
import com.mobaide.app.data.chat.ChatSessionCache
import com.mobaide.app.data.network.WebSocketConnection
import com.mobaide.app.data.network.WsEvent
import com.mobaide.app.data.network.dto.SessionResponse
import com.mobaide.app.data.repository.SessionRepository
import com.mobaide.app.notifications.AppForegroundTracker
import com.mobaide.app.notifications.ForegroundSessionTracker
import com.mobaide.app.testing.MainDispatcherRule
import io.mockk.every
import io.mockk.mockk
import io.mockk.verify
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * [ChatViewModel.onScreenVisible] nudges a dropped socket out of its reconnect
 * backoff, but never replaces an attempt that the open or a resume has just
 * started: that would cost a second handshake on every open.
 */
@OptIn(ExperimentalCoroutinesApi::class)
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class ChatViewModelConnectTest {

    @get:Rule
    val mainDispatcherRule = MainDispatcherRule()

    private val socketEvents = MutableSharedFlow<WsEvent>(replay = 1, extraBufferCapacity = 100)
    private val connection = mockk<WebSocketConnection>(relaxed = true) {
        every { events } returns socketEvents
        every { sendBinary(any()) } returns true
    }

    private val session = SessionResponse(session_id = "chat-1", state = "running", created_at = "2026-12-30T00:00:00Z")

    private val sessionRepository = mockk<SessionRepository> {
        every { createSessionIoConnection("chat-1") } returns connection
        every { observeSessionList() } returns MutableStateFlow(listOf(session))
        every { observeSessionsSynced() } returns MutableStateFlow(true)
    }

    private val chatCache = mockk<ChatSessionCache>(relaxed = true).also { cache ->
        every { cache.get(any()) } returns null
    }

    private val appForegroundTracker = AppForegroundTracker()
    private val app = mockk<LifecycleOwner>()

    private fun TestScope.openChat(): ChatViewModel {
        val vm = ChatViewModel(
            savedStateHandle = SavedStateHandle(mapOf("sessionId" to "chat-1")),
            forkWatcher = mockk(relaxed = true),
            sessionRepository = sessionRepository,
            customAgentTypesRepository = mockk { every { observeTypes() } returns MutableStateFlow(emptyList()) },
            templatesRepository = mockk(relaxed = true),
            foregroundSessionTracker = ForegroundSessionTracker(),
            appForegroundTracker = appForegroundTracker,
            attentionNotifier = mockk(relaxed = true),
            chatCache = chatCache,
            imageEncoder = mockk(relaxed = true),
            reviewPromptCoordinator = mockk(relaxed = true),
            preferencesStore = mockk { every { chatFocusView } returns flowOf(true) },
        )
        runCurrent()
        return vm
    }

    /** An open chat that the app then left for longer than the background pause delay. */
    private fun TestScope.openChatPausedInTheBackground(): ChatViewModel {
        val vm = openChat()
        vm.onScreenVisible()
        socketEvents.tryEmit(WsEvent.Connected)
        runCurrent()
        appForegroundTracker.onStop(app)
        advanceTimeBy(30_001)
        verify(exactly = 1) { connection.pause() }
        return vm
    }

    private fun verifyForceReconnects(count: Int) = verify(exactly = count) { connection.forceReconnect() }

    @Test
    fun onScreenVisible_keepsTheAttemptOfTheOpen_andNudgesOnTheNextEdge() = runTest {
        val vm = openChat()

        vm.onScreenVisible()
        verifyForceReconnects(0)

        vm.onScreenVisible()
        verifyForceReconnects(1)
    }

    @Test
    fun onScreenVisible_afterAResume_keepsTheAttemptOfTheResume() = runTest {
        val vm = openChatPausedInTheBackground()

        appForegroundTracker.onStart(app)
        runCurrent()
        vm.onScreenVisible()

        // Once from `init`, once from the resume.
        verify(exactly = 2) { connection.connect() }
        verifyForceReconnects(0)
    }

    @Test
    fun onScreenVisible_nudgesAtOnce_whenTheAttemptOfTheResumeFailed() = runTest {
        // ON_START can also land before the resume, while the chat is still
        // paused. No edge has used the latch then, so the drop must clear it.
        val vm = openChatPausedInTheBackground()
        vm.onScreenVisible()
        appForegroundTracker.onStart(app)
        runCurrent()

        socketEvents.tryEmit(WsEvent.Disconnected)
        runCurrent()
        vm.onScreenVisible()

        verifyForceReconnects(1)
    }
}
