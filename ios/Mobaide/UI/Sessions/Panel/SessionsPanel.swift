import SwiftUI

/// The terminal's left drawer: a tree of the account's agents with their
/// sessions by workspace, the workspaces with no session folded under "Other
/// workspaces". Stateless apart from the model: the host owns open/closed and
/// navigation. `departingSessionId` is a stopped session whose row may still
/// be listed: dimmed and inert, as is a stop in flight.
struct SessionsPanel: View {
    let model: SessionsPanelModel
    let currentSessionId: String
    var departingSessionId: String?
    /// The drawer shows: the on-screen row is brought into view when it opens.
    let isOpen: Bool
    /// The agent a drawer-started switch is connecting to, if any.
    let switchingAgentId: String?
    /// A session of the connected agent.
    let onSelectSession: (String) -> Void
    /// A session of another agent: the host connects to that agent first.
    let onOpenOtherSession: (_ agentId: String, _ sessionId: String) -> Void
    let onStopSession: (_ agentId: String, _ session: SessionResponse) -> Void
    /// The "+" of the connected agent (no workspace) or of one of its workspaces.
    let onCreateSession: (_ workspace: String?) -> Void
    /// The "+" of another agent or of one of its workspaces: the host
    /// connects to that agent first.
    let onCreateOnOtherAgent: (_ agentId: String, _ workspace: String?) -> Void
    let onClose: () -> Void

    @Environment(\.mobaideColors) private var colors
    /// The user scrolled the tree since the drawer opened: they are heading
    /// elsewhere, so a list that arrives later no longer pulls it back.
    @State private var draggedSinceOpen = false
    /// Another agent's list arrived while the drawer shows: the row is
    /// centred again once the tree's rows stop changing.
    @State private var recentreOnSettle = false

    /// How long the selection frame takes to move, and a stopped row to fade out.
    static let selectionAnimation = Animation.easeInOut(duration: 0.25)
    /// Longer than `selectionAnimation`, which also inserts the rows.
    static let settleDelay = Duration.milliseconds(350)

    var body: some View {
        VStack(spacing: 0) {
            header
            PixelDivider()
            if model.showReorder {
                TreeReorderList(sections: model.reorderSections, error: model.reorderError) { sectionId, ids in
                    model.reorder(sectionId: sectionId, ids: ids)
                }
            } else {
                tree
            }
        }
        .onChange(of: currentSessionId, initial: true) { _, id in
            model.reveal(sessionId: id)
        }
        .accessibilityIdentifier("sessions-panel")
    }

    private var tree: some View {
        let rows = model.rows(departingSessionId: departingSessionId)
        return ScrollViewReader { proxy in
            ScrollView {
                // Not lazy: a lazy stack re-estimates row heights when rows
                // change during a scroll and can loop its layout forever.
                VStack(alignment: .leading, spacing: 8) {
                    ForEach(rows) { row in
                        rowView(row)
                    }
                }
                .padding(EdgeInsets(top: 4, leading: 12, bottom: 16, trailing: 12))
                // A stopped row fades out and its neighbours close the gap; a
                // fold, the selection frame and dimming follow the same curve.
                .animation(Self.selectionAnimation, value: rows.map(\.id))
                .animation(Self.selectionAnimation, value: currentSessionId)
                .animation(Self.selectionAnimation, value: departingSessionId)
                .animation(Self.selectionAnimation, value: model.stopping)
            }
            // The selection can move without a tap (a stop hands it to the
            // nearest session), and the tree may hold other agents above it.
            // Centred, so the headers above the row show too.
            .onChange(of: currentSessionId) { _, id in
                recentreOnSettle = false
                withAnimation(Self.selectionAnimation) { proxy.scrollTo(currentRowId(id), anchor: .center) }
            }
            .onChange(of: isOpen, initial: true) { _, open in
                recentreOnSettle = false
                guard open else { return }
                draggedSinceOpen = false
                proxy.scrollTo(currentRowId(currentSessionId), anchor: .center)
            }
            // Another agent's list can arrive after the drawer opens and
            // push the row down the tree. The row is centred again once the
            // new rows have finished their animation, not while they move.
            .onChange(of: model.agentListings) { _, _ in
                if isOpen, !draggedSinceOpen { recentreOnSettle = true }
            }
            .task(id: recentreOnSettle ? rows.map(\.id) : nil) {
                guard recentreOnSettle else { return }
                do { try await Task.sleep(for: Self.settleDelay) } catch { return }
                recentreOnSettle = false
                if !draggedSinceOpen { proxy.scrollTo(currentRowId(currentSessionId), anchor: .center) }
            }
            // iOS 18 and later only: the drawer closes with a drag over this list.
            .modifier(UserScrollPhase(onStart: { draggedSinceOpen = true }, onEnd: { _ in }, dragFallback: false))
        }
    }

    private func create(on agentId: String, workspace: String?) {
        if agentId == model.connectedAgentId {
            onCreateSession(workspace)
        } else {
            onCreateOnOtherAgent(agentId, workspace)
        }
    }

