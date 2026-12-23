package com.mobaide.app.ui.securechannel

import androidx.activity.ComponentActivity
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import com.mobaide.app.data.securechannel.AgentSecurityState
import com.mobaide.app.data.securechannel.SecureChannelSnapshot
import com.mobaide.app.data.securechannel.stateOf
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * What a device sees that the computer does not accept, and what an open
 * screen does when the computer accepts it.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class AgentSecurityComponentsTest {

    @get:Rule
    val composeRule = createAndroidComposeRule<ComponentActivity>()

    private val actions = mutableListOf<String>()

    private fun top(tag: String): Float = composeRule.onNodeWithTag(tag).fetchSemanticsNode().positionInRoot.y

    @Test
    fun aDeviceThatIsNotEnrolled_seesTheSameTwoWaysIn_theApprovalFirst_onlineAndOffline() {
        var online by mutableStateOf(true)
        composeRule.setContent {
            SecureChannelNotice(
                state = SecureChannelSnapshot(ready = true).stateOf("agent-1", agentProtocolVersion = 9, online = online),
                onSecure = { actions += "secure" },
                onRetryKeys = { actions += "retry" },
                onGetApproval = { actions += "approval" },
            )
        }

        for (reachable in listOf(true, false)) {
            online = reachable
            composeRule.waitForIdle()
            actions.clear()

            composeRule.onNodeWithText("This computer accepts only encrypted devices.").assertExists()
            composeRule.onNodeWithText("mobaide-agent devices add", substring = true).assertExists()
            composeRule.onNodeWithText("Approve from another device").performClick()
            composeRule.onNodeWithText("Secure this computer").performClick()

            assertEquals("online=$reachable", listOf("approval", "secure"), actions)
            assertTrue("online=$reachable", top("agent_security_get_approval") < top("agent_security_secure"))
        }
    }

    @Test
    fun theSteps_leadWithTheApproval_thenTheCommand_andTakeAPastedCode() {
        composeRule.setContent {
            SecureStepsDialog(
                state = AgentSecurityState.NotEnrolled,
                onScan = { actions += "scan" },
                onDismiss = {},
                onGetApproval = { actions += "approval" },
                onPaste = { actions += "paste" },
            )
        }

        composeRule.onNodeWithText("mobaide-agent devices add", substring = true).assertExists()
        assertTrue(top("secure_steps_get_approval") < top("secure_steps_paste"))
        composeRule.onNodeWithTag("secure_steps_get_approval").performClick()
        composeRule.onNodeWithTag("secure_steps_paste").performClick()
        composeRule.onNodeWithText("Scan code").performClick()

        assertEquals(listOf("approval", "paste", "scan"), actions)
    }

    @Test
    fun anOpenScreen_loadsAgainOnce_whenTheComputerAcceptsThisDevice_andNotOnItsFirstShow() {
        var block by mutableStateOf<AgentSecurityState?>(null)
        composeRule.setContent {
            CompositionLocalProvider(LocalSecureChannelBlock provides block) {
                OnAccessRestored { actions += "load" }
            }
        }
        composeRule.waitForIdle()
        assertEquals("nothing was refused", emptyList<String>(), actions)

        block = AgentSecurityState.NotEnrolled
        composeRule.waitForIdle()
        // The approval is on its way: the computer still refuses this device.
        block = AgentSecurityState.ApprovalPending("aaaa bbbb", "Pixel 8")
        composeRule.waitForIdle()
        assertEquals(emptyList<String>(), actions)

        block = null
        composeRule.waitForIdle()
        assertEquals(listOf("load"), actions)
    }
}
