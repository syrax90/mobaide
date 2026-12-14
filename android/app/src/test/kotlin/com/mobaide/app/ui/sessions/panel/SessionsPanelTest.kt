package com.mobaide.app.ui.sessions.panel

import androidx.activity.ComponentActivity
import androidx.compose.runtime.State
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.test.assert
import androidx.compose.ui.test.assertHasNoClickAction
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.assertIsSelected
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.isNotDisplayed
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTouchInput
import androidx.compose.ui.test.swipeDown
import com.mobaide.app.data.network.dto.SessionKind
import com.mobaide.app.data.network.dto.SessionResponse
import com.mobaide.app.data.network.dto.WorkspaceInfo
import com.mobaide.app.ui.theme.MobaideTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * The session screens' drawer: the agent → workspace → session tree, the
 * current-row rule (tap = close, not a self-switch), which actions reach the
 * connected agent and which another one, the folds, and the stop controls.
 * Stateless, so every test renders one [SessionsPanelUiState] and records the
 * callbacks.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33], qualifiers = "w360dp-h800dp-xxhdpi")
class SessionsPanelTest {

    @get:Rule
    val composeRule = createAndroidComposeRule<ComponentActivity>()

    private fun session(
        id: String,
        cwd: String? = null,
        title: String? = null,
        kind: SessionKind = SessionKind.Claude,
        state: String = "running",
    ): SessionResponse = SessionResponse(
        session_id = id,
        state = state,
        created_at = "2026-01-01T00:00:00Z",
        cwd = cwd,
        title = title,
        kind = kind,
    )

    private val workspaces = listOf(
        WorkspaceInfo(name = "app", path = "/p/app"),
        WorkspaceInfo(name = "api", path = "/p/api", order = 1),
    )

    private fun node(
        id: String,
        name: String,
        online: Boolean = true,
        current: Boolean = false,
        synced: Boolean = true,
        sessions: List<SessionResponse> = emptyList(),
        blockMessage: String? = null,
    ) = PanelAgentNode(
        agentId = id,
        name = name,
        online = online,
        current = current,
        synced = synced,
        blockMessage = blockMessage,
        sessions = sessions,
        groups = if (synced) groupSessionsByWorkspace(sessions, workspaces) else emptyList(),
    )

    private class Recorder {
        val selected = mutableListOf<String>()
        val opened = mutableListOf<String>()
        val stops = mutableListOf<String>()
        val creates = mutableListOf<Pair<String, String?>>()
        val toggles = mutableListOf<String>()
        val reveals = mutableListOf<String>()
        var closes = 0
    }

    private fun setPanel(
        state: SessionsPanelUiState,
        currentSessionId: String = "s1",
        departingSessionId: String? = null,
        open: Boolean = true,
    ): Recorder = setPanel(mutableStateOf(state), currentSessionId, departingSessionId, open)

    private fun setPanel(
        state: State<SessionsPanelUiState>,
        currentSessionId: String = "s1",
        departingSessionId: String? = null,
        open: Boolean = true,
    ): Recorder {
        val recorder = Recorder()
        composeRule.setContent {
            MobaideTheme(darkTheme = true) {
                SessionsPanel(
                    state = state.value,
                    currentSessionId = currentSessionId,
                    open = open,
                    onSelectSession = { recorder.selected += it },
                    onOpenOtherSession = { agentId, sessionId -> recorder.opened += "$agentId/$sessionId" },
                    onStopSession = { agentId, session -> recorder.stops += "$agentId/${session.session_id}" },
                    // The connected agent's "+" stays local; another agent's names it.
                    onCreateSession = { workspace -> recorder.creates += "local" to workspace },
                    onCreateOnOtherAgent = { agentId, workspace -> recorder.creates += agentId to workspace },
                    onToggleFold = { recorder.toggles += it },
                    onRevealGroup = { recorder.reveals += it },
                    onClose = { recorder.closes += 1 },
                    departingSessionId = departingSessionId,
                )
            }
        }
        return recorder
    }

    private val desktop = node(
        "a1", "desktop", current = true,
        sessions = listOf(
            session("s1", cwd = "/p/app", title = "fix: login"),
            session("s2", cwd = "/p/api", kind = SessionKind.Codex),
        ),
    )
    private val server = node("a3", "server", sessions = listOf(session("t1", cwd = "/p/app")))
    private val laptop = node("a2", "laptop", online = false, synced = false)
    private val tree = SessionsPanelUiState(agents = listOf(desktop, laptop, server))

    @Test
    fun aDepartingRow_isInert_whileTheOthersStayLive() {
        val recorder = setPanel(tree, currentSessionId = "s2", departingSessionId = "s1")

        // The stopped session's row lingers until the agent's push drops it;
        // reopening or re-stopping it would only reach a dead session.
        composeRule.onNodeWithTag(sessionsPanelRowTag("s1")).performClick()
        assertEquals(emptyList<String>(), recorder.selected)
        composeRule.onNodeWithTag(sessionsPanelStopTag("s1")).assertIsNotEnabled()
        composeRule.onNodeWithTag(sessionsPanelStopTag("s2")).assertIsEnabled()
        composeRule.onNodeWithTag(sessionsPanelRowTag("s2")).assertIsSelected()
    }

