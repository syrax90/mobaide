package com.mobaide.app.ui.navigation

import androidx.compose.animation.EnterTransition
import androidx.compose.animation.ExitTransition
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.hilt.navigation.compose.hiltViewModel
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.navigation.NavBackStackEntry
import androidx.navigation.NavController
import androidx.navigation.NavType
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.currentBackStackEntryAsState
import androidx.navigation.compose.rememberNavController
import androidx.navigation.navArgument
import com.mobaide.app.data.auth.SessionManager
import com.mobaide.app.data.repository.AgentSwitchCoordinator
import com.mobaide.app.data.repository.SwitchDestination
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import com.mobaide.app.ui.agents.AgentListScreen
import com.mobaide.app.ui.autoscan.AutoScanDetailScreen
import com.mobaide.app.ui.chat.ChatScreen
import com.mobaide.app.ui.common.LoadingIndicator
import com.mobaide.app.ui.common.pixel.PixelScaffold
import com.mobaide.app.ui.common.pixel.PixelTopBar
import com.mobaide.app.ui.connections.ConnectionsScreen
import com.mobaide.app.ui.devices.DevicesScreen
import com.mobaide.app.ui.login.ForgotPasswordScreen
import com.mobaide.app.ui.login.LoginScreen
import com.mobaide.app.ui.login.ResetPasswordScreen
import com.mobaide.app.ui.workspaces.WorkspacesScreen
import com.mobaide.app.ui.workspaces.git.GitScreen
import com.mobaide.app.ui.register.RegisterScreen
import com.mobaide.app.ui.register.VerifyEmailScreen
import com.mobaide.app.ui.sessions.CreateSessionScreen
import com.mobaide.app.ui.sessions.SessionListScreen
import com.mobaide.app.ui.securechannel.EnrolmentPromptHost
import com.mobaide.app.ui.securechannel.GetApprovalScreen
import com.mobaide.app.ui.securechannel.LocalEnrolmentPromptBlockers
import com.mobaide.app.ui.securechannel.LocalSecureChannelBlock
import com.mobaide.app.ui.securechannel.SecureChannelNoticeSection
import com.mobaide.app.ui.settings.AgentSettingsScreen
import com.mobaide.app.ui.settings.SettingsScreen
import com.mobaide.app.ui.support.SupportScreen
import com.mobaide.app.ui.templates.TemplatesScreen
import com.mobaide.app.ui.terminal.TerminalScreen
import com.mobaide.app.data.network.dto.GitDiffResponse
import com.mobaide.app.ui.terminal.git.GitChangesScreen
import com.mobaide.app.ui.terminal.git.GitConflictScreen
import com.mobaide.app.ui.terminal.git.GitConflictViewModel
import com.mobaide.app.ui.terminal.git.GitDiffScreen
import com.mobaide.app.ui.update.IncompatibleServerScreen

