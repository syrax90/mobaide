package com.mobaide.app.ui.settings

import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.network.ApiException
import com.mobaide.app.data.network.dto.AgentSettingsResponse
import com.mobaide.app.data.network.dto.KeepAwakeStatus
import com.mobaide.app.data.network.dto.PreviewGrant
import com.mobaide.app.data.network.dto.PreviewsChangedPayload
import com.mobaide.app.data.network.dto.PreviewsResponse
import com.mobaide.app.data.network.dto.PreviewsSettings
import com.mobaide.app.data.network.dto.SessionResponse
import com.mobaide.app.data.repository.AgentRepository
import com.mobaide.app.data.repository.AgentSettingsRepository
import com.mobaide.app.data.repository.PreviewRepository
import com.mobaide.app.data.repository.PreviewsSettingSupport
import com.mobaide.app.data.repository.SessionRepository
import com.mobaide.app.testing.MainDispatcherRule
import com.mobaide.app.ui.preview.PreviewCopy
import io.mockk.coEvery
import io.mockk.every
import io.mockk.mockk
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.TestScope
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
 * The "Allow previews" switch of [PreviewsSettingViewModel]: shown only for an
 * agent that has it and has sent its value; a save refused for the secure
 * channel rule says so, any other failure gets the generic error; on a strict
 * computer the consent goes out only after the user accepted. And the open
 * previews of the computer: which session opened each one, and Stop.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class PreviewsSettingViewModelTest {

    @get:Rule
    val mainDispatcherRule = MainDispatcherRule()

    private val settings = MutableStateFlow<AgentSettingsResponse?>(null)
    private val repository = mockk<AgentSettingsRepository>().also { every { it.settings } returns settings }

    /** [PreviewRepository.state]: what `previews.changed` last said. */
    private val previews = MutableStateFlow<PreviewsChangedPayload?>(null)
    private val previewRepository = mockk<PreviewRepository>().also {
        every { it.state } returns previews
        coEvery { it.list(null) } returns PreviewsResponse(enabled = true)
    }
    private val sessions = MutableStateFlow<List<SessionResponse>>(emptyList())
    private val sessionsSynced = MutableStateFlow(false)

    private fun settings(previews: PreviewsSettings?) = AgentSettingsResponse(
        keep_awake = KeepAwakeStatus(enabled = false, state = KeepAwakeStatus.STATE_OFF),
        previews = previews,
    )

    private fun TestScope.viewModel(): PreviewsSettingViewModel {
        val agentRepository = mockk<AgentRepository> { every { observeAgents() } returns MutableStateFlow(emptyList()) }
        val tokenStore = mockk<TokenStore> { every { getAgentId() } returns "a1b2c3d4e5f6" }
        val sessionRepository = mockk<SessionRepository> {
            every { observeSessionList() } returns sessions
            every { observeSessionsSynced() } returns sessionsSynced
        }
        val vm = PreviewsSettingViewModel(repository, previewRepository, sessionRepository, agentRepository, tokenStore)
        backgroundScope.launch { vm.uiState.collect { } }
        return vm
    }

    private fun previewsSwitchOn() {
        coEvery { repository.previewsSettingSupport() } returns SUPPORT
        settings.value = settings(PreviewsSettings(allowed = true))
    }

    private fun open(vararg grants: PreviewGrant) = PreviewsChangedPayload(enabled = true, grants = grants.toList())

    private val PreviewsSettingViewModel.rows: List<OpenPreviewRow>
        get() = (uiState.value.open as OpenPreviewsContent.Open).rows

    @Test
    fun switch_showsOnlyWhenTheAgentHasIt_andHasSentItsValue() = runTest {
        // capabilities.agent_settings.previews (null: the probe failed), the settings -> shown
        val cases: List<Triple<Boolean?, AgentSettingsResponse?, Boolean>> = listOf(
            Triple(true, settings(PreviewsSettings(allowed = false)), true),
            Triple(true, settings(previews = null), false),
            Triple(true, null, false),
            Triple(false, settings(PreviewsSettings(allowed = true)), false),
            Triple(null, settings(PreviewsSettings(allowed = true)), false),
        )

        for ((capability, value, visible) in cases) {
            if (capability == null) {
                coEvery { repository.previewsSettingSupport() } throws IOException("offline")
            } else {
                coEvery { repository.previewsSettingSupport() } returns SUPPORT.copy(offered = capability)
            }
            settings.value = value
            val vm = viewModel()
            runCurrent()
            assertEquals("$capability $value", visible, vm.uiState.value.visible)
        }
    }

    @Test
    fun aRefusedSave_namesTheSecureChannelRule_andAnyOtherFailureGetsTheGenericError() = runTest {
        coEvery { repository.previewsSettingSupport() } returns SUPPORT
        settings.value = settings(PreviewsSettings(allowed = true))
        val vm = viewModel()
        runCurrent()
        val cases = listOf(
            ApiException(403, """{"detail":{"code":"secure_channel_required","message":"Use the secure channel."}}""") to
                PreviewsSaveError.SecureChannelRequired,
            ApiException(500, """{"detail":{"code":"storage_error","message":"disk full"}}""") to
                PreviewsSaveError.Failed,
            IOException("offline") to PreviewsSaveError.Failed,
        )

        for ((failure, error) in cases) {
            coEvery { repository.setPreviewsAllowed(false) } throws failure
            vm.setAllowed(false)
            runCurrent()
            assertEquals("$failure", error, vm.uiState.value.saveError)
            assertNull(vm.uiState.value.saving)
        }
    }

    @Test
    fun aStrictComputer_getsTheConsentOnlyAfterTheUserAccepted() = runTest {
        coEvery { repository.previewsSettingSupport() } returns SUPPORT
        settings.value = settings(PreviewsSettings(allowed = false))
        /** Each PUT: `allowed` to `accept_unencrypted`. */
        val sent = ArrayList<Pair<Boolean, Boolean>>()
        coEvery { repository.setPreviewsAllowed(any(), any()) } coAnswers {
            sent += firstArg<Boolean>() to secondArg<Boolean>()
            if (!secondArg<Boolean>()) {
                throw ApiException(409, """{"detail":{"code":"unencrypted_consent_required","message":"Not encrypted."}}""")
            }
            settings(PreviewsSettings(allowed = true)).also { settings.value = it }
        }
        val vm = viewModel()
        runCurrent()

        vm.setAllowed(true)
        runCurrent()
        assertTrue(vm.uiState.value.asking)
        vm.dismissConsent()
        vm.confirmConsent()
        runCurrent()
        assertFalse(vm.uiState.value.asking)
        assertNull(vm.uiState.value.saving)
        assertEquals(listOf(true to false), sent)

        vm.setAllowed(true)
        runCurrent()
        vm.confirmConsent()
        runCurrent()
        assertEquals(listOf(true to false, true to false, true to true), sent)
        assertEquals(true, vm.uiState.value.allowed)
        assertFalse(vm.uiState.value.asking)
        assertNull(vm.uiState.value.saving)
    }

    @Test
    fun strictMode_isTheReasonShown_unlessTheSwitchOffSaysIt() = runTest {
        coEvery { repository.previewsSettingSupport() } returns SUPPORT.copy(strictOptIn = false)
        settings.value = settings(PreviewsSettings(allowed = false))
        previews.value = PreviewsChangedPayload(enabled = false, reason = PreviewsResponse.REASON_STRICT_MODE)
        val vm = viewModel()
        runCurrent()
        assertEquals(OpenPreviewsContent.Strict, vm.uiState.value.open)

        // The user updated the agent and came back to the screen.
        coEvery { repository.previewsSettingSupport() } returns SUPPORT
        vm.refresh()
        runCurrent()
        assertEquals(OpenPreviewsContent.Hidden, vm.uiState.value.open)

        // The consent is given, but the relay is older.
        settings.value = settings(PreviewsSettings(allowed = true))
        runCurrent()
        assertEquals(OpenPreviewsContent.Strict, vm.uiState.value.open)
    }

    @Test
    fun anOpenPreview_namesItsSession_andIsOfAClosedSessionOnlyOnceTheAgentSentItsList() = runTest {
        previewsSwitchOn()
        previews.value = open(OF_LIVE_SESSION, OF_CLOSED_SESSION)
        // A list left over from before the reconnect.
        sessions.value = emptyList()
        val vm = viewModel()
        runCurrent()
        assertEquals(listOf(3000 to null, 5173 to null), vm.rows.map { it.port to it.session })

        sessions.value = listOf(LIVE_SESSION)
        sessionsSynced.value = true
        runCurrent()

        assertEquals(
            listOf(3000 to LIVE_SESSION.title, 5173 to PreviewCopy.SESSION_CLOSED),
            vm.rows.map { it.port to it.session },
        )
    }

    @Test
    fun stop_closesThePreviewOfAClosedSession_andKeepsTheOthers() = runTest {
        previewsSwitchOn()
        previews.value = open(OF_LIVE_SESSION, OF_CLOSED_SESSION)
        sessions.value = listOf(LIVE_SESSION)
        sessionsSynced.value = true
        coEvery { previewRepository.stop(any()) } answers {
            val id = firstArg<String>()
            previews.value = open(*previews.value!!.grants.filter { it.id != id }.toTypedArray())
        }
        val vm = viewModel()
        runCurrent()

        vm.stop(vm.rows.single { it.session == PreviewCopy.SESSION_CLOSED })
        runCurrent()

        assertEquals(listOf(OF_LIVE_SESSION.id), vm.rows.map { it.id })
        assertNull(vm.uiState.value.stoppingId)
        assertNull(vm.uiState.value.stopError)
    }

    @Test
    fun aRefusedStop_saysWhy_untilItsPreviewIsGone() = runTest {
        previewsSwitchOn()
        val vm = viewModel()
        val cases = listOf(
            ApiException(403, """{"detail":{"code":"secure_channel_required","message":"Use the secure channel."}}""") to
                PreviewCopy.SECURE_FIRST_SETTING,
            IOException("offline") to PreviewCopy.stopFailed(5173),
            // Closed already, from another device or by its time limit.
            ApiException(404, """{"detail":{"code":"grant_not_found","message":"This preview is already closed."}}""") to
                null,
        )

        for ((failure, text) in cases) {
            coEvery { previewRepository.stop(OF_CLOSED_SESSION.id) } throws failure
            previews.value = open(OF_LIVE_SESSION, OF_CLOSED_SESSION)
            runCurrent()
            vm.stop(vm.rows.last())
            runCurrent()
            assertEquals("$failure", text, vm.uiState.value.stopError)
            assertNull(vm.uiState.value.stoppingId)

            // A Stop whose answer was lost still closed the preview.
            previews.value = open(OF_LIVE_SESSION)
            runCurrent()
            assertNull("$failure", vm.uiState.value.stopError)
        }
    }

    @Test
    fun onceTheDeviceIsEncrypted_onlyTheSecureFirstErrorsGo() = runTest {
        previewsSwitchOn()
        previews.value = open(OF_LIVE_SESSION, OF_CLOSED_SESSION)
        val vm = viewModel()
        runCurrent()
        fun refuseBoth(failure: Exception): Pair<PreviewsSaveError, String?> {
            coEvery { repository.setPreviewsAllowed(false) } throws failure
            coEvery { previewRepository.stop(OF_CLOSED_SESSION.id) } throws failure
            vm.setAllowed(false)
            vm.stop(vm.rows.last())
            runCurrent()
            return vm.uiState.value.saveError to vm.uiState.value.stopError
        }

        val unencrypted =
            ApiException(403, """{"detail":{"code":"secure_channel_required","message":"Use the secure channel."}}""")
        assertEquals(
            PreviewsSaveError.SecureChannelRequired to PreviewCopy.SECURE_FIRST_SETTING,
            refuseBoth(unencrypted),
        )
        vm.onEncrypted()
        runCurrent()
        assertEquals(PreviewsSaveError.None, vm.uiState.value.saveError)
        assertNull(vm.uiState.value.stopError)

        val failed = PreviewsSaveError.Failed to PreviewCopy.stopFailed(5173)
        assertEquals(failed, refuseBoth(IOException("offline")))
        vm.onEncrypted()
        runCurrent()
        assertEquals(failed, vm.uiState.value.saveError to vm.uiState.value.stopError)
    }

    @Test
    fun aFailedRead_isUnreachable_untilTheListComes_andTheSwitchOffHidesIt() = runTest {
        previewsSwitchOn()
        coEvery { previewRepository.list(null) } throws IOException("offline")
        val vm = viewModel()
        runCurrent()
        assertEquals(OpenPreviewsContent.Unreachable, vm.uiState.value.open)

        previews.value = open(OF_CLOSED_SESSION)
        runCurrent()
        assertEquals(listOf(OF_CLOSED_SESSION.id), vm.rows.map { it.id })

        previews.value = PreviewsChangedPayload(enabled = false, reason = PreviewsResponse.REASON_PREVIEWS_OFF)
        runCurrent()
        assertEquals(OpenPreviewsContent.Hidden, vm.uiState.value.open)
    }

    private companion object {
        val SUPPORT = PreviewsSettingSupport(offered = true, strictOptIn = true)
        val LIVE_SESSION = SessionResponse(
            session_id = "s-live",
            state = "running",
            created_at = "2026-12-15T09:00:00Z",
            title = "Fix the header",
        )
        val OF_LIVE_SESSION = PreviewGrant(
            id = "g-live",
            port = 3000,
            session_id = LIVE_SESSION.session_id,
            created_at = "2026-12-15T10:00:00Z",
            expires_at = "2026-12-15T12:00:00Z",
        )
        val OF_CLOSED_SESSION = OF_LIVE_SESSION.copy(id = "g-orphan", port = 5173, session_id = "s-closed")
    }
}