    private func currentRowId(_ sessionId: String) -> String {
        SessionsPanelModel.Row.sessionRowId(agentId: model.connectedAgentId ?? "", sessionId: sessionId)
    }

    private var header: some View {
        HStack {
            Text("Sessions")
                .font(MobaideTypography.dialogTitle)
                .foregroundStyle(colors.accent)
            Spacer()
            if model.showReorder {
                Button("Done") { model.setReordering(false) }
                    .fontWeight(.semibold)
                    .foregroundStyle(colors.accent)
                    .frame(minHeight: 44)
                    .padding(.horizontal, 8)
                    .accessibilityIdentifier("sessions-panel-reorder-done")
            } else if !model.reorderSections.isEmpty {
                Button { model.setReordering(true) } label: {
                    Image(systemName: "arrow.up.arrow.down")
                        .font(.system(size: 15, weight: .semibold))
                        .foregroundStyle(colors.text)
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("Reorder agents and workspaces")
                .accessibilityIdentifier("sessions-panel-reorder")
            }
            Button(action: onClose) {
                Image(systemName: "xmark")
                    .font(.system(size: 15, weight: .semibold))
                    .foregroundStyle(colors.text)
                    .frame(width: 44, height: 44)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel("Close sessions panel")
            .accessibilityIdentifier("sessions-panel-close")
        }
        .padding(.leading, 16)
        .padding(.trailing, 4)
        .frame(minHeight: 52)
    }

    @ViewBuilder
    private func rowView(_ row: SessionsPanelModel.Row) -> some View {
        switch row {
        case .agent(let node, let expanded):
            agentHeader(node, expanded: expanded)
        case .note(_, let text):
            note(text)
        case .group(let group):
            groupHeader(group)
        case .session(let agentId, let session, let connected):
            sessionRow(session, agentId: agentId, connected: connected)
        case .idle(let agentId, let count, let expanded):
            idleHeader(agentId: agentId, count: count, expanded: expanded)
        case .idleWorkspace(let agentId, let workspace, let canCreate):
            idleWorkspaceRow(agentId: agentId, workspace: workspace, canCreate: canCreate)
        }
    }

    /// "Other workspaces", folded until the user opens it.
    private func idleHeader(agentId: String, count: Int, expanded: Bool) -> some View {
        Button {
            model.toggleFold(SessionsPanelFolds.groupKey(agentId: agentId, groupKey: SessionsTree.idleGroupKey))
        } label: {
            TreeGroupLabel(title: "Other workspaces", count: count, expanded: expanded, muted: true)
        }
        .buttonStyle(.plain)
        .accessibilityValue(expanded ? "Expanded" : "Collapsed")
        .accessibilityIdentifier("sessions-panel-idle-\(agentId)")
        .padding(.leading, 16)
    }

    /// A workspace with no session: its name and a "+", one level deeper.
    private func idleWorkspaceRow(agentId: String, workspace: String, canCreate: Bool) -> some View {
        HStack(spacing: 0) {
            TreeGroupLabel(title: workspace, count: nil, expanded: nil)
            if canCreate {
                TreeAddButton(
                    label: "New session in \(workspace)",
                    identifier: "sessions-panel-idle-add-\(agentId)-\(workspace)"
                ) {
                    create(on: agentId, workspace: workspace)
                }
                .disabled(crossAgentBlocked(agentId))
            }
        }
        .padding(.leading, 38)
    }

    /// Another agent's actions connect to it first; none starts while a
    /// switch already runs.
    private func crossAgentBlocked(_ agentId: String) -> Bool {
        agentId != model.connectedAgentId && switchingAgentId != nil
    }

    private func agentHeader(_ node: SessionsPanelModel.AgentNode, expanded: Bool) -> some View {
        let state = switchingAgentId == node.agentId ? "Connecting…" : node.online ? "Online" : "Offline"
        return HStack(spacing: 0) {
            Button {
                model.toggleFold(node.agentId)
            } label: {
                HStack(spacing: 8) {
                    TreeChevron(expanded: node.expandable ? expanded : nil)
                    PixelStatusSquare(tone: node.online ? .ok : .muted)
                    Text(node.name)
                        .font(.body.weight(.semibold))
                        .foregroundStyle(node.expandable ? colors.text : colors.textMuted)
                        .lineLimit(1)
                    Spacer(minLength: 4)
                    Text(state)
                        .chromeText()
                        .foregroundStyle(node.online ? colors.ok : colors.textMuted)
                }
                .frame(minHeight: 44)
                .padding(.horizontal, 4)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .disabled(!node.expandable)
            .accessibilityValue(node.expandable ? (expanded ? "Expanded" : "Collapsed") : "")
            .accessibilityIdentifier("sessions-panel-agent-\(node.agentId)")
            if node.online {
                TreeAddButton(
                    label: "New session on \(node.name)",
                    identifier: "sessions-panel-agent-add-\(node.agentId)"
                ) {
                    create(on: node.agentId, workspace: nil)
                }
                .disabled(crossAgentBlocked(node.agentId))
            }
        }
    }

    private func groupHeader(_ group: SessionsPanelModel.GroupHeader) -> some View {
        HStack(spacing: 0) {
            Group {
                if group.count > 0 {
                    Button {
                        model.toggleFold(SessionsPanelFolds.groupKey(agentId: group.agentId, groupKey: group.key))
                    } label: {
                        TreeGroupLabel(title: group.label, count: group.count, expanded: group.expanded)
                    }
                    .buttonStyle(.plain)
                    .accessibilityValue(group.expanded ? "Expanded" : "Collapsed")
                } else {
                    TreeGroupLabel(title: group.label, count: nil, expanded: nil)
                }
            }
            .accessibilityIdentifier("sessions-panel-group-\(group.agentId)-\(group.key)")
            if group.canCreate, let workspace = group.workspace {
                TreeAddButton(
                    label: "New session in \(group.label)",
                    identifier: "sessions-panel-group-add-\(group.agentId)-\(group.key)"
                ) {
                    create(on: group.agentId, workspace: workspace)
                }
                .disabled(crossAgentBlocked(group.agentId))
            }
        }
        // Labels start under the agent name: the header's status square + gap.
        .padding(.leading, 16)
    }

    private func note(_ text: String) -> some View {
        Text(text)
            .font(.callout)
            .foregroundStyle(colors.textMuted)
            .padding(EdgeInsets(top: 12, leading: 16, bottom: 12, trailing: 4))
    }

    private func sessionRow(_ session: SessionResponse, agentId: String, connected: Bool) -> some View {
        let selected = connected && session.session_id == currentSessionId
        let stoppingThis = model.stopping == SessionsPanelModel.StopTarget(agentId: agentId, sessionId: session.session_id)
        let departing = (connected && session.session_id == departingSessionId) || stoppingThis
        return Button {
            if selected {
                onClose()
            } else if connected {
                onSelectSession(session.session_id)
            } else {
                onOpenOtherSession(agentId, session.session_id)
            }
        } label: {
            SessionsPanelRow(
                session: session,
                kindLabel: SessionDisplay.kindLabel(session, customTypeNames: model.customTypeNames),
                selected: selected,
                stopping: model.stopping != nil || departing,
                onStop: { onStopSession(agentId, session) }
            )
            .opacity(departing ? 0.4 : 1)
        }
        .buttonStyle(.plain)
        .disabled(departing || crossAgentBlocked(agentId))
        .accessibilityAddTraits(selected ? .isSelected : [])
        .accessibilityIdentifier("sessions-panel-row-\(session.session_id)")
        .transition(.opacity)
        .padding(.leading, 16)
    }
}

/// One session row: status square, title, kind (and the folder of a session
/// its group does not name), the attention chip under them, and — as on the sessions list's
/// card — a stop control nested in the row's tap target, which a plain-styled
/// outer button leaves independently tappable.
private struct SessionsPanelRow: View {
    let session: SessionResponse
    let kindLabel: String
    let selected: Bool
    let stopping: Bool
    let onStop: () -> Void

    @Environment(\.mobaideColors) private var colors

    private var title: String {
        if let title = session.title, !title.isBlank { return title }
        return "\(kindLabel) · \(session.workspace_name ?? String(session.session_id.prefix(8)))"
    }

    /// The group names the workspace; a session started in a typed folder
    /// shows that folder instead.
    private var subtitle: String {
        guard session.workspace_name == nil, let cwd = session.cwd, !cwd.isEmpty else { return kindLabel }
        return "\(kindLabel) · \(SessionsTree.folderName(cwd))"
    }

    var body: some View {
        HStack(spacing: 10) {
            SessionStatusIndicator(session: session)
            VStack(alignment: .leading, spacing: 3) {
                Text(title)
                    .font(.body.weight(.semibold))
                    .foregroundStyle(colors.text)
                    .lineLimit(1)
                Text(subtitle)
                    .font(.caption)
                    .foregroundStyle(colors.textMuted)
                    .lineLimit(1)
                // Under the text, not beside it: the indented row has no width
                // to share, and a chip there would squeeze the title to nothing.
                if let attention = SessionDisplay.statusChip(session) {
                    // Capped at the column width: large text wraps the chip
                    // instead of pushing the row past the drawer edge.
                    PixelChip(attention.text, .status(attention.tone))
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            Spacer(minLength: 4)
            if SessionDisplay.canStop(session.state) {
                Button(action: onStop) {
                    Image(systemName: "stop.fill")
                        .foregroundStyle(stopping ? colors.textMuted : colors.danger)
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .disabled(stopping)
                .accessibilityLabel("Stop session")
                .accessibilityIdentifier("sessions-panel-stop-\(session.session_id)")
            }
        }
        .contentShape(Rectangle())
        .pixelCard(selected: selected, insets: EdgeInsets(top: 10, leading: 12, bottom: 10, trailing: 12))
    }
}
