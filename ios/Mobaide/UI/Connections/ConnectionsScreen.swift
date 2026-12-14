import Observation
import SwiftUI

/// Mirror of Android `ConnectionsScreen`: saved connection-profile switcher.
/// Switching disconnects the current agent, loads the stored profile's
/// credentials into `TokenStore`, and reconnects (the auth-state-bound event
/// buses tear down and rebuild themselves on the state transitions).
struct ConnectionsScreen: View {
    @Environment(\.appContainer) private var container

    var body: some View {
        if let container {
            ConnectionsContent(container: container)
        }
    }
}

private struct ConnectionsContent: View {
    @State private var model: ConnectionsModel
    @State private var confirmSignOut = false
    @State private var pendingRemoval: ConnectionStore.ConnectionProfile?
    private let keyring: SecureChannelKeyring
    private let orderQueue: SecureOrderQueue

    @Environment(Router.self) private var router
    @Environment(\.mobaideColors) private var colors

    init(container: AppContainer) {
        keyring = container.secureChannelKeyring
        orderQueue = container.secureOrderQueue
        _model = State(initialValue: ConnectionsModel(
            connectionStore: container.connectionStore,
            tokenStore: container.tokenStore,
            sessionManager: container.sessionManager,
            email: container.userIdentityStore.getUserEmail(),
            onSignOut: { [pushRegistration = container.pushRegistrationCoordinator] in
                pushRegistration.handleSignOut()
            }
        ))
    }

    var body: some View {
        Group {
            if model.profiles.isEmpty {
                PixelEmptyState("No saved connections", systemImage: "rectangle.2.swap")
                    .padding(16)
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
                    .pixelScreenBackground()
            } else {
                List {
                    ForEach(model.profiles, id: \.id) { profile in
                        profileRow(profile)
                            .pixelListRow()
                    }
                }
                .pixelList()
            }
        }
        .navigationTitle("Connections")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                // Saved profiles belong to the signed-in account, so another
                // account's connection needs a sign-out first; signing in
                // over a live session would mix two identities.
                Button {
                    confirmSignOut = true
                } label: {
                    Image(systemName: "plus")
                }
                .accessibilityLabel("Add connection")
            }
        }
        .confirmationDialog(
            "Log out to add an account?",
            isPresented: $confirmSignOut,
            titleVisibility: .visible
        ) {
            Button("Log out", role: .destructive) {
                Task { await model.signOut() }
            }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text(signOutMessage)
        }
        .confirmationDialog(
            "Remove connection?",
            isPresented: Binding(
                get: { pendingRemoval != nil },
                set: { if !$0 { pendingRemoval = nil } }
            ),
            titleVisibility: .visible,
            presenting: pendingRemoval
        ) { profile in
            Button("Remove", role: .destructive) { model.removeProfile(id: profile.id) }
            Button("Cancel", role: .cancel) {}
        } message: { profile in
            Text("Remove \u{201C}\(profile.label)\u{201D} from this device? You need to connect to the agent again to restore it.")
        }
        .onAppear { model.load() }
    }

    private func profileRow(_ profile: ConnectionStore.ConnectionProfile) -> some View {
        let isActive = profile.id == model.activeProfileId
        return HStack(spacing: 12) {
            Image(systemName: "cloud")
                .foregroundStyle(colors.textMuted)
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 8) {
                    Text(profile.label)
                        .font(.body.weight(.semibold))
                        .foregroundStyle(colors.text)
                    if isActive {
                        PixelChip("Active", .filled)
                    }
                }
                Text(subtitle(for: profile))
                    .font(.footnote)
                    .foregroundStyle(colors.textMuted)
            }
            Spacer()
            if !isActive {
                Button {
                    pendingRemoval = profile
                } label: {
                    Image(systemName: "trash")
                        .foregroundStyle(colors.danger)
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("Delete \(profile.label)")
            }
        }
        .pixelCard(selected: isActive)
        .contentShape(Rectangle())
        .onTapGesture {
            guard !isActive else { return }
            Task {
                await model.switchProfile(id: profile.id)
                // Deterministic landing spot: Android's conflated StateFlow
                // usually skips the intermediate userOnly emission, but the
                // iOS buffered streams may clear the path mid-switch — an
                // explicit pop lands the user on the new profile's agent list.
                router.popToRoot()
            }
        }
    }

    private var signOutMessage: String {
        let owner = model.email.map { "Saved connections belong to \($0)." } ?? "Saved connections belong to this account."
        let base = "\(owner) To connect with another account, log out first. Logging out removes the saved connections from this device."
        // Unreadable keys or queue count as none, as on the Settings screen.
        let waiting = keyring.userId.flatMap { try? orderQueue.allEntries(userId: $0).count } ?? 0
        guard (try? keyring.pinnedAgentKeys())?.isEmpty == false || waiting > 0 else { return base }
        let detail = "\(base) \(SecureChannelCopy.logoutDetail)"
        return WaitingOrdersCopy.signOutAddition(waiting).map { "\(detail)\n\n\($0)" } ?? detail
    }

    private func subtitle(for profile: ConnectionStore.ConnectionProfile) -> String {
        "Relay: \(profile.relayServerUrl ?? "unknown")"
    }
}

@MainActor
@Observable
final class ConnectionsModel {
    private(set) var profiles: [ConnectionStore.ConnectionProfile] = []
    private(set) var activeProfileId: String?

    private let connectionStore: ConnectionStore
    private let tokenStore: TokenStore
    let email: String?

    private let sessionManager: SessionManager
    private let onSignOut: @MainActor () -> Void

    init(
        connectionStore: ConnectionStore,
        tokenStore: TokenStore,
        sessionManager: SessionManager,
        email: String? = nil,
        onSignOut: @escaping @MainActor () -> Void = {}
    ) {
        self.connectionStore = connectionStore
        self.tokenStore = tokenStore
        self.sessionManager = sessionManager
        self.email = email
        self.onSignOut = onSignOut
        load()
    }

    func load() {
        profiles = connectionStore.listProfiles()
        activeProfileId = connectionStore.getActiveProfileId()
    }

    /// Android `switchProfile` parity, minus the explicit bus stop/start
    /// (iOS buses are bound to the auth state): disconnect the agent only —
    /// user identity stays — then activate and reconnect. A profile with
    /// incomplete credentials is left inactive instead of being marked
    /// connected with an empty `TokenStore`.
    func switchProfile(id: String) async {
        await sessionManager.agentDisconnect()
        connectionStore.activateProfile(id: id, tokenStore: tokenStore)
        if tokenStore.isLoggedIn() {
            await sessionManager.markAgentConnected()
        }
        load()
    }

    func removeProfile(id: String) {
        connectionStore.removeProfile(id: id)
        load()
    }

    /// Same order as `SettingsModel.logout`: the push-token clear snapshots
    /// the credentials the logout wipes. The router resets to the login root
    /// on the `.unauthenticated` transition.
    func signOut() async {
        onSignOut()
        await sessionManager.userLogout()
    }
}
