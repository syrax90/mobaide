package com.mobaide.app.ui.agents

import androidx.activity.ComponentActivity
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.network.dto.AgentSummaryResponse
import com.mobaide.app.data.repository.AgentRepository
import io.mockk.coEvery
import io.mockk.coVerify
import io.mockk.mockk
import kotlinx.coroutines.CompletableDeferred
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * UI tests for [RemoveAgentDialog]'s uninstall option: offered only when this
 * device can order it, checked by default, and what the confirm button reports
 * is the checkbox state at the moment of the click. In every other case the
 * dialog names the command to run on the computer.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class RemoveAgentDialogTest {

    @get:Rule
    val composeRule = createAndroidComposeRule<ComponentActivity>()

    private val checkboxTag = "remove_agent_uninstall_checkbox"
    private val commandTag = "remove_agent_uninstall_command"
    private val confirmed = mutableListOf<Boolean>()

    private fun setContent(canUninstall: Boolean, working: Boolean = false, error: String? = null) {
        composeRule.setContent {
            RemoveAgentDialog(
                state = AgentRemovalState("a-1", "workstation", canUninstall, working, error),
                onConfirm = { confirmed += it },
                onDismiss = {},
            )
        }
    }

    @Test
    fun aComputerThatTakesTheOrder_confirmsWithUninstallByDefault_andNamesNoCommand() {
        setContent(canUninstall = true)

        composeRule.onNodeWithTag(checkboxTag).assertExists()
        composeRule.onNodeWithTag(commandTag).assertDoesNotExist()
        composeRule.onNodeWithTag("remove_agent_confirm").performClick()

        assertEquals(listOf(true), confirmed)
    }

    @Test
    fun uncheckingTheOption_confirmsPlainRemoval_andNamesTheCommand() {
        setContent(canUninstall = true)

        composeRule.onNodeWithTag(checkboxTag).performClick()
        composeRule.onNodeWithTag(commandTag).assertExists()
        composeRule.onNodeWithTag("remove_agent_confirm").performClick()

        assertEquals(listOf(false), confirmed)
    }

    @Test
    fun aComputerThatDoesNotTakeTheOrder_hasNoOption_namesTheCommand_andConfirmsPlainRemoval() {
        setContent(canUninstall = false)

        composeRule.onNodeWithTag(checkboxTag).assertDoesNotExist()
        composeRule.onNodeWithText("mobaide-agent uninstall").assertExists()
        composeRule.onNodeWithTag("remove_agent_confirm").performClick()

        assertEquals(listOf(false), confirmed)
    }

    private fun computer(online: Boolean) =
        listOf(AgentSummaryResponse(agent_id = "a-1", name = "workstation", online = online, created_at = "t"))

    @Test
    fun aComputerThatGoesOffline_losesTheOption_andGetsItBackWhenItReturns() {
        var agents by mutableStateOf(computer(online = true))
        val asked = AgentRemovalState("a-1", "workstation", canUninstall = true)
        composeRule.setContent {
            RemoveAgentDialog(state = asked.against(agents), onConfirm = { confirmed += it }, onDismiss = {})
        }
        composeRule.onNodeWithTag(checkboxTag).assertExists()

        agents = computer(online = false)
        composeRule.onNodeWithTag(checkboxTag).assertDoesNotExist()
        composeRule.onNodeWithTag(commandTag).assertExists()
        composeRule.onNodeWithTag("remove_agent_confirm").performClick()

        agents = computer(online = true)
        composeRule.onNodeWithTag(checkboxTag).assertExists()
        composeRule.onNodeWithTag("remove_agent_confirm").performClick()

        assertEquals(listOf(false, true), confirmed)
    }

    @Test
    fun against_aRunningRemoval_keepsWhatWasAsked_andAComputerThatLeftTheAccountTakesNoOrder() {
        // A computer that uninstalls itself goes offline before the removal ends.
        val asked = AgentRemovalState("a-1", "workstation", canUninstall = true)
        val running = asked.copy(working = true)

        assertEquals(running, running.against(computer(online = false)))
        assertEquals(asked.copy(canUninstall = false), asked.against(emptyList()))
        val other = computer(online = true).map { it.copy(agent_id = "a-2") }
        assertEquals(asked.copy(canUninstall = false), asked.against(other))
    }

    @Test
    fun theRemovalOfAComputerThatWentOffline_doesNotSayThatItUninstalls() {
        val agentRepository = mockk<AgentRepository>()
        val removed = CompletableDeferred<Unit>()
        coEvery { agentRepository.deleteAgent("a-1") } coAnswers { removed.await() }
        val removals = AgentRemovals(agentRepository, mockk<TokenStore>(relaxed = true), mockk(), mockk(), mockk())
        var agents by mutableStateOf(computer(online = true))
        removals.ask("a-1", "workstation", canUninstall = true)
        composeRule.setContent {
            val state by removals.state.collectAsState()
            state?.let { RemoveAgentDialog(it.against(agents), onConfirm = removals::confirm, onDismiss = {}) }
        }
        composeRule.waitForIdle()

        agents = computer(online = false)
        composeRule.onNodeWithTag("remove_agent_confirm").performClick()
        composeRule.waitForIdle()

        coVerify(exactly = 1) { agentRepository.deleteAgent("a-1") }
        composeRule.onNodeWithTag("remove_agent_confirm").assertIsNotEnabled()
        composeRule.onNodeWithText("Uninstalling Mobaide from the computer…").assertDoesNotExist()
        composeRule.onNodeWithText("Removing…").assertExists()
        removed.complete(Unit)
    }

    @Test
    fun whileTheRemovalRuns_nothingCanBePressedAgain() {
        setContent(canUninstall = true, working = true)

        composeRule.onNodeWithText("Uninstalling Mobaide from the computer…").assertExists()
        composeRule.onNodeWithTag("remove_agent_confirm").assertIsNotEnabled()
        composeRule.onNodeWithTag(checkboxTag).assertIsNotEnabled()
    }

    @Test
    fun aFailedOrder_showsItsReason_andTheUserCanTryAgain() {
        setContent(canUninstall = true, error = "Mobaide was not uninstalled.")

        composeRule.onNodeWithTag("remove_agent_error").assertIsDisplayed()
        composeRule.onNodeWithTag("remove_agent_confirm").performClick()

        assertEquals(listOf(true), confirmed)
    }
}
