import SwiftUI

/// Sessions list (Android `SessionListScreen`), the real body for the
/// `sessionList` route. Cards render state + attention; the list auto-refreshes
/// from bus events and offers pull-to-refresh (a fresh server snapshot).
struct SessionListScreen: View {
    @Environment(\.appContainer) private var container

    var body: some View {
        if let container {
            SessionListContent(container: container)
        }
    }
}

private struct SessionListContent: View {
    @State private var model: SessionListModel
    @State private var toast: ToastMessage?
    @State private var pendingKill: SessionResponse?

    @Environment(Router.self) private var router

    private let reviewPrompt: ReviewPromptCoordinator
    private let container: AppContainer

    init(container: AppContainer) {
        self.container = container
        reviewPrompt = container.reviewPromptCoordinator
        _model = State(initialValue: SessionListModel(
            repository: container.sessionRepository,
            agentEventBus: container.agentEventBus,
            preferencesStore: container.preferencesStore,
            autoScanRepository: container.autoScanRepository,
            customAgentTypesRepository: container.customAgentTypesRepository
        ))
    }

    var body: some View {
        content
            .navigationTitle("Sessions")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button {
                        router.navigate(to: .createSession)
                    } label: {
                        Image(systemName: "plus")
                    }
                }
            }
            .safeAreaInset(edge: .top, spacing: 0) {
                SecureChannelBlockBanner(container: container)
            }
            .refreshable { await model.refresh() }
            .stopSessionConfirm(pending: $pendingKill, sessions: model.sessions) { session in
                SessionDisplay.dialogLabel(session, customTypeNames: model.customTypeNames)
            } onStop: { session, force, removeWorktree in
                Task { await model.deleteSession(session.session_id, force: force, removeWorktree: removeWorktree) }
            }
            // The flows of the prompt run on the agents list, as "Secure this computer" does.
            .enrolmentPrompt(
                container.enrolmentPrompt,
                on: .sessions,
                ready: router.path.last == .sessionList && pendingKill == nil,
                onFlow: { router.popToRoot() }
            )
            .toast($toast)
            .task { await model.observeSessions() }
            .task { await model.observeSessionsSynced() }
            .task { await model.observeEndedSessionNotices() }
            .task { await model.observeConnection() }
            .task { await model.observeScans() }
            .task { await model.observeCustomTypes() }
            .task { await reviewPrompt.sessionListShown() }
            .task {
                for await id in model.autoResumeEvents() {
                    router.navigate(to: .sessionDetail(sessionId: id))
                    model.clearAutoResume()
                }
            }
            .onChange(of: model.error) { _, newValue in
                if let newValue {
                    reviewPrompt.noteError()
                    toast = ToastMessage(text: newValue)
                    model.clearError()
                }
            }
            .onDisappear { model.endAutoResume() }
            .onChange(of: model.notice) { _, newValue in
                if let newValue {
                    toast = ToastMessage(text: newValue)
                    model.clearNotice()
                }
            }
    }

    @ViewBuilder
    private var content: some View {
        if model.sessions.isEmpty, model.activeScans.isEmpty {
            if container.connectedAgentSecureBlock != nil {
                // The computer is blocked: no connection will open, so the
                // list does not show a load that cannot end. The banner above
                // says why; the list can still be pulled to try again.
                ScrollView {
                    Color.clear.frame(height: 1)
                }
                .pixelScreenBackground()
            } else if model.isReconnecting {
                LoadingIndicator()
                    .pixelScreenBackground()
            } else {
                ScrollView {
                    PixelEmptyState("No active sessions", systemImage: "terminal")
                        .padding(16)
                }
                .pixelScreenBackground()
            }
        } else {
            List {
                if !model.activeScans.isEmpty {
                    Section(header: PixelSectionHeader("Active Auto Scans")) {
                        ForEach(model.activeScans, id: \.workspace_name) { scan in
                            AutoScanCard(
                                scan: scan,
                                onTap: { router.navigate(to: .autoScanDetail(workspaceName: scan.workspace_name)) },
                                onStop: { Task { await model.stopScan(scan.workspace_name) } }
                            )
                            .pixelCard()
                            .pixelListRow()
                        }
                    }
                }
                Section {
                    ForEach(model.sessions, id: \.session_id) { session in
                        Button {
                            router.navigate(to: .sessionDetail(sessionId: session.session_id))
                        } label: {
                            SessionCardRow(
                                session: session,
                                kindLabel: SessionDisplay.kindLabel(session, customTypeNames: model.customTypeNames)
                            ) { pendingKill = session }
                        }
                        .buttonStyle(.plain)
                        .pixelCard()
                        .pixelListRow()
                    }
                } header: {
                    if !model.activeScans.isEmpty, !model.sessions.isEmpty {
                        PixelSectionHeader("Sessions")
                    }
                }
            }
            .pixelList()
        }
    }
}

/// Web `.session-card`: status square, title / kind / cwd, attention chip,
/// and a stop control that is a sibling of the row's tap target.
private struct SessionCardRow: View {
    let session: SessionResponse
    let kindLabel: String
    let onStop: () -> Void

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        HStack(spacing: 12) {
            SessionStatusIndicator(session: session)

            VStack(alignment: .leading, spacing: 3) {
                Text(session.title ?? kindLabel)
                    .font(.body.weight(.semibold))
                    .foregroundStyle(colors.text)
                    .lineLimit(1)
                    .truncationMode(.tail)
                Text(kindLabel)
                    .font(.caption)
                    .foregroundStyle(colors.textMuted)
                if let cwd = session.cwd {
                    Text(cwd)
                        .font(.caption2)
                        .foregroundStyle(colors.textMuted)
                        .lineLimit(1)
                        .truncationMode(.head)
                }
            }

            Spacer()

            if let attention = SessionDisplay.statusChip(session) {
                PixelChip(attention.text, .status(attention.tone))
                    .fixedSize()
            }

            if SessionDisplay.canStop(session.state) {
                Button(action: onStop) {
                    Image(systemName: "stop.fill")
                        .foregroundStyle(colors.danger)
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("Stop session")
            }
        }
        .contentShape(Rectangle())
    }
}
