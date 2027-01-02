package com.mobaide.app.ui.agents

import android.content.ClipDescription
import android.content.ClipboardManager
import android.content.Context
import androidx.activity.ComponentActivity
import androidx.compose.material3.Surface
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.getOrNull
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertWidthIsAtLeast
import androidx.compose.ui.test.getBoundsInRoot
import androidx.compose.ui.test.getUnclippedBoundsInRoot
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isPopup
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.onRoot
import androidx.compose.ui.test.performClick
import androidx.compose.ui.unit.dp
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * UI smoke tests for the agent-list screen entry points. Composes the
 * extracted internal composables (`ScanQrFab`, `AgentListOverflowMenu`,
 * `EmptyAgentsState`, `InstallCommandsSheet`) directly so the tests stay
 * independent of the GMS code-scanner module (which is not available
 * under Robolectric).
 *
 * Robolectric SDK is pinned to 33 because Robolectric 4.13 has not yet
 * rolled SDK 35 jars; the project's `compileSdk = 35` is unaffected.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33], qualifiers = "w360dp-h800dp-xxhdpi")
class AgentListScreenTest {

    @get:Rule
    val composeRule = createAndroidComposeRule<ComponentActivity>()

    @Test
    fun installCommandCard_copyButton_writesNonSensitiveClipForLinuxMacos() {
        // Compose InstallCommandCard directly rather than via InstallCommandsSheet.
        // The sheet renders its content inside ModalBottomSheet's popup window,
        // and Robolectric's input dispatcher does not deliver Compose-test
        // synthetic clicks across popup boundaries — performClick() finds the
        // node (assertIsDisplayed succeeds) but the onClick lambda never runs.
        // The card uses the same copy code path that runs inside the sheet, so
        // this faithfully tests the end-to-end clipboard wire behavior. Reading
        // back primaryClip from the Activity's ClipboardManager and asserting
        // EXTRA_IS_SENSITIVE is absent proves `isSensitive = false`.
        composeRule.setContent {
            Surface {
                InstallCommandCard(
                    osLabel = "Linux / macOS",
                    command = INSTALL_COMMAND_LINUX_MACOS,
                )
            }
        }

        val clipboard = composeRule.activity
            .getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
        clipboard.clearPrimaryClip()

        composeRule.onNodeWithContentDescription("Copy Linux / macOS install command")
            .assertIsDisplayed()
            .performClick()

        val clip = clipboard.primaryClip
        assertNotNull("primaryClip should be populated after copy click", clip)
        assertEquals("Mobaide install command", clip!!.description.label.toString())
        assertEquals(INSTALL_COMMAND_LINUX_MACOS, clip.getItemAt(0).text.toString())
        val flaggedSensitive = clip.description.extras
            ?.getBoolean(ClipDescription.EXTRA_IS_SENSITIVE, false)
            ?: false
        assertFalse(
            "Install commands are public — EXTRA_IS_SENSITIVE must not be set",
            flaggedSensitive,
        )
    }

    @Test
    @GraphicsMode(GraphicsMode.Mode.NATIVE)
    fun installCommandCard_longCommand_keepsCopyButtonFullSizeOnScreen() {
        // The one-liner is wider than the 360dp screen in the monospace font;
        // it must scroll inside its own slot, not squeeze the copy button out.
        // NATIVE graphics: LEGACY measures text too narrow to overflow the row.
        composeRule.setContent {
            Surface {
                InstallCommandCard(
                    osLabel = "Linux / macOS",
                    command = INSTALL_COMMAND_LINUX_MACOS,
                )
            }
        }

        val rootRight = composeRule.onRoot().getBoundsInRoot().right
        val right = composeRule.onNodeWithContentDescription("Copy Linux / macOS install command")
            .assertIsDisplayed()
            .assertWidthIsAtLeast(40.dp)
            .getUnclippedBoundsInRoot()
            .right
        assertTrue("Copy button ends at $right, past the screen edge $rootRight", right <= rootRight)
    }

    /** The texts of every node that the user can press, from top to bottom. */
    private fun actions(): List<String> = composeRule.onAllNodes(hasClickAction()).fetchSemanticsNodes()
        .sortedBy { it.positionInRoot.y }
        .mapNotNull { node -> node.config.getOrNull(SemanticsProperties.Text)?.joinToString(" ") { it.text } }

    @Test
    fun anEmptyAccount_offersTheScanFirst_thenThePasteBox_andNoCodeToType() {
        var pastes = 0
        composeRule.setContent {
            Surface { EmptyAgentsState(onShowInstallClick = {}, onScanClick = {}, onPasteCodeClick = { pastes++ }) }
        }

        val actions = actions()
        assertEquals(listOf("Scan QR code", PASTE_CODE_INSTEAD), actions.takeLast(2))
        assertEquals("the install command is the only other action: $actions", 3, actions.size)
        composeRule.onNodeWithText(PASTE_CODE_INSTEAD).performClick()
        assertEquals(1, pastes)
    }

    @Test
    fun theMenu_offersThePasteBox_andTheInstallCommand_only() {
        var pastes = 0
        composeRule.setContent {
            Surface { AgentListOverflowMenu(onPasteCode = { pastes++ }, onShowInstall = {}) }
        }

        composeRule.onNode(hasClickAction()).performClick()

        composeRule.onAllNodes(hasClickAction() and hasAnyAncestor(isPopup())).assertCountEquals(2)
        composeRule.onNode(hasText("Paste", substring = true) and hasClickAction()).performClick()
        assertEquals(1, pastes)
    }

    @Test
    fun pairAgain_namesTheCommandAtTheComputer_andShowsNoToken() {
        composeRule.setContent { PairAgainDialog("workstation", onScan = {}, onPaste = {}, onDismiss = {}) }

        composeRule.onNodeWithText("mobaide-agent re-pair").assertExists()
        composeRule.onNodeWithTag("pair_again_paste").assertExists()
        composeRule.onNodeWithText("token", substring = true, ignoreCase = true).assertDoesNotExist()
    }
}
