package com.mobaide.app.ui.terminal.git

import android.app.Application
import android.window.OnBackInvokedCallback
import androidx.activity.ComponentActivity
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.assertIsFocused
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.performSemanticsAction
import androidx.test.core.app.ApplicationProvider
import com.mobaide.app.data.network.dto.GitCommitAuthor
import com.mobaide.app.data.repository.GitCapabilities
import com.mobaide.app.ui.theme.MobaideTheme
import com.mobaide.app.ui.workspaces.git.GIT_NEW_BRANCH_NAME_TAG
import com.mobaide.app.ui.workspaces.git.GitNewBranchSheet
import com.mobaide.app.ui.workspaces.git.NewBranchSheetState
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.shadows.ShadowDialog
import org.robolectric.util.ReflectionHelpers
import org.robolectric.util.ReflectionHelpers.ClassParameter

/**
 * The git sheets in their real sheet window, open from the first composition
 * as after an activity recreation. Robolectric delivers no touches to that
 * window, so the scrim is driven through its semantics action and Back through
 * the dialog. What each form shows is covered by the `Git*FormTest` classes.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33], qualifiers = "w360dp-h800dp-xxhdpi")
class GitSheetsTest {

    @get:Rule
    val composeRule = createAndroidComposeRule<ComponentActivity>()

    private var busy by mutableStateOf(false)
    private var dismissals by mutableStateOf(0)

    private fun open(sheet: @Composable (busy: Boolean, onDismiss: () -> Unit) -> Unit) {
        composeRule.setContent {
            MobaideTheme(darkTheme = true) {
                if (dismissals == 0) sheet(busy) { dismissals += 1 }
            }
        }
    }

    private fun top(tag: String): Float =
        composeRule.onNodeWithTag(tag).fetchSemanticsNode().positionInRoot.y

    /** Checks every frame: a sheet that drops and slides back ends where it started. */
    private fun setBusyWithoutMovingTheSheet(value: Boolean, tag: String) {
        val before = top(tag)
        composeRule.mainClock.autoAdvance = false
        composeRule.runOnUiThread { busy = value }
        repeat(40) { frame ->
            composeRule.mainClock.advanceTimeByFrame()
            assertEquals("frame $frame after busy = $value", before, top(tag))
        }
        composeRule.mainClock.autoAdvance = true
    }

    private fun tapScrim() {
        composeRule.onNodeWithContentDescription("Close sheet")
            .performSemanticsAction(SemanticsActions.OnClick)
        composeRule.waitForIdle()
    }

    private fun pressBack() {
        @Suppress("DEPRECATION")
        composeRule.runOnUiThread { ShadowDialog.getLatestDialog().onBackPressed() }
        composeRule.waitForIdle()
    }

    private fun assertOnlyClosesWhenIdle(tag: String) {
        val open = top(tag)
        setBusyWithoutMovingTheSheet(true, tag)

        tapScrim()
        assertEquals("scrim tap while busy", open, top(tag))
        pressBack()
        assertEquals("Back while busy", open, top(tag))
        assertEquals(0, dismissals)

        setBusyWithoutMovingTheSheet(false, tag)
        pressBack()
        assertEquals(1, dismissals)
    }

    private fun openCommitSheet() {
        val context = CommitContextState.Ready(GitCommitAuthor("Ada Lovelace", "ada@example.com"), head = null)
        open { busy, onDismiss ->
            GitCommitSheet(
                state = CommitSheetState(context = context, committing = busy),
                stagedCount = 1,
                onDismiss = onDismiss,
                onCommit = { _, _, _, _ -> },
            )
        }
    }

    @Test
    fun commitSheet_focusesItsSummary_andHoldsStillWhileCommitting() {
        openCommitSheet()

        composeRule.onNodeWithTag(GIT_COMMIT_SUMMARY_TAG).assertIsFocused()
        assertOnlyClosesWhenIdle(GIT_COMMIT_SUMMARY_TAG)
    }

    @Test
    fun aSheetRecreatedDuringItsRequest_closesOnBackAfterTheRequest() {
        busy = true
        openCommitSheet()

        composeRule.runOnUiThread { busy = false }
        composeRule.waitForIdle()
        pressBack()

        assertEquals(1, dismissals)
    }

    @Test
    fun newBranchSheet_focusesItsName_andHoldsStillWhileCreating() {
        open { busy, onDismiss ->
            GitNewBranchSheet(
                state = NewBranchSheetState(creating = busy),
                items = emptyList(),
                workspaceName = "alpha",
                onDismiss = onDismiss,
                onCreate = { _, _, _ -> },
            )
        }

        composeRule.onNodeWithTag(GIT_NEW_BRANCH_NAME_TAG).assertIsFocused()
        assertOnlyClosesWhenIdle(GIT_NEW_BRANCH_NAME_TAG)
    }

    @Test
    fun rebaseSheet_holdsStillWhileStarting() {
        open { busy, onDismiss ->
            GitRebaseSheet(
                state = RebaseSheetState(starting = busy),
                status = null,
                onDismiss = onDismiss,
                onRebase = {},
            )
        }

        assertOnlyClosesWhenIdle(GIT_REBASE_ONTO_FIELD_TAG)
    }

    @Test
    fun syncSheet_holdsStillWhileStarting() {
        openSyncSheet()

        assertOnlyClosesWhenIdle(gitSyncRowTag("fetch"))
    }

    /**
     * Android 16 sends Back only to the top registered callback, and Material3
     * registers its own for as long as the sheet is open.
     */
    @Test
    fun theSystemBackGesture_isSwallowedWhileBusy_thenClosesTheSheet() {
        ReflectionHelpers.callInstanceMethod<Unit>(
            ApplicationProvider.getApplicationContext<Application>().applicationInfo,
            "setEnableOnBackInvokedCallback",
            ClassParameter.from(Boolean::class.javaPrimitiveType, true),
        )
        busy = true
        openSyncSheet()
        val tag = gitSyncRowTag("fetch")
        val open = top(tag)

        invokeTopBackCallback()
        assertEquals("Back in a sheet opened busy", open, top(tag))

        composeRule.runOnUiThread { busy = false }
        composeRule.waitForIdle()
        composeRule.runOnUiThread { busy = true }
        invokeTopBackCallback()
        assertEquals("Back in a sheet that became busy", open, top(tag))
        assertEquals(0, dismissals)

        composeRule.runOnUiThread { busy = false }
        invokeTopBackCallback()
        assertEquals(1, dismissals)
    }

    private fun openSyncSheet() = open { busy, onDismiss ->
        GitSyncSheet(
            state = SyncSheetState(starting = busy),
            repo = null,
            capabilities = GitCapabilities(fetch = true, pull = true, push = true),
            banner = null,
            onDismiss = onDismiss,
            onStart = {},
            onCancelJob = {},
            onFollowUp = {},
        )
    }

    private fun invokeTopBackCallback() {
        composeRule.waitForIdle()
        composeRule.runOnUiThread {
            val dispatcher = ShadowDialog.getLatestDialog().window!!.decorView.findOnBackInvokedDispatcher()
            ReflectionHelpers.callInstanceMethod<OnBackInvokedCallback>(dispatcher, "getTopCallback").onBackInvoked()
        }
        composeRule.waitForIdle()
    }
}
