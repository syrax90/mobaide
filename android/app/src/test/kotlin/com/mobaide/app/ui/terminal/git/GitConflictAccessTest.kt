package com.mobaide.app.ui.terminal.git

import androidx.activity.ComponentActivity
import androidx.compose.material3.Text
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertTextContains
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performTextReplacement
import androidx.lifecycle.SavedStateHandle
import com.mobaide.app.data.network.ApiException
import com.mobaide.app.data.network.dto.GitConflictResponse
import com.mobaide.app.data.network.dto.GitRepoInfo
import com.mobaide.app.data.repository.GitRepository
import com.mobaide.app.data.securechannel.AgentSecurityState
import com.mobaide.app.data.securechannel.SecureRequestInterceptor
import com.mobaide.app.notifications.ForegroundSessionTracker
import com.mobaide.app.ui.securechannel.LocalSecureChannelBlock
import com.mobaide.app.ui.theme.MobaideTheme
import io.mockk.coEvery
import io.mockk.mockk
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/** The conflict resolver while the computer refuses this device, and after it takes the device again. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33], qualifiers = "w360dp-h800dp-xxhdpi")
class GitConflictAccessTest {

    @get:Rule
    val composeRule = createAndroidComposeRule<ComponentActivity>()

    private var block by mutableStateOf<AgentSecurityState?>(AgentSecurityState.NotEnrolled)

    private fun access(next: AgentSecurityState?) {
        block = next
        composeRule.waitForIdle()
    }

    @Test
    fun theFileLoadsByItselfOnceTheDeviceHasAccess_andALaterBlockKeepsTheDraft() {
        val path = "src/login.py"
        val repository = mockk<GitRepository> {
            coEvery { sessionConflict("s1", path) } answers {
                if (block != null) {
                    throw ApiException(503, """{"detail":"${SecureRequestInterceptor.NOT_ENROLLED_DETAIL}"}""")
                }
                GitConflictResponse(
                    path = path, code = "UU", state = GitRepoInfo.STATE_REBASING,
                    kind = GitConflictResponse.KIND_TEXT, content = "file", token = "t1",
                )
            }
        }
        val viewModel = GitConflictViewModel(
            SavedStateHandle(mapOf("sessionId" to "s1", "path" to path)),
            repository,
            ForegroundSessionTracker(),
        )
        composeRule.setContent {
            MobaideTheme(darkTheme = true) {
                CompositionLocalProvider(LocalSecureChannelBlock provides block) {
                    GitConflictScreen(
                        viewModel = viewModel,
                        onBack = {},
                        onClosed = {},
                        onViewDiff = {},
                        connectionNotice = { Text("access notice") },
                    )
                }
            }
        }

        composeRule.onNodeWithText("access notice").assertIsDisplayed()
        composeRule.onNodeWithTag(GIT_CONFLICT_ERROR_TAG).assertDoesNotExist()

        access(null)
        composeRule.onNodeWithTag(GIT_CONFLICT_EDITOR_TAG).assertTextContains("file")

        composeRule.onNodeWithTag(GIT_CONFLICT_EDITOR_TAG).performTextReplacement("my draft")
        access(AgentSecurityState.DeviceRemoved("3f1a"))
        composeRule.onNodeWithText("access notice").assertIsDisplayed()

        access(null)
        composeRule.onNodeWithTag(GIT_CONFLICT_EDITOR_TAG).assertTextContains("my draft")
    }
}
