package com.mobaide.app.ui.preview

import androidx.lifecycle.SavedStateHandle
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.network.ApiException
import com.mobaide.app.data.network.dto.AgentSummaryResponse
import com.mobaide.app.data.network.dto.PreviewCandidate
import com.mobaide.app.data.network.dto.PreviewGrant
import com.mobaide.app.data.network.dto.PreviewsChangedPayload
import com.mobaide.app.data.network.dto.PreviewsResponse
import com.mobaide.app.data.repository.AgentRepository
import com.mobaide.app.data.repository.PreviewRepository
import com.mobaide.app.testing.MainDispatcherRule
import io.mockk.coEvery
import io.mockk.coVerify
import io.mockk.every
import io.mockk.mockk
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import java.io.IOException

/**
 * [PreviewViewModel]: what the Preview sheet shows for each answer of the
 * relay and the agent, when the ⋯ menu and chat links offer previews, the
 * checks before Open, and the 5 s candidate poll that runs only while the
 * sheet is open.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class PreviewViewModelTest {

    @get:Rule
    val mainDispatcherRule = MainDispatcherRule()

    /** [PreviewRepository.state]: what `previews.changed` last said. */
    private val snapshot = MutableStateFlow<PreviewsChangedPayload?>(null)
    private val agents = MutableStateFlow(listOf(computer(strict = false)))
    private val repository = mockk<PreviewRepository>()
    private val events = ArrayList<PreviewEvent>()
    private var listReads = 0

    init {
        every { repository.state } returns snapshot
        coEvery { repository.relaySupported() } returns true
        coEvery { repository.agentSupported() } returns true
        coEvery { repository.list(SESSION) } coAnswers {
            listReads += 1
            PreviewsResponse(enabled = true, grants = snapshot.value?.grants.orEmpty(), candidates = listOf(CANDIDATE))
        }
    }

    private fun computer(strict: Boolean) = AgentSummaryResponse(
        agent_id = AGENT,
        name = "Work Mac",
        online = true,
        created_at = "2026-12-01T10:00:00Z",
        strict_mode = strict,
    )

    private fun enabled(vararg grants: PreviewGrant) = PreviewsChangedPayload(enabled = true, grants = grants.toList())

    private fun off(reason: String) = PreviewsChangedPayload(enabled = false, reason = reason)

    private fun TestScope.viewModel(): PreviewViewModel {
        val agentRepository = mockk<AgentRepository> { every { observeAgents() } returns agents }
        val tokenStore = mockk<TokenStore> { every { getAgentId() } returns AGENT }
        val vm = PreviewViewModel(SavedStateHandle(mapOf("sessionId" to SESSION)), repository, agentRepository, tokenStore)
        backgroundScope.launch { vm.uiState.collect { } }
        backgroundScope.launch { vm.events.collect { events += it } }
        return vm
    }

    private val PreviewViewModel.content get() = uiState.value.content

    @Test
    fun strictModeOfTheComputer_winsOverEveryOtherState_andTakesNoChatLink() = runTest {
        agents.value = listOf(computer(strict = true))
        val probe = CompletableDeferred<Boolean>()
        coEvery { repository.agentSupported() } coAnswers { probe.await() }
        val vm = viewModel()
        vm.openSheet()
        runCurrent()
        assertEquals(PreviewSheetContent.Strict, vm.content)

        probe.complete(true)
        snapshot.value = enabled(GRANT)
        runCurrent()

        assertEquals(PreviewSheetContent.Strict, vm.content)
        assertTrue(vm.uiState.value.menuVisible)
        assertFalse(vm.uiState.value.linksOffered)
        assertFalse(vm.onLink("http://localhost:5173/"))
    }

    @Test
    fun agentProbe_checksThenIsUnreachable_andRetryAsksAgainUntilReady() = runTest {
        snapshot.value = enabled(GRANT)
        val firstProbe = CompletableDeferred<Boolean>()
        var probes = 0
        coEvery { repository.agentSupported() } coAnswers {
            probes += 1
            if (probes == 1) firstProbe.await() else true
        }
        val vm = viewModel()
        vm.openSheet()
        runCurrent()
        assertEquals(PreviewSheetContent.Checking, vm.content)

        firstProbe.completeExceptionally(IOException("offline"))
        runCurrent()
        assertEquals(PreviewSheetContent.Unreachable, vm.content)

        vm.retry()
        runCurrent()

        assertEquals(2, probes)
        assertEquals(PreviewSheetContent.Ready(listOf(CANDIDATE), listOf(GRANT)), vm.content)
    }

    @Test
    fun sheetContent_followsTheAgentsCapabilityAndReason() = runTest {
        val cases: List<Triple<Boolean, PreviewsChangedPayload, PreviewSheetContent>> = listOf(
            Triple(false, enabled(GRANT), PreviewSheetContent.Outdated),
            Triple(true, off(PreviewsResponse.REASON_PREVIEWS_OFF), PreviewSheetContent.Off),
            Triple(true, off(PreviewsResponse.REASON_STRICT_MODE), PreviewSheetContent.Strict),
            Triple(true, off(PreviewsResponse.REASON_RELAY_UNSUPPORTED), PreviewSheetContent.RelayUnsupported),
            // An open vocabulary: a reason this build does not know still means "off".
            Triple(true, off("a_reason_of_a_later_agent"), PreviewSheetContent.RelayUnsupported),
        )

        for ((agentSupports, state, expected) in cases) {
            coEvery { repository.agentSupported() } returns agentSupports
            snapshot.value = state
            val vm = viewModel()
            vm.openSheet()
            runCurrent()
            assertEquals("$agentSupports $state", expected, vm.content)

            if (expected == PreviewSheetContent.Off) {
                vm.openAgentSettings()
                runCurrent()
                assertEquals(PreviewEvent.OpenAgentSettings, events.last())
                assertFalse(vm.uiState.value.sheetOpen)
            }
        }
    }

    @Test
    fun ready_showsTheSessionsCandidatesAndTheAgentsGrants_andFollowsPreviewsChanged() = runTest {
        snapshot.value = enabled(GRANT)
        val vm = viewModel()
        vm.openSheet()
        runCurrent()
        assertEquals(PreviewSheetContent.Ready(listOf(CANDIDATE), listOf(GRANT)), vm.content)

        snapshot.value = enabled(GRANT, OTHER_GRANT)
        runCurrent()
        assertEquals(PreviewSheetContent.Ready(listOf(CANDIDATE), listOf(GRANT, OTHER_GRANT)), vm.content)

        snapshot.value = enabled(OTHER_GRANT)
        runCurrent()
        assertEquals(PreviewSheetContent.Ready(listOf(CANDIDATE), listOf(OTHER_GRANT)), vm.content)
    }

    @Test
    fun menuNeedsTheRelay_andChatLinksNeedTheRelayTheAgentAndNoStrictMode() = runTest {
        /** A null answer is a probe that failed. */
        data class Case(val relay: Boolean?, val agent: Boolean?, val strict: Boolean, val menu: Boolean, val links: Boolean)
        val cases = listOf(
            Case(relay = true, agent = true, strict = false, menu = true, links = true),
            Case(relay = false, agent = true, strict = false, menu = false, links = false),
            Case(relay = null, agent = true, strict = false, menu = false, links = false),
            Case(relay = true, agent = false, strict = false, menu = true, links = false),
            Case(relay = true, agent = null, strict = false, menu = true, links = false),
            Case(relay = true, agent = true, strict = true, menu = true, links = false),
        )

        for (case in cases) {
            if (case.relay == null) {
                coEvery { repository.relaySupported() } throws IOException("offline")
            } else {
                coEvery { repository.relaySupported() } returns case.relay
            }
            if (case.agent == null) {
                coEvery { repository.agentSupported() } throws IOException("offline")
            } else {
                coEvery { repository.agentSupported() } returns case.agent
            }
            agents.value = listOf(computer(strict = case.strict))
            val vm = viewModel()
            runCurrent()

            val state = vm.uiState.value
            assertEquals("$case", case.menu to case.links, state.menuVisible to state.linksOffered)
        }
    }

    @Test
    fun onLink_takesOnlyALoopbackLink_andOpensItsPortAndPath() = runTest {
        coEvery { repository.launchUrl(5173, SESSION, "/app?x=1") } returns LAUNCH_URL
        val vm = viewModel()
        runCurrent()

        assertFalse(vm.onLink("https://example.com/docs"))
        runCurrent()
        assertNull(vm.uiState.value.link)

        val url = "http://localhost:5173/app?x=1"
        assertTrue(vm.onLink(url))
        runCurrent()
        assertEquals(PendingPreviewLink(url, PreviewLink(5173, "/app?x=1")), vm.uiState.value.link)

        vm.openLinkPreview()
        runCurrent()

        val opened = events.single() as PreviewEvent.OpenUrl
        assertEquals(LAUNCH_URL, opened.url)
        assertFalse("the one-time link must not reach a log", opened.toString().contains("one-time"))
        assertNull(vm.uiState.value.link)
    }

    @Test
    fun anotherPort_outOfRange_showsThePortError_andCallsNothing() = runTest {
        coEvery { repository.launchUrl(5173, SESSION, null) } returns LAUNCH_URL
        snapshot.value = enabled()
        val vm = viewModel()
        vm.openSheet()
        runCurrent()

        for (text in listOf("1023", "65536")) {
            vm.openTypedPort(text)
            runCurrent()
            assertEquals(text, PreviewCopy.PORT_OUT_OF_RANGE, vm.uiState.value.portError)
            vm.clearPortError()
        }
        coVerify(exactly = 0) { repository.launchUrl(any(), any(), any()) }

        vm.openTypedPort("5173")
        runCurrent()
        assertNull(vm.uiState.value.portError)
        assertEquals(LAUNCH_URL, (events.single() as PreviewEvent.OpenUrl).url)
    }

    @Test
    fun openRefused_showsTheTextOfItsCode_orElseTheServersMessage() = runTest {
        snapshot.value = enabled()
        val vm = viewModel()
        vm.openSheet()
        runCurrent()
        val cases = listOf(
            ApiException(409, """{"detail":{"code":"no_listener","message":"connect refused"}}""") to
                "Nothing listens on port 5173.",
            ApiException(409, """{"detail":{"code":"a_code_of_a_later_agent","message":"The agent refused it."}}""") to
                "The agent refused it.",
        )

        for ((refusal, text) in cases) {
            coEvery { repository.launchUrl(5173, SESSION, null) } throws refusal
            vm.open(5173, null)
            runCurrent()
            assertEquals(text, vm.uiState.value.error)
            assertNull(vm.uiState.value.openingPort)
        }
        assertTrue(events.isEmpty())
    }

    @Test
    fun stopRefused_namesThePort_butAPreviewThatIsClosedAlreadyIsNoError() = runTest {
        snapshot.value = enabled(GRANT)
        val vm = viewModel()
        vm.openSheet()
        runCurrent()
        val cases = listOf(
            IOException("offline") to PreviewCopy.stopFailed(GRANT.port),
            ApiException(404, """{"detail":{"code":"grant_not_found","message":"This preview is already closed."}}""") to
                null,
        )

        for ((refusal, text) in cases) {
            coEvery { repository.stop(GRANT.id) } throws refusal
            vm.stop(GRANT)
            runCurrent()
            assertEquals("$refusal", text, vm.uiState.value.error)
            assertNull(vm.uiState.value.stoppingGrant)
        }
    }

    @Test
    fun secureFirst_followsTheLastRefusal_ofAnOpenAStopAndAChatLink() = runTest {
        val unencrypted =
            ApiException(403, """{"detail":{"code":"secure_channel_required","message":"Use the secure channel."}}""")
        val noListener = ApiException(409, """{"detail":{"code":"no_listener","message":"connect refused"}}""")
        coEvery { repository.launchUrl(5173, SESSION, any()) } throws unencrypted
        coEvery { repository.stop(GRANT.id) } throws unencrypted
        snapshot.value = enabled(GRANT)
        val vm = viewModel()
        vm.openSheet()
        runCurrent()

        vm.open(5173, null)
        runCurrent()
        assertTrue(vm.uiState.value.secureFirst)

        coEvery { repository.launchUrl(5173, SESSION, any()) } throws noListener
        vm.open(5173, null)
        runCurrent()
        assertFalse(vm.uiState.value.secureFirst)
        assertEquals("Nothing listens on port 5173.", vm.uiState.value.error)

        vm.stop(GRANT)
        runCurrent()
        assertTrue(vm.uiState.value.secureFirst)

        vm.closeSheet()
        runCurrent()
        assertFalse(vm.uiState.value.secureFirst)

        coEvery { repository.launchUrl(5173, SESSION, any()) } throws unencrypted
        vm.onLink("http://localhost:5173/")
        vm.openLinkPreview()
        runCurrent()
        assertTrue(vm.uiState.value.secureFirst)
        assertEquals("http://localhost:5173/", vm.uiState.value.link?.url)
    }

    @Test
    fun candidates_areReadEvery5sWhileTheSheetIsOpen_andOnlyThen() = runTest {
        snapshot.value = enabled()
        val vm = viewModel()
        runCurrent()
        advanceTimeBy(60_000)
        runCurrent()
        assertEquals(0, listReads)

        vm.openSheet()
        runCurrent()
        assertEquals(1, listReads)
        advanceTimeBy(4_999)
        runCurrent()
        assertEquals(1, listReads)
        advanceTimeBy(1)
        runCurrent()
        assertEquals(2, listReads)
        advanceTimeBy(5_000)
        runCurrent()
        assertEquals(3, listReads)

        vm.closeSheet()
        runCurrent()
        advanceTimeBy(60_000)
        runCurrent()
        assertEquals(3, listReads)
    }

    private companion object {
        const val AGENT = "a1b2c3d4e5f6"
        const val SESSION = "s-1"
        const val LAUNCH_URL = "https://k3j2h4g5f6d7s8a9q2w3e4r5t6.preview.example/__mobaide/launch?code=one-time"
        val CANDIDATE = PreviewCandidate(port = 5173, process_name = "node", session_id = SESSION)
        val GRANT = PreviewGrant(
            id = "g-1",
            port = 5173,
            session_id = SESSION,
            created_at = "2026-12-15T10:00:00Z",
            expires_at = "2026-12-15T12:00:00Z",
        )
        val OTHER_GRANT = GRANT.copy(id = "g-2", port = 3000)
    }
}
