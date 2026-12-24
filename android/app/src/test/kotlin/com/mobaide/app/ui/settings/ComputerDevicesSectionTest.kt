package com.mobaide.app.ui.settings

import androidx.activity.ComponentActivity
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.assertIsOff
import androidx.compose.ui.test.assertIsOn
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/** The strict mode switch of [ComputerDevicesSection]: a device turns it on, and only the computer turns it off. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class ComputerDevicesSectionTest {

    @get:Rule
    val composeRule = createAndroidComposeRule<ComponentActivity>()

    private val switch = "computer_devices_strict_mode"
    private val offCommand = "mobaide-agent mode compatible"

    @Test
    fun strictMode_canBeTurnedOn_andNeverOff_andThenNamesTheCommandAtTheComputer() {
        var strict by mutableStateOf(false)
        var asked = 0
        composeRule.setContent {
            ComputerDevicesSection(
                state = ComputerDevicesUiState(
                    visible = true,
                    content = ComputerDevicesContent.Loaded(emptyList(), allowBrowsers = true, strictMode = strict),
                ),
                onRetry = {},
                onAskRemove = {},
                onConfirmRemove = {},
                onDismissRemove = {},
                onAllowBrowsersChange = {},
                onApprove = {},
                onAskStrictMode = { asked++ },
                onStrictRefuseBrowsersChange = {},
                onConfirmStrictMode = {},
                onDismissStrictMode = {},
            )
        }

        composeRule.onNodeWithTag(switch).assertIsOff().assertIsEnabled()
        composeRule.onNodeWithText(offCommand, substring = true).assertDoesNotExist()
        composeRule.onNodeWithTag(switch).performClick()
        assertEquals(1, asked)

        strict = true
        composeRule.onNodeWithTag(switch).assertIsOn().assertIsNotEnabled()
        composeRule.onNodeWithText(offCommand, substring = true).assertExists()
        composeRule.onNodeWithTag(switch).performClick()
        assertEquals(1, asked)
    }
}
