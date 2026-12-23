package com.mobaide.app.ui.preview

import androidx.activity.ComponentActivity
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.lifecycle.SavedStateHandle
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.network.ApiException
import com.mobaide.app.data.network.dto.PreviewsChangedPayload
import com.mobaide.app.data.network.dto.PreviewsResponse
import com.mobaide.app.data.repository.AgentRepository
import com.mobaide.app.data.repository.PreviewRepository
import com.mobaide.app.data.securechannel.AgentSecurityState
import com.mobaide.app.data.securechannel.SecureRequestInterceptor
import com.mobaide.app.ui.securechannel.LocalSecureChannelBlock
import io.mockk.coEvery
import io.mockk.every
import io.mockk.mockk
import kotlinx.coroutines.flow.MutableStateFlow
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/** What a session screen offers of the previews while the computer refuses this device, and after it takes it again. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class PreviewAccessTest {

    @get:Rule
    val composeRule = createAndroidComposeRule<ComponentActivity>()

    private var block by mutableStateOf<AgentSecurityState?>(null)
    private lateinit var shown: PreviewUiState

    private fun <T> answer(value: T): T {
        if (block == null) return value
        throw ApiException(503, """{"detail":"${SecureRequestInterceptor.NOT_ENROLLED_DETAIL}"}""")
    }

    private fun setScreen(): PreviewViewModel {
        val repository = mockk<PreviewRepository> {
            every { state } returns MutableStateFlow(PreviewsChangedPayload(enabled = true))
            coEvery { relaySupported() } returns true
            coEvery { agentSupported() } answers { answer(true) }
            coEvery { list(any()) } answers { answer(PreviewsResponse(enabled = true)) }
        }
        val viewModel = PreviewViewModel(
            SavedStateHandle(mapOf("sessionId" to "s-1")),
            repository,
            mockk<AgentRepository> { every { observeAgents() } returns MutableStateFlow(emptyList()) },
            mockk<TokenStore> { every { getAgentId() } returns "a1b2c3d4e5f6" },
        )
        composeRule.setContent {
            CompositionLocalProvider(LocalSecureChannelBlock provides block) {
                shown = rememberPreviewState(viewModel)
            }
        }
        composeRule.waitForIdle()
        return viewModel
    }

    private fun access(next: AgentSecurityState?) {
        block = next
        composeRule.waitForIdle()
    }

    @Test
    fun aDeviceWithoutAccess_isOfferedNoPreview_andGetsThemByItselfOnceItHasAccess() {
        block = AgentSecurityState.NotEnrolled
        val viewModel = setScreen()
        assertEquals(PreviewUiState(), shown)

        access(null)
        assertTrue(shown.menuVisible)
        assertTrue(shown.linksOffered)

        // The computer removes the device while the sheet is open: the sheet must not cover the notice.
        viewModel.openSheet()
        composeRule.waitForIdle()
        assertEquals(PreviewSheetContent.Ready(emptyList(), emptyList()), shown.content)
        access(AgentSecurityState.DeviceRemoved("3f1a"))
        assertEquals(PreviewUiState(), shown)

        access(null)
        assertEquals(listOf(true, true, false), listOf(shown.menuVisible, shown.linksOffered, shown.sheetOpen))
    }
}
