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
    @Environment(\.mobaideColors) private var colors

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
            customAgentTypesRepository: container.customAgentTypesRepository,
            autoResumeClaim: container.autoResumeClaim,
            agentId: container.tokenStore.getAgentId(),
            workspacesRepository: container.workspacesRepository,
            folds: container.sessionsPanelFolds,
            workspaceOrderSaves: container.workspaceOrderSaves
        ))
    }

    var body: some View {
        content
            .navigationTitle("Sessions")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                if model.reorderSection != nil {
                    ToolbarItem(placement: .topBarTrailing) {
                        if model.showReorder {
                            Button("Done") { model.setReordering(false) }
                                .fontWeight(.semibold)
                                .accessibilityIdentifier("session-list-reorder-done")
                        } else {
                            Button { model.setReordering(true) } label: {
                                Image(systemName: "arrow.up.arrow.down")
                            }
                            .accessibilityLabel("Reorder workspaces")
                            .accessibilityIdentifier("session-list-reorder")
                        }
                    }
                }
                ToolbarItem(placement: .topBarTrailing) {
                    Button {
                        router.navigate(to: .createSession())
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
            // The flows of the prompt run on the agents list.
            .enrolmentPrompt(
                container.enrolmentPrompt,
                on: .sessions,
                ready: router.path.last == .sessionList && pendingKill == nil
                    && container.secureChannelStatus.accessRequest == nil,
                onFlow: { router.popToRoot() }
            )
            .toast($toast)
            .task { await model.observeSessions() }
            .task { await model.observeSessionsSynced() }
            .task { await model.observeEndedSessionNotices() }
            .task { await model.observeConnection() }
            .task { await model.observeScans() }
            .task { await model.observeCustomTypes() }
            .task { await model.observeWorkspaces() }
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
        let (active, idle) = SessionsTree.splitIdle(model.groups)
        if model.showReorder, let section = model.reorderSection {
            TreeReorderList(sections: [section]) { _, ids in
                model.reorderWorkspaces(ids)
            }
        } else if model.sessions.isEmpty, model.activeScans.isEmpty, idle.isEmpty {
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
                if active.isEmpty {
                    Text("No active sessions")
                        .font(.callout)
                        .foregroundStyle(colors.textMuted)
                        .pixelListRow()
                }
                // The sessions panel's tree for this agent: the workspaces in
                // use, each with its sessions, then the rest folded away.
                ForEach(active, id: \.key) { group in
                    let foldKey = model.foldKey(group.key)
                    let expanded = !model.isCollapsed(foldKey)
                    Section {
                        groupHeader(group, expanded: expanded, foldKey: foldKey)
                            .pixelListRow()
                        if expanded {
                            ForEach(group.sessions, id: \.session_id) { session in
                                sessionCard(session)
                            }
                        }
                    }
                }
                if !idle.isEmpty {
                    let idleKey = model.foldKey(SessionsTree.idleGroupKey)
                    // Folded until the user opens it, unlike every other node.
                    let idleExpanded = model.isCollapsed(idleKey)
                    Section {
                        idleHeader(count: idle.count, expanded: idleExpanded, foldKey: idleKey)
                            .pixelListRow()
                        if idleExpanded {
                            ForEach(idle, id: \.key) { group in
                                if let workspace = group.workspace {
                                    idleWorkspaceRow(workspace)
                                        .pixelListRow()
                                }
                            }
                        }
                    }
                }
            }
            .pixelList()
        }
    }

    private func sessionCard(_ session: SessionResponse) -> some View {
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

    private func addButton(_ workspace: String, identifier: String) -> some View {
        TreeAddButton(label: "New session in \(workspace)", identifier: identifier) {
            router.navigate(to: .createSession(workspace: workspace))
        }
    }

    private func groupHeader(_ group: SessionGroup, expanded: Bool, foldKey: String) -> some View {
        HStack(spacing: 0) {
            Button {
                model.toggleFold(foldKey)
            } label: {
                TreeGroupLabel(
                    title: group.workspace ?? "Other folders",
                    count: group.sessions.count,
                    expanded: expanded
                )
            }
            .buttonStyle(.plain)
            .accessibilityValue(expanded ? "Expanded" : "Collapsed")
            .accessibilityIdentifier("session-list-group-\(group.key)")
            if group.configured, let workspace = group.workspace {
                addButton(workspace, identifier: "session-list-group-add-\(group.key)")
            }
        }
    }

    private func idleHeader(count: Int, expanded: Bool, foldKey: String) -> some View {
        Button {
            model.toggleFold(foldKey)
        } label: {
            TreeGroupLabel(title: "Other workspaces", count: count, expanded: expanded, muted: true)
        }
        .buttonStyle(.plain)
        .accessibilityValue(expanded ? "Expanded" : "Collapsed")
        .accessibilityIdentifier("session-list-idle")
    }

    /// A workspace with no session: its name and a "+", one level deeper.
    private func idleWorkspaceRow(_ workspace: String) -> some View {
        HStack(spacing: 0) {
            TreeGroupLabel(title: workspace, count: nil, expanded: nil)
            addButton(workspace, identifier: "session-list-idle-add-\(workspace)")
        }
        .padding(.leading, 22)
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
                Text(session.title.flatMap { $0.isBlank ? nil : $0 } ?? kindLabel)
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