@Composable
fun AppNavigation(
    sessionManager: SessionManager,
    agentSwitchCoordinator: AgentSwitchCoordinator,
    deepLinkSessionId: StateFlow<String?> = MutableStateFlow<String?>(null),
    onDeepLinkConsumed: () -> Unit = {},
    onImmediateUpdate: () -> Unit = {},
) {
    val navController = rememberNavController()
    val authState by sessionManager.authState.collectAsStateWithLifecycle()
    val deepLink by deepLinkSessionId.collectAsStateWithLifecycle()

    // IncompatibleServer collapses the entire navigation graph onto the
    // upgrade screen. The user must update the app (via the Play Store deep
    // link) before any other route renders.
    val incompatible = authState as? SessionManager.AuthState.IncompatibleServer
    if (incompatible != null) {
        IncompatibleServerScreen(state = incompatible, onImmediateUpdate = onImmediateUpdate)
        return
    }

    val startDestination = when (sessionManager.authState.value) {
        SessionManager.AuthState.FullyConnected -> Routes.AGENT_LIST
        SessionManager.AuthState.UserOnly -> Routes.AGENT_LIST
        SessionManager.AuthState.Unauthenticated -> Routes.LOGIN
        is SessionManager.AuthState.IncompatibleServer -> Routes.INCOMPATIBLE_SERVER
    }

    // Track previous state to skip navigation on cold start; only react to actual transitions.
    var previousState by remember { mutableStateOf(sessionManager.authState.value) }
    LaunchedEffect(authState) {
        val current = authState
        when {
            current is SessionManager.AuthState.IncompatibleServer -> Unit
            current is SessionManager.AuthState.Unauthenticated
                && previousState !is SessionManager.AuthState.Unauthenticated -> {
                navController.navigate(Routes.LOGIN) {
                    popUpTo(0) { inclusive = true }
                    launchSingleTop = true
                }
            }
            current is SessionManager.AuthState.UserOnly
                && previousState is SessionManager.AuthState.FullyConnected -> {
                navController.navigate(Routes.AGENT_LIST) {
                    popUpTo(0) { inclusive = true }
                    launchSingleTop = true
                }
            }
        }
        previousState = current
    }

    // A tapped attention notification deep-links to its session's terminal.
    // Wait until FullyConnected so the SESSION_DETAIL route is reachable, then
    // consume so a recomposition / config-change doesn't re-navigate. It
    // replaces a session screen that is open, as the sessions drawer does:
    // `launchSingleTop` alone would keep that screen on its old session.
    LaunchedEffect(deepLink, authState) {
        val sessionId = deepLink ?: return@LaunchedEffect
        if (authState == SessionManager.AuthState.FullyConnected) {
            navController.navigate(Routes.sessionDetail(sessionId)) {
                popUpTo(Routes.SESSION_DETAIL) { inclusive = true }
                launchSingleTop = true
            }
            onDeepLinkConsumed()
        }
    }

    // An agent switch (agent list or the terminal's sessions drawer): the
    // disconnect above already reset the stack onto the agent list, so the new
    // agent's sessions list goes on top of it once the connection is back.
    val pendingDestination by agentSwitchCoordinator.pendingDestination.collectAsStateWithLifecycle()
    LaunchedEffect(pendingDestination, authState) {
        val destination = pendingDestination ?: return@LaunchedEffect
        if (authState != SessionManager.AuthState.FullyConnected) return@LaunchedEffect
        val route = when (destination) {
            SwitchDestination.Sessions, is SwitchDestination.CreateSession -> Routes.SESSION_LIST
            SwitchDestination.AgentSettings -> Routes.AGENT_SETTINGS
        }
        navController.navigate(route) {
            popUpTo(Routes.AGENT_LIST)
            launchSingleTop = true
        }
        // A "+" in the sessions panel: the wizard goes on top of the new
        // agent's list, so Back and a finished create land on that list.
        if (destination is SwitchDestination.CreateSession) {
            navController.navigate(Routes.createSession(destination.workspace))
        }
        // A tapped alert or panel row of this agent: its session goes on top of the list.
        agentSwitchCoordinator.pendingSessionId.value?.let { sessionId ->
            navController.navigate(Routes.sessionDetail(sessionId)) {
                launchSingleTop = true
            }
        }
        agentSwitchCoordinator.consumePendingDestination()
    }

    val openGetApproval: () -> Unit = {
        navController.navigate(Routes.GET_APPROVAL) { launchSingleTop = true }
    }
    val backStackEntry by navController.currentBackStackEntryAsState()
    val promptBlockers = LocalEnrolmentPromptBlockers.current

    NavHost(navController = navController, startDestination = startDestination) {
        composable(Routes.LOGIN) {
            LoginScreen(
                viewModel = hiltViewModel(),
                onLoginSuccess = {
                    // The whole stack: a sign-in screen left under the agent list
                    // would take the notice of the next forced sign-out.
                    navController.navigate(Routes.AGENT_LIST) {
                        popUpTo(0) { inclusive = true }
                    }
                },
                onVerificationRequired = { email ->
                    navController.navigate(Routes.verifyEmail(email))
                },
                onRegisterClick = {
                    navController.navigate(Routes.REGISTER)
                },
                onForgotPasswordClick = {
                    navController.navigate(Routes.FORGOT_PASSWORD)
                },
                onHelpSupportClick = {
                    navController.navigate(Routes.SUPPORT)
                },
            )
        }

        composable(Routes.FORGOT_PASSWORD) {
            ForgotPasswordScreen(
                viewModel = hiltViewModel(),
                onCodeSent = { email ->
                    navController.navigate(Routes.resetPassword(email))
                },
                onBack = { navController.popBackStack() },
            )
        }

        composable(
            route = Routes.RESET_PASSWORD,
            arguments = listOf(navArgument("email") { type = NavType.StringType }),
        ) { entry ->
            ResetPasswordScreen(
                email = entry.arguments?.getString("email").orEmpty(),
                viewModel = hiltViewModel(),
                onResetSuccess = {
                    navController.navigate(Routes.LOGIN) {
                        popUpTo(Routes.LOGIN) { inclusive = true }
                    }
                },
                onBack = { navController.popBackStack() },
            )
        }

        composable(Routes.REGISTER) {
            RegisterScreen(
                viewModel = hiltViewModel(),
                onRegisterSuccess = {
                    navController.navigate(Routes.AGENT_LIST) {
                        popUpTo(0) { inclusive = true }
                    }
                },
                onVerificationRequired = { email ->
                    navController.navigate(Routes.verifyEmail(email))
                },
                onLoginClick = {
                    navController.navigate(Routes.LOGIN) {
                        popUpTo(Routes.REGISTER) { inclusive = true }
                    }
                },
            )
        }

        composable(
            route = Routes.VERIFY_EMAIL,
            arguments = listOf(navArgument("email") { type = NavType.StringType }),
        ) { entry ->
            VerifyEmailScreen(
                email = entry.arguments?.getString("email").orEmpty(),
                viewModel = hiltViewModel(),
                onVerificationSuccess = {
                    navController.navigate(Routes.AGENT_LIST) {
                        popUpTo(0) { inclusive = true }
                    }
                },
                onChangeEmail = { navController.popBackStack() },
            )
        }

        composable(Routes.AGENT_LIST) {
            AgentListScreen(
                viewModel = hiltViewModel(),
                onAgentConnected = {
                    // Without this, re-entering from the agent list stacks a
                    // second SessionListViewModel whose auto-resume arms afresh
                    // and pushes another terminal on top.
                    navController.navigate(Routes.SESSION_LIST) {
                        launchSingleTop = true
                    }
                },
                onSettingsClick = {
                    navController.navigate(Routes.SETTINGS)
                },
                onAgentSettings = {
                    navController.navigate(Routes.AGENT_SETTINGS) {
                        launchSingleTop = true
                    }
                },
                onGetApproval = openGetApproval,
            )
        }

        composable(Routes.AGENT_SETTINGS) {
            AgentSettingsScreen(
                voiceViewModel = hiltViewModel(),
                keepAwakeViewModel = hiltViewModel(),
                antigravityKeyViewModel = hiltViewModel(),
                securityViewModel = hiltViewModel(),
                onBack = { navController.popBackStack() },
                onGetApproval = openGetApproval,
            )
        }

        composable(Routes.GET_APPROVAL) {
            GetApprovalScreen(
                viewModel = hiltViewModel(),
                onBack = { navController.popBackStack() },
            )
        }

        composable(Routes.SESSION_LIST) {
            SessionListScreen(
                viewModel = hiltViewModel(),
                onSessionClick = { sessionId ->
                    navController.navigate(Routes.sessionDetail(sessionId)) {
                        launchSingleTop = true
                    }
                },
                onCreateClick = {
                    navController.navigate(Routes.createSession())
                },
                onSettingsClick = {
                    navController.navigate(Routes.SETTINGS)
                },
                onWorkspacesClick = {
                    navController.navigate(Routes.WORKSPACES)
                },
                onAutoScanClick = { workspaceName ->
                    navController.navigate(Routes.autoScanDetail(workspaceName))
                },
                onCreateInWorkspace = { workspace ->
                    navController.navigate(Routes.createSession(workspace))
                },
                onBack = { navController.popBackStack() },
                connectionNotice = { SecureChannelNoticeSection(onGetApproval = openGetApproval) },
            )
        }

        composable(Routes.WORKSPACES) {
            WorkspacesScreen(
                viewModel = hiltViewModel(),
                onBack = { navController.popBackStack() },
                onOpenGit = { name ->
                    navController.navigate(Routes.gitManagement(name))
                },
                connectionNotice = { SecureChannelNoticeSection(onGetApproval = openGetApproval) },
            )
        }

        composable(
            route = Routes.GIT_MANAGEMENT,
            arguments = listOf(navArgument("workspaceName") { type = NavType.StringType }),
        ) { entry ->
            GitScreen(
                workspaceName = entry.arguments?.getString("workspaceName").orEmpty(),
                viewModel = hiltViewModel(),
                onBack = { navController.popBackStack() },
                connectionNotice = { SecureChannelNoticeSection(onGetApproval = openGetApproval) },
            )
        }

        composable(
            route = Routes.CREATE_SESSION,
            // Read by CreateSessionViewModel through its SavedStateHandle.
            arguments = listOf(
                navArgument("workspace") {
                    type = NavType.StringType
                    nullable = true
                    defaultValue = null
                },
            ),
        ) {
            CreateSessionScreen(
                viewModel = hiltViewModel(),
                workspacesViewModel = hiltViewModel(),
                onBack = { navController.popBackStack() },
                onSessionCreated = { sessionId ->
                    navController.navigateFromCreate(Routes.sessionDetail(sessionId))
                },
                onAutoScanStarted = { workspaceName ->
                    navController.navigateFromCreate(Routes.autoScanDetail(workspaceName))
                },
                // Pushed, not navigateFromCreate: Back returns to the wizard with its choices.
                onSetupSessionOpened = { sessionId ->
                    navController.navigate(Routes.sessionDetail(sessionId))
                },
                connectionNotice = { SecureChannelNoticeSection(onGetApproval = openGetApproval) },
            )
        }

        composable(
            route = Routes.SESSION_DETAIL,
            arguments = listOf(
                navArgument("sessionId") { type = NavType.StringType },
                navArgument("stopped") {
                    type = NavType.StringType
                    nullable = true
                    defaultValue = null
                },
            ),
            // A stop hand-off swaps terminals under an open drawer that both
            // screens draw identically; the default cross-fade would dim it.
            // The terminal's own fade-out/in carries the switch instead.
            enterTransition = {
                if (targetState.isStopHandOff()) EnterTransition.None else null
            },
            exitTransition = {
                if (targetState.isStopHandOff()) ExitTransition.None else null
            },
        ) { entry ->
            val routeViewModel: SessionRouteViewModel = hiltViewModel()
            val screenKind by routeViewModel.kind.collectAsStateWithLifecycle()
            val sessionId = entry.arguments?.getString("sessionId")
            val stoppedSessionId = entry.arguments?.getString("stopped")
            val onBack: () -> Unit = { navController.popBackStack() }
            // The session list is not always behind us — a notification tap
            // or a restored back stack can land here directly — so fall back
            // to navigating there when there is nothing to pop back to.
            val onSessionEnded: () -> Unit = {
                if (!navController.popBackStack(Routes.SESSION_LIST, false)) {
                    navController.navigate(Routes.SESSION_LIST) {
                        popUpTo(Routes.AGENT_LIST)
                        launchSingleTop = true
                    }
                }
            }
            val openGitChanges: (commit: Boolean, sync: Boolean, rebase: Boolean) -> Unit = { commit, sync, rebase ->
                sessionId?.let {
                    navController.navigate(Routes.sessionGitChanges(it, commit = commit, sync = sync, rebase = rebase))
                }
            }
            val onOpenGitBranches: (String) -> Unit = { name -> navController.navigate(Routes.gitManagement(name)) }
            // Replace, never stack: Back from the new session still returns
            // to the sessions list. `launchSingleTop` alone would keep this
            // entry (and its ViewModel, bound to the old session id).
            val onSwitchSession: (String) -> Unit = { id ->
                navController.navigate(Routes.sessionDetail(id)) {
                    popUpTo(Routes.SESSION_DETAIL) { inclusive = true }
                    launchSingleTop = true
                }
            }
            val onSwitchAfterStop: (String, String) -> Unit = { id, stopped ->
                navController.navigate(Routes.sessionDetail(id, stopped)) {
                    popUpTo(Routes.SESSION_DETAIL) { inclusive = true }
                    launchSingleTop = true
                }
            }
            val onCreateSession: (workspace: String?) -> Unit = { workspace ->
                navController.navigate(Routes.createSession(workspace))
            }
            val openAgentSettings: () -> Unit = {
                navController.navigate(Routes.AGENT_SETTINGS) { launchSingleTop = true }
            }
            val accessNotice: @Composable () -> Unit = {
                SecureChannelNoticeSection(onGetApproval = openGetApproval)
            }
            when (screenKind) {
                SessionScreenKind.Chat -> ChatScreen(
                    viewModel = hiltViewModel(),
                    voiceViewModel = hiltViewModel(),
                    stoppedSessionId = stoppedSessionId,
                    onBack = onBack,
                    onSessionEnded = onSessionEnded,
                    onOpenGitChanges = { openGitChanges(false, false, false) },
                    onOpenGitCommit = { openGitChanges(true, false, false) },
                    onOpenGitSync = { openGitChanges(false, true, false) },
                    onOpenGitBranches = onOpenGitBranches,
                    onOpenGitRebase = { openGitChanges(false, false, true) },
                    onSwitchSession = onSwitchSession,
                    onSwitchAfterStop = onSwitchAfterStop,
                    onCreateSession = onCreateSession,
                    connectionNotice = accessNotice,
                    onOpenAgentSettings = openAgentSettings,
                )
                SessionScreenKind.Terminal -> TerminalScreen(
                    viewModel = hiltViewModel(),
                    voiceViewModel = hiltViewModel(),
                    stoppedSessionId = stoppedSessionId,
                    onBack = onBack,
                    onSessionEnded = onSessionEnded,
                    onOpenGitChanges = { openGitChanges(false, false, false) },
                    onOpenGitCommit = { openGitChanges(true, false, false) },
                    onOpenGitSync = { openGitChanges(false, true, false) },
                    onOpenGitBranches = onOpenGitBranches,
                    onOpenGitRebase = { openGitChanges(false, false, true) },
                    onSwitchSession = onSwitchSession,
                    onSwitchAfterStop = onSwitchAfterStop,
                    onCreateSession = onCreateSession,
                    connectionNotice = accessNotice,
                    onOpenAgentSettings = openAgentSettings,
                )
                null -> SessionRouteLoading(onBack = onBack, notice = accessNotice)
            }
        }

        composable(
            route = Routes.SESSION_GIT_CHANGES,
            arguments = listOf(
                navArgument("sessionId") { type = NavType.StringType },
                navArgument("commit") { type = NavType.BoolType; defaultValue = false },
                navArgument("sync") { type = NavType.BoolType; defaultValue = false },
                navArgument("rebase") { type = NavType.BoolType; defaultValue = false },
            ),
        ) { entry ->
            val conflictMessage by entry.savedStateHandle
                .getStateFlow<String?>(Routes.RESULT_GIT_CONFLICT_MESSAGE, null)
                .collectAsStateWithLifecycle()
            GitChangesScreen(
                viewModel = hiltViewModel(),
                onBack = { navController.popBackStack() },
                onOpenDiff = { sessionId, row, scope ->
                    navController.navigate(
                        Routes.sessionGitDiff(sessionId, row.path, scope, row.orig_path),
                    )
                },
                onOpenConflict = { sessionId, path ->
                    navController.navigate(Routes.sessionGitConflict(sessionId, path))
                },
                resultMessage = conflictMessage,
                onResultMessageShown = {
                    entry.savedStateHandle[Routes.RESULT_GIT_CONFLICT_MESSAGE] = null
                },
                connectionNotice = { SecureChannelNoticeSection(onGetApproval = openGetApproval) },
            )
        }

        composable(
            route = Routes.SESSION_GIT_CONFLICT,
            arguments = listOf(
                navArgument("sessionId") { type = NavType.StringType },
                navArgument("path") { type = NavType.StringType; defaultValue = "" },
            ),
        ) {
            val viewModel: GitConflictViewModel = hiltViewModel()
            GitConflictScreen(
                viewModel = viewModel,
                onBack = { navController.popBackStack() },
                onClosed = { message ->
                    navController.previousBackStackEntry
                        ?.savedStateHandle
                        ?.set(Routes.RESULT_GIT_CONFLICT_MESSAGE, message)
                    navController.popBackStack()
                },
                onViewDiff = {
                    navController.navigate(
                        Routes.sessionGitDiff(
                            viewModel.sessionId,
                            viewModel.path,
                            GitDiffResponse.SCOPE_UNSTAGED,
                            null,
                        ),
                    )
                },
                connectionNotice = { SecureChannelNoticeSection(onGetApproval = openGetApproval) },
            )
        }

        composable(
            route = Routes.SESSION_GIT_DIFF,
            arguments = listOf(
                navArgument("sessionId") { type = NavType.StringType },
                navArgument("path") { type = NavType.StringType; nullable = true; defaultValue = null },
                navArgument("scope") { type = NavType.StringType; nullable = true; defaultValue = null },
                navArgument("origPath") { type = NavType.StringType; nullable = true; defaultValue = null },
            ),
        ) {
            GitDiffScreen(
                viewModel = hiltViewModel(),
                onBack = { navController.popBackStack() },
                connectionNotice = { SecureChannelNoticeSection(onGetApproval = openGetApproval) },
            )
        }

        composable(
            route = Routes.AUTO_SCAN_DETAIL,
            arguments = listOf(navArgument("workspaceName") { type = NavType.StringType }),
        ) { entry ->
            AutoScanDetailScreen(
                workspaceName = entry.arguments?.getString("workspaceName").orEmpty(),
                onBack = { navController.popBackStack() },
                viewModel = hiltViewModel(),
                connectionNotice = { SecureChannelNoticeSection(onGetApproval = openGetApproval) },
            )
        }

        composable(Routes.SETTINGS) {
            SettingsScreen(
                viewModel = hiltViewModel(),
                onBack = { navController.popBackStack() },
                onLogout = {
                    navController.navigate(Routes.LOGIN) {
                        popUpTo(0) { inclusive = true }
                    }
                },
                onManageConnections = {
                    navController.navigate(Routes.AGENT_LIST) {
                        popUpTo(Routes.AGENT_LIST) { inclusive = true }
                    }
                },
                onManageTemplates = {
                    navController.navigate(Routes.TEMPLATES)
                },
                onManageDevices = {
                    navController.navigate(Routes.DEVICES)
                },
                onOpenSupport = {
                    navController.navigate(Routes.SUPPORT)
                },
            )
        }

        composable(Routes.SUPPORT) {
            SupportScreen(
                viewModel = hiltViewModel(),
                onBack = { navController.popBackStack() },
            )
        }

        composable(Routes.TEMPLATES) {
            TemplatesScreen(
                viewModel = hiltViewModel(),
                onBack = { navController.popBackStack() },
            )
        }

        composable(Routes.DEVICES) {
            DevicesScreen(
                viewModel = hiltViewModel(),
                onBack = { navController.popBackStack() },
                onGetApproval = openGetApproval,
            )
        }

        composable(Routes.CONNECTIONS) {
            ConnectionsScreen(
                viewModel = hiltViewModel(),
                onBack = { navController.popBackStack() },
                onAddConnection = {
                    navController.navigate(Routes.LOGIN) {
                        popUpTo(Routes.SESSION_LIST)
                    }
                },
            )
        }
    }

    // Only over a home screen, never over a session, a pairing, an enrolment or an approval.
    EnrolmentPromptHost(
        allowed = authState != SessionManager.AuthState.Unauthenticated &&
            backStackEntry?.destination?.route in PROMPT_ROUTES &&
            promptBlockers.count == 0,
        onGetApproval = openGetApproval,
    )
}