    @Test
    fun rows_switchOnThisAgent_closeOnTheCurrentOne_andOpenThroughASwitchOnAnother() {
        val recorder = setPanel(tree)

        composeRule.onNodeWithTag(sessionsPanelRowTag("s2")).performClick()
        assertEquals(listOf("s2"), recorder.selected)

        composeRule.onNodeWithTag(sessionsPanelRowTag("s1")).performClick()
        assertEquals("the current session must not be re-opened on top of itself", listOf("s2"), recorder.selected)
        assertEquals(1, recorder.closes)

        composeRule.onNodeWithTag(sessionsPanelRowTag("t1")).performClick()
        assertEquals(listOf("a3/t1"), recorder.opened)
        assertEquals(listOf("s2"), recorder.selected)
    }

    @Test
    fun anInFlightSwitch_labelsItsTarget_andFreezesEveryOtherAgentsActions() {
        val recorder = setPanel(tree.copy(switchingAgentId = "a3"))

        composeRule.onNodeWithTag(sessionsPanelAgentTag("a3")).assert(hasText("Connecting…", substring = true))
        composeRule.onNodeWithTag(sessionsPanelRowTag("t1")).assertIsNotEnabled().performClick()
        composeRule.onNodeWithTag(sessionsPanelAgentAddTag("a3")).assertIsNotEnabled().performClick()
        assertEquals("a second switch must not race the first", emptyList<String>(), recorder.opened)
        assertEquals(emptyList<Pair<String, String?>>(), recorder.creates)

        // This agent's own rows need no switch.
        composeRule.onNodeWithTag(sessionsPanelRowTag("s2")).assertIsEnabled()
    }

    @Test
    fun tree_offersNewSessionsOnOnlineAgents_andInTheirConfiguredWorkspacesOnly() {
        val recorder = setPanel(
            tree.copy(
                agents = listOf(
                    desktop.copy(
                        sessions = desktop.sessions + session("s3", cwd = "/elsewhere/tool"),
                        groups = groupSessionsByWorkspace(
                            desktop.sessions + session("s3", cwd = "/elsewhere/tool"),
                            workspaces,
                        ),
                    ),
                    laptop,
                    server,
                ),
                // `api` on a3 has no session: it waits under "Other workspaces", opened here.
                collapsed = setOf(sessionsPanelGroupFoldKey("a3", IDLE_GROUP_KEY)),
            ),
        )

        // An offline agent is a muted header: no fold, no "+".
        composeRule.onNodeWithTag(sessionsPanelAgentTag("a2")).assertIsNotEnabled().assert(hasText("Offline", substring = true))
        composeRule.onNodeWithTag(sessionsPanelAgentAddTag("a2")).assertDoesNotExist()

        composeRule.onNodeWithTag(sessionsPanelAgentAddTag("a1")).performClick()
        composeRule.onNodeWithTag(sessionsPanelGroupAddTag("a1", "w:api")).performClick()
        composeRule.onNodeWithTag(sessionsPanelGroupAddTag("a3", "w:app")).performClick()
        assertEquals(listOf("local" to null, "local" to "api", "a3" to "app"), recorder.creates)

        // A folder outside every workspace has no workspace to start in.
        composeRule.onNodeWithText("Other folders").assertIsDisplayed()
        composeRule.onNodeWithTag(sessionsPanelGroupAddTag("a1", OTHER_GROUP_KEY)).assertDoesNotExist()
        composeRule.onNodeWithTag(sessionsPanelGroupTag("a1", OTHER_GROUP_KEY)).assertIsEnabled()
        // An empty configured workspace, under the opened "Other workspaces",
        // still offers "+", but has nothing to fold: a plain label, not a disabled control.
        composeRule.onNodeWithTag(sessionsPanelGroupTag("a3", "w:api"))
            .assertHasNoClickAction()
            .assert(SemanticsMatcher.keyNotDefined(SemanticsProperties.Disabled))
        composeRule.onNodeWithTag(sessionsPanelGroupAddTag("a3", "w:api")).assertIsEnabled()
    }

    @Test
    fun folds_hideTheirRows_andReportTheirKeys() {
        val recorder = setPanel(tree.copy(collapsed = setOf("a3", sessionsPanelGroupFoldKey("a1", "w:api"))))

        composeRule.onNodeWithTag(sessionsPanelRowTag("t1")).assertDoesNotExist()
        composeRule.onNodeWithTag(sessionsPanelRowTag("s2")).assertDoesNotExist()
        composeRule.onNodeWithTag(sessionsPanelRowTag("s1")).assertIsDisplayed()

        composeRule.onNodeWithTag(sessionsPanelAgentTag("a3")).performClick()
        composeRule.onNodeWithTag(sessionsPanelGroupTag("a1", "w:api")).performClick()
        assertEquals(listOf("a3", "a1/w:api"), recorder.toggles)
        // The open drawer unfolds the group of the session on screen.
        assertEquals(listOf("w:app"), recorder.reveals)
    }

