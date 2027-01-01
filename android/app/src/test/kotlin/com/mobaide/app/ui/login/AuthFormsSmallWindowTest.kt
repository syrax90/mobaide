package com.mobaide.app.ui.login

import androidx.activity.ComponentActivity
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import com.mobaide.app.data.auth.SessionManager
import com.mobaide.app.data.repository.AuthRepository
import com.mobaide.app.ui.register.RegisterScreen
import com.mobaide.app.ui.register.RegisterViewModel
import com.mobaide.app.ui.register.VerifyEmailScreen
import com.mobaide.app.ui.register.VerifyEmailViewModel
import io.mockk.every
import io.mockk.mockk
import kotlinx.coroutines.flow.MutableSharedFlow
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * The signed-out forms are taller than a small phone in landscape. The user
 * must be able to scroll to the last controls of each form and tap them.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33], qualifiers = "w568dp-h320dp-land-xhdpi")
class AuthFormsSmallWindowTest {

    @get:Rule
    val composeRule = createAndroidComposeRule<ComponentActivity>()

    private val authRepository: AuthRepository = mockk()
    private var taps = 0

    private fun assertReachable(label: String) {
        composeRule.onNodeWithText(label).performScrollTo().assertIsDisplayed()
    }

    private fun assertTappable(label: String) {
        assertReachable(label)
        composeRule.onNodeWithText(label).performClick()
        assertEquals(1, taps)
    }

    @Test
    fun login_scrollsToTheLastControls() {
        val sessionManager = mockk<SessionManager>(relaxUnitFun = true) {
            every { sessionEvents } returns MutableSharedFlow()
        }
        val viewModel = LoginViewModel(authRepository, sessionManager)
        composeRule.setContent {
            LoginScreen(viewModel, onLoginSuccess = {}, onHelpSupportClick = { taps++ })
        }

        assertReachable("Sign in with Google")
        assertTappable("Help & Support")
        assertReachable("Privacy policy")
    }

    @Test
    fun register_scrollsToTheLastControl() {
        val viewModel = RegisterViewModel(authRepository)
        composeRule.setContent {
            RegisterScreen(viewModel, onRegisterSuccess = {}, onLoginClick = { taps++ })
        }

        assertTappable("Already have an account? Sign in")
    }

    @Test
    fun verifyEmail_scrollsToTheLastControl() {
        val viewModel = VerifyEmailViewModel(authRepository)
        composeRule.setContent {
            VerifyEmailScreen("a@test.com", viewModel, onVerificationSuccess = {}, onChangeEmail = { taps++ })
        }

        assertTappable("Use a different email")
    }

    @Test
    fun forgotPassword_scrollsToTheLastControl() {
        val viewModel = ForgotPasswordViewModel(authRepository)
        composeRule.setContent {
            ForgotPasswordScreen(viewModel, onCodeSent = {}, onBack = { taps++ })
        }

        assertTappable("Back to sign in")
    }
}
