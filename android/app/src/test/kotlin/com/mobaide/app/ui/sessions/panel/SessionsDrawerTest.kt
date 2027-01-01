package com.mobaide.app.ui.sessions.panel

import androidx.activity.ComponentActivity
import androidx.compose.material3.DrawerState
import androidx.compose.material3.DrawerValue
import androidx.compose.material3.Text
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import com.mobaide.app.ui.theme.MobaideTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class SessionsDrawerTest {

    @get:Rule
    val composeRule = createAndroidComposeRule<ComponentActivity>()

    @Test
    fun back_closesTheOpenDrawer_insteadOfLeavingTheScreen() {
        val drawerState = DrawerState(DrawerValue.Open)
        composeRule.setContent {
            MobaideTheme {
                SessionsDrawer(drawerState = drawerState, drawerContent = { Text("Sessions") }) {}
            }
        }

        composeRule.runOnIdle { composeRule.activity.onBackPressedDispatcher.onBackPressed() }
        composeRule.waitForIdle()

        assertEquals(DrawerValue.Closed, drawerState.currentValue)
        assertFalse("back must not leave the screen", composeRule.activity.isFinishing)
    }
}