    @Test
    fun unsyncedAgents_readAsReconnectingOrConnecting_notAsEmpty() {
        setPanel(
            SessionsPanelUiState(
                agents = listOf(
                    node("a1", "desktop", current = true, synced = false),
                    node("a3", "server", synced = false),
                    node("a4", "nas", synced = false, blockMessage = "Paired with another account"),
                ),
            ),
        )

        composeRule.onNodeWithText("Reconnecting…").assertIsDisplayed()
        composeRule.onNodeWithText("Connecting…").assertIsDisplayed()
        composeRule.onNodeWithText("Paired with another account").assertIsDisplayed()
        composeRule.onNodeWithText("No active sessions").assertDoesNotExist()
    }

    @Test
    fun stopButton_showsOnlyForRunningOrStartingRows_andReportsItsAgentAndSession() {
        val recorder = setPanel(
            tree.copy(
                agents = listOf(
                    node(
                        "a1", "desktop", current = true,
                        sessions = listOf(
                            session("s1", cwd = "/p/app"),
                            session("s2", cwd = "/p/app", state = "starting"),
                            session("s3", cwd = "/p/app", state = "stopped"),
                        ),
                    ),
                    server,
                ),
            ),
        )

        composeRule.onNodeWithTag(sessionsPanelStopTag("s3")).assertDoesNotExist()

        composeRule.onNodeWithTag(sessionsPanelStopTag("s2")).assertIsEnabled().performClick()
        composeRule.onNodeWithTag(sessionsPanelStopTag("t1")).assertIsEnabled().performClick()
        assertEquals(listOf("a1/s2", "a3/t1"), recorder.stops)
        assertEquals("stop must not double as a switch or close", emptyList<String>(), recorder.selected)
        assertEquals(emptyList<String>(), recorder.opened)
        assertEquals(0, recorder.closes)
    }

    @Test
    fun anotherAgentsListArrivingAboveTheCurrentRow_bringsTheRowBackIntoView() {
        // The drawer opens while the agent above the connected one still
        // connects; its list arrives afterwards and pushes the row down the tree.
        val state = mutableStateOf(SessionsPanelUiState(agents = listOf(node("a3", "server", synced = false), desktop)))
        setPanel(state)
        composeRule.onNodeWithTag(sessionsPanelRowTag("s1")).assertIsDisplayed()

        state.value = SessionsPanelUiState(
            agents = listOf(node("a3", "server", sessions = (1..20).map { session("t$it", cwd = "/p/app") }), desktop),
        )

        composeRule.onNodeWithTag(sessionsPanelRowTag("s1")).assertIsDisplayed().assertIsSelected()
    }

    @Test
    fun aListArrivingAfterTheUserDraggedTheDrawer_doesNotPullTheListBackToTheCurrentRow() {
        val state = mutableStateOf(SessionsPanelUiState(agents = listOf(node("a3", "server", synced = false), desktop)))
        setPanel(state)
        composeRule.onNodeWithTag(sessionsPanelRowTag("s1")).assertIsDisplayed()

        composeRule.onNodeWithTag(SESSIONS_PANEL_TAG).performTouchInput { swipeDown() }
        state.value = SessionsPanelUiState(
            agents = listOf(node("a3", "server", sessions = (1..20).map { session("t$it", cwd = "/p/app") }), desktop),
        )

        assertTrue(
            "a user who dragged the list is heading elsewhere",
            composeRule.onNodeWithTag(sessionsPanelRowTag("s1")).isNotDisplayed(),
        )
        composeRule.onNodeWithTag(sessionsPanelAgentTag("a3")).assertIsDisplayed()
    }

    @Test
    fun theRevealedRow_landsCentred_soItsAgentAndWorkspaceHeadersStayInView() {
        // Long agents above and below the current row: a reveal that put the
        // row flush at the top edge would scroll its own headers out of view.
        setPanel(
            SessionsPanelUiState(
                agents = listOf(
                    node("a3", "server", sessions = (1..20).map { session("t$it", cwd = "/p/app") }),
                    desktop,
                    node("a4", "nas", sessions = (1..20).map { session("u$it", cwd = "/p/app") }),
                ),
            ),
        )

        composeRule.onNodeWithTag(sessionsPanelRowTag("s1")).assertIsDisplayed().assertIsSelected()
        composeRule.onNodeWithTag(sessionsPanelGroupTag("a1", "w:app")).assertIsDisplayed()
        composeRule.onNodeWithTag(sessionsPanelAgentTag("a1")).assertIsDisplayed()
    }

    @Test
    fun stopButton_isDisabledOnEveryRowWhileAStopIsInFlight() {
        val recorder = setPanel(tree.copy(stoppingSessionId = "s2"))

        composeRule.onNodeWithTag(sessionsPanelStopTag("s2")).assertIsNotEnabled().performClick()
        composeRule.onNodeWithTag(sessionsPanelStopTag("s1")).assertIsNotEnabled().performClick()
        composeRule.onNodeWithTag(sessionsPanelStopTag("t1")).assertIsNotEnabled().performClick()
        assertEquals("no stop may be requested while one is in flight", emptyList<String>(), recorder.stops)
    }
}