/** The home screens after sign-in: the prompt "Encrypt this device" shows only over them. */
private val PROMPT_ROUTES = setOf(Routes.AGENT_LIST, Routes.SESSION_LIST)

/**
 * Leaves a finished create flow on `route` with the sessions list beneath it.
 * Normally that is a `popUpTo(SESSION_LIST)`; but the terminal's drawer can
 * open the create screen over a terminal that has no list beneath it (a
 * notification tap, a restored stack), where that pop would do nothing and
 * leave the used form and the old terminal behind the new screen. The list
 * is re-created first then, so Back behaves the same either way.
 */
private fun NavController.navigateFromCreate(route: String) {
    if (runCatching { getBackStackEntry(Routes.SESSION_LIST) }.isFailure) {
        navigate(Routes.SESSION_LIST) {
            popUpTo(Routes.AGENT_LIST)
            launchSingleTop = true
        }
    }
    navigate(route) {
        popUpTo(Routes.SESSION_LIST)
    }
}

private fun NavBackStackEntry.isStopHandOff(): Boolean =
    destination.route == Routes.SESSION_DETAIL && arguments?.getString("stopped") != null

/** Shown for the moment a cold-started session route needs to learn which screen it is. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun SessionRouteLoading(onBack: () -> Unit, notice: @Composable () -> Unit) {
    PixelScaffold(
        topBar = {
            PixelTopBar(
                title = {},
                navigationIcon = {
                    IconButton(onClick = onBack) {
                        Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back")
                    }
                },
            )
        },
    ) { padding ->
        Column(modifier = Modifier.padding(padding)) {
            notice()
            // A blocked computer opens no session: no endless spinner.
            if (LocalSecureChannelBlock.current == null) LoadingIndicator()
        }
    }
}
