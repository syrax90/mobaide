import StoreKit
import SwiftUI

/// Mirror of Android `AppNavigation`: the auth state picks the stack root
/// (unauthenticated → Login, otherwise AgentList), and `IncompatibleServer`
/// collapses the entire shell onto the upgrade takeover rendered
/// **outside** the `NavigationStack` — no route renders until the app is
/// updated.
struct RootView: View {
    @Environment(AuthStateModel.self) private var authStateModel
    @Environment(Router.self) private var router
    @Environment(DeepLinkCoordinator.self) private var deepLink
    @Environment(\.appContainer) private var container
    @Environment(\.requestReview) private var requestReview

    @State private var toast: ToastMessage?

    var body: some View {
        // Both notification-deep-link signals are observed above the root
        // switch: attached inside a branch, an error published while the
        // upgrade takeover is up would never be read, never be cleared, and
        // never fire again for the same message.
        Group {
            if case .incompatibleServer(let info) = authStateModel.state {
                IncompatibleServerScreen(info: info)
            } else if let container {
                stack.modifier(SecureAccessHost(container: container))
            } else {
                stack
            }
        }
        .toast($toast)
        .onChange(of: deepLink.switchError, initial: true) { _, newValue in
            if let newValue {
                toast = ToastMessage(text: newValue)
                deepLink.clearSwitchError()
            }
        }
        // StoreKit decides whether the sheet shows (at most 3 times a year,
        // never in TestFlight) and reports nothing back.
        .onChange(of: container?.reviewPromptCoordinator.requestCount) { _, _ in
            requestReview()
        }
        .onChange(of: deepLink.isSwitchingAgent, initial: true) { _, switching in
            // The switch clears the stack and takes a network round trip; say
            // so, or the wait on the agent list reads as another dead tap.
            if switching {
                toast = ToastMessage(text: "Connecting to agent…")
            }
        }
    }

    private var stack: some View {
        @Bindable var router = router
        return NavigationStack(path: $router.path) {
            rootScreen
                .navigationDestination(for: Route.self) { route in
                    destination(for: route)
                }
        }
        .onChange(of: authStateModel.state) { previous, next in
            // UIKit finishes this clear in a later layout pass, and SwiftUI
            // then writes the cleared stack back over any screen pushed before
            // that, leaving blank screens. So the clear is not animated, and
            // the coordinator pushes only once the root is back (`rootDidAppear`),
            // or after `DeepLinkCoordinator.rootWaitLimit` if it never reports.
            guard deepLink.isSwitchingAgent else {
                router.handleTransition(from: previous, to: next)
                return
            }
            var transaction = Transaction()
            transaction.disablesAnimations = true
            withTransaction(transaction) {
                router.handleTransition(from: previous, to: next)
            }
        }
    }

    @ViewBuilder
    private var rootScreen: some View {
        switch authStateModel.state {
        case .unauthenticated:
            LoginScreen()
                .onAppear { deepLink.rootDidAppear(.login) }
                .onDisappear { deepLink.rootDidDisappear(.login) }
        case .userOnly, .fullyConnected, .incompatibleServer:
            AgentListScreen(isRoot: true)
                .onAppear { deepLink.rootDidAppear(.agentList) }
                .onDisappear { deepLink.rootDidDisappear(.agentList) }
        }
    }

    @ViewBuilder
    private func destination(for route: Route) -> some View {
        switch route {
        case .login:
            LoginScreen()
        case .register:
            RegisterScreen()
        case .verifyEmail(let email):
            VerifyEmailScreen(email: email)
        case .agentList:
            AgentListScreen()
        case .sessionList:
            SessionListScreen()
        case .sessionDetail(let sessionId):
            SessionDetailScreen(sessionId: sessionId)
        case .createSession(let workspace):
            CreateSessionScreen(workspace: workspace)
        case .createAutoScan(let workspaceName):
            CreateSessionScreen(autoScanWorkspace: workspaceName)
        case .settings:
            SettingsScreen()
        case .agentSettings:
            AgentSettingsScreen()
        case .support:
            SupportScreen()
        case .autoScanDetail(let workspaceName):
            AutoScanDetailScreen(workspaceName: workspaceName)
        case .connections:
            ConnectionsScreen()
        case .workspaces:
            WorkspacesScreen()
        case .gitManagement(let workspaceName):
            GitScreen(workspaceName: workspaceName)
        case .sessionGitChanges(let sessionId, let commit, let sync, let rebase):
            GitChangesScreen(sessionId: sessionId, openCommit: commit, openSync: sync, openRebase: rebase)
        case .sessionGitDiff(let sessionId, let path, let scope, let origPath):
            GitDiffScreen(sessionId: sessionId, path: path, scope: scope, origPath: origPath)
        case .incompatibleServer:
            // Rendered outside the stack via the takeover above; the route
            // only exists for Android route-table parity.
            EmptyView()
        case .templates:
            TemplatesScreen()
        case .devices:
            DevicesScreen()
        case .forgotPassword:
            ForgotPasswordScreen()
        case .resetPassword(let email):
            ResetPasswordScreen(email: email)
        }
    }
}
