package com.mobaide.app.ui.settings

import androidx.activity.ComponentActivity
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import com.mobaide.app.data.local.PreferencesStore
import com.mobaide.app.data.repository.AuthRepository
import com.mobaide.app.data.securechannel.SecureOrders
import io.mockk.every
import io.mockk.mockk
import kotlinx.coroutines.flow.flowOf
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * [DeleteAccountDialog] on a small phone in landscape, where the first step is
 * taller than the dialog: the user must be able to scroll to the last choice.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33], qualifiers = "w568dp-h320dp-land-xhdpi")
class DeleteAccountDialogTest {

    @get:Rule
    val composeRule = createAndroidComposeRule<ComponentActivity>()

    @Test
    fun explainStep_scrollsToTheLastChoice() {
        val authRepository = mockk<AuthRepository>(relaxed = true) {
            every { getUserEmail() } returns "user@example.com"
        }
        val preferencesStore = mockk<PreferencesStore>(relaxed = true) {
            every { terminalDisplayMode } returns flowOf()
            every { terminalStaticColumns } returns flowOf()
        }
        val secureOrders = mockk<SecureOrders> {
            every { waitingOrders() } returns flowOf(emptyList())
        }
        val viewModel = SettingsViewModel(authRepository, preferencesStore, mockk(relaxed = true), secureOrders)
        viewModel.startDeleteAccount()
        composeRule.setContent {
            val uiState by viewModel.uiState.collectAsState()
            DeleteAccountDialog(uiState.deleteDialog, viewModel, onDismiss = {}, onSubmitted = {})
        }

        composeRule.onNodeWithText("Continue with Google").performScrollTo().assertIsDisplayed().performClick()

        composeRule.runOnIdle {
            assertTrue(viewModel.uiState.value.deleteDialog is DeleteAccountDialogState.ReAuthGoogle)
        }
    }
}
