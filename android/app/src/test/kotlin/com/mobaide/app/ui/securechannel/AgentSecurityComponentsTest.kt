package com.mobaide.app.ui.securechannel

import androidx.activity.ComponentActivity
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import com.mobaide.app.data.securechannel.AgentSecurityState
import com.mobaide.app.data.securechannel.SecureChannelSnapshot
import com.mobaide.app.data.securechannel.stateOf
import com.mobaide.app.ui.chat.ReconnectingBanner
import com.mobaide.app.ui.terminal.ConnectionOverlay
import com.mobaide.app.ui.terminal.ConnectionState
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

    /** A changed key needs a pairing at the computer: an approval does not carry the new key. */
    @Test
    fun aDeviceThatLostItsAccess_seesBothWaysIn_butOnlyTheCodeForAChangedKey() {
        val pinned = SecureChannelSnapshot(ready = true, pins = mapOf("agent-1" to "aaaa bbbb"))
        val removed = pinned.copy(removed = setOf("agent-1"))
        val keyChanged = pinned.copy(keyChanged = setOf("agent-1"))
        var snapshot by mutableStateOf(removed)
        composeRule.setContent {
            SecureChannelNotice(
                state = snapshot.stateOf("agent-1", agentProtocolVersion = 9),
                onSecure = { actions += "secure" },
                onRetryKeys = { actions += "retry" },
                onGetApproval = { actions += "approval" },
            )
        }

        for (lost in listOf(
            removed,
            removed.copy(approvalPending = mapOf("agent-1" to "Pixel 8")),
            SecureChannelSnapshot(ready = true, otherAccount = setOf("agent-1")),
        )) {
            snapshot = lost
            composeRule.waitForIdle()
            actions.clear()

            composeRule.onNodeWithTag("agent_security_get_approval").performClick()
            composeRule.onNodeWithTag("agent_security_secure").performClick()

            assertEquals("$lost", listOf("approval", "secure"), actions)
        }

        snapshot = keyChanged
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("agent_security_get_approval").assertDoesNotExist()
        composeRule.onNodeWithTag("agent_security_secure").assertExists()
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

    @Test
    fun anOpenSession_showsTheNoticeInPlaceOfItsChip_forEveryStateThatBlocks() {
        val pinned = SecureChannelSnapshot(ready = true, pins = mapOf("agent-1" to "aaaa bbbb"))
        val blocks = listOf(
            SecureChannelSnapshot(ready = true),
            SecureChannelSnapshot(ready = true, keysUnreadable = true),
            SecureChannelSnapshot(ready = true, otherAccount = setOf("agent-1")),
            pinned.copy(removed = setOf("agent-1")),
            pinned.copy(removed = setOf("agent-1"), approvalPending = mapOf("agent-1" to "Pixel 8")),
            pinned.copy(approvalTickets = mapOf("agent-1" to "Pixel 8")),
            pinned.copy(keyChanged = setOf("agent-1")),
        ).map { it.stateOf("agent-1", agentProtocolVersion = 9) }
        var block by mutableStateOf<AgentSecurityState?>(null)
        var chat by mutableStateOf(false)
        composeRule.setContent {
            CompositionLocalProvider(LocalSecureChannelBlock provides block) {
                val notice = @Composable { SecureChannelNotice(state = block, onSecure = {}, onRetryKeys = {}) }
                if (chat) {
                    ReconnectingBanner(pill = true, notice = notice)
                } else {
                    ConnectionOverlay(state = ConnectionState.Reconnecting, notice = notice)
                }
            }
        }
        val chip = hasText("Reconnecting…", ignoreCase = true)

        for (screen in listOf(false, true)) {
            chat = screen
            block = null
            composeRule.waitForIdle()
            composeRule.onNode(chip).assertExists()

            for (state in blocks) {
                block = state
                composeRule.waitForIdle()
                composeRule.onNodeWithTag("secure_channel_notice").assertExists()
                composeRule.onNode(chip).assertDoesNotExist()
                composeRule.onAllNodesWithText(SecureChannelCopy.line(state), ignoreCase = true).assertCountEquals(1)
            }
        }
    }
}
