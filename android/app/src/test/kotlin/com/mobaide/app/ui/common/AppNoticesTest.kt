package com.mobaide.app.ui.common

import androidx.activity.ComponentActivity
import androidx.compose.material3.SnackbarHost
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.LifecycleRegistry
import androidx.lifecycle.compose.LocalLifecycleOwner
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.emptyFlow
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33], qualifiers = "w360dp-h800dp-xxhdpi")
class AppNoticesTest {

    @get:Rule
    val composeRule = createAndroidComposeRule<ComponentActivity>()

    private class AppLifecycle : LifecycleOwner {
        val registry: LifecycleRegistry = LifecycleRegistry.createUnsafe(this)
        override val lifecycle: Lifecycle get() = registry
    }

    @Test
    fun downloadedUpdate_isOfferedOnEachReturnToTheForeground_andOnlyRestartInstallsIt() {
        val app = AppLifecycle().apply { registry.currentState = Lifecycle.State.RESUMED }
        val updateReady = MutableStateFlow(false)
        var installs = 0
        composeRule.setContent {
            CompositionLocalProvider(LocalLifecycleOwner provides app) {
                AppNotices(
                    notices = emptyFlow(),
                    updateReady = updateReady,
                    onInstallUpdate = { installs++ },
                ) {
                    SnackbarHost(LocalAppSnackbarHostState.current!!)
                }
            }
        }
        composeRule.onNodeWithText("Restart").assertDoesNotExist()

        updateReady.value = true
        composeRule.onNodeWithText("Restart").assertExists()
        composeRule.onNodeWithContentDescription("Dismiss").performClick()
        composeRule.onNodeWithText("Restart").assertDoesNotExist()
        assertEquals(0, installs)

        composeRule.runOnIdle { app.registry.currentState = Lifecycle.State.CREATED }
        composeRule.runOnIdle { app.registry.currentState = Lifecycle.State.RESUMED }
        composeRule.onNodeWithText("Restart").performClick()
        composeRule.waitForIdle()
        assertEquals(1, installs)
    }
}
