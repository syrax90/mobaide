import SwiftUI

/// Git branches/worktrees management (Android `GitScreen`), the real body for
/// the `gitManagement` route. Rows sit in a folder tree (a branch name splits on
/// `/`). A row is deleted by swipe or from its context menu; "Select" enters
/// edit mode for a batch delete. Every delete runs through a 5s Undo window,
/// then branches on `force_required` (re-prompt + re-send with force) and
/// 409-busy (holder list); a worktree-backed row's context menu also offers
/// Remove worktree. Once the agent advertises `capabilities.git.branches` the
/// remote-tracking branches sit in a collapsed section, "+" opens the New
/// branch sheet, and a `branch_only` or remote row offers Check out (leading
/// swipe or context menu) behind a confirmation; `delete_remote` makes remote
/// rows deletable behind a confirmation.
struct GitScreen: View {
    let workspaceName: String

    @Environment(\.appContainer) private var container

    var body: some View {
        if let container {
            GitContent(container: container, workspaceName: workspaceName)
        }
    }
}

private struct GitContent: View {
    @State private var model: GitScreenModel
    @State private var toast: ToastMessage?
    @Environment(\.mobaideColors) private var colors
    // Owned rather than driven by `EditButton`: this view reads edit mode for
    // its title and toolbar, which the ambient `\.editMode` binding does not
    // reliably propagate to the view that installs the toolbar.
    @State private var editMode: EditMode = .inactive
    private let container: AppContainer

    init(container: AppContainer, workspaceName: String) {
        self.container = container
        _model = State(initialValue: GitScreenModel(
            workspaceName: workspaceName,
            agentAPI: container.agentAPI,
            agentEventBus: container.agentEventBus
        ))
    }

    var body: some View {
        content
            .safeAreaInset(edge: .top, spacing: 0) {
                if let progress = model.deleteProgress, !model.visibleItems.isEmpty {
                    Text(GitItemDisplay.deleteProgressMessage(progress))
                        .font(.footnote)
                        .foregroundStyle(colors.textMuted)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.horizontal, 16)
                        .padding(.vertical, 6)
                        .background(colors.bg)
                        .accessibilityAddTraits(.updatesFrequently)
                        .accessibilityIdentifier("git_delete_progress")
                }
            }
            .environment(\.editMode, $editMode)
            .navigationTitle(title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { toolbarContent }
            .refreshable { await model.load() }
            .confirmationDialog(
                "Delete on the remote?",
                isPresented: remoteDeletePresented,
                titleVisibility: .visible,
                presenting: model.remoteDeletePrompt
            ) { _ in
                Button("Delete", role: .destructive) {
                    withAnimation {
                        model.confirmRemoteDelete()
                        editMode = .inactive
                    }
                }
                Button("Cancel", role: .cancel) { model.dismissRemoteDeletePrompt() }
            } message: { targets in
                Text(GitItemDisplay.remoteDeleteMessage(
                    targets.filter { $0.kind == GitItem.kindRemoteBranch }.map(GitItemDisplay.primaryLabel)
                ))
            }
            .confirmationDialog(
                "Force delete?",
                isPresented: forcePresented,
                presenting: model.forcePrompt
            ) { _ in
                Button("Force delete", role: .destructive) { model.confirmForceDelete() }
                Button("Cancel", role: .cancel) { model.dismissForcePrompt() }
            } message: { prompt in
                Text("These items have unmerged commits or uncommitted changes and can't be deleted normally: \(prompt.refs.joined(separator: ", ")). Force-delete permanently discards that work.")
            }
            .modifier(busyAlerts)
            .confirmationDialog(
                "Check out \(model.checkoutPrompt.map(GitItemDisplay.primaryLabel) ?? "")?",
                isPresented: checkoutPresented,
                titleVisibility: .visible,
                presenting: model.checkoutPrompt
            ) { _ in
                Button("Check out") { model.confirmCheckout() }
                Button("Cancel", role: .cancel) { model.dismissCheckoutPrompt() }
            } message: { item in
                Text(GitItemDisplay.checkoutConfirmMessage(
                    branch: GitItemDisplay.primaryLabel(item),
                    workspaceName: model.workspaceName
                ))
            }
            .sheet(isPresented: newBranchPresented) {
                GitNewBranchSheet(model: model)
            }
            .undoToast($model.undoToast) { model.undo() }
            .toast($toast)
            .task { await model.load() }
            .task { await model.observeGitChanged() }
            .task { await model.loadCapabilities() }
            .onChange(of: model.message) { _, newValue in
                if let newValue {
                    toast = ToastMessage(text: newValue)
                    model.message = nil
                }
            }
            .onChange(of: editMode) { _, newValue in
                if !newValue.isEditing { model.clearSelection() }
            }
            .onChange(of: model.hasDeletableItems) { _, newValue in
                if !newValue { editMode = .inactive }
            }
            .secureChannelGate(container, title: "Git", closeSheets: { model.newBranch = nil })
    }

    private var busyAlerts: BusyAlerts {
        BusyAlerts(model: model, busyPresented: busyPresented, busyCheckoutPresented: busyCheckoutPresented)
    }

    private var title: String {
        guard editMode.isEditing else { return "Git" }
        return model.selected.isEmpty ? "Select items" : "\(model.selected.count) selected"
    }

    @ToolbarContentBuilder
    private var toolbarContent: some ToolbarContent {
        ToolbarItemGroup(placement: .topBarTrailing) {
            if editMode.isEditing {
                Button("Delete", role: .destructive) {
                    withAnimation {
                        model.requestDelete()
                        // A batch with remote rows waits on its confirmation
                        // in edit mode, so Cancel returns to the selection.
                        if model.remoteDeletePrompt == nil { editMode = .inactive }
                    }
                }
                .disabled(model.selected.isEmpty || model.isDeleting)
            } else if model.canManageBranches {
                Button {
                    model.openNewBranch()
                } label: {
                    Image(systemName: "plus")
                }
                .disabled(model.isCheckingOut)
                .accessibilityLabel("New branch")
                .accessibilityIdentifier("git-new-branch")
            }
            if model.hasDeletableItems {
                Button(editMode.isEditing ? "Done" : "Select") {
                    withAnimation { editMode = editMode.isEditing ? .inactive : .active }
                }
            }
        }
    }

    @ViewBuilder
    private var content: some View {
        if model.visibleItems.isEmpty {
            if model.isLoading {
                LoadingIndicator()
                    .pixelScreenBackground()
            } else {
                ScrollView {
                    PixelEmptyState(
                        model.deleteProgress.map(GitItemDisplay.deleteProgressMessage)
                            ?? "No branches or worktrees",
                        systemImage: "arrow.triangle.branch"
                    )
                    .padding(16)
                }
                .pixelScreenBackground()
            }
        } else if model.filterable {
            list
                .searchable(
                    text: $model.filter,
                    placement: .navigationBarDrawer(displayMode: .always),
                    prompt: "Filter branches"
                )
                // Distinct from the empty-repository state above: a filter
                // that matched nothing is fixed by editing the filter.
                .overlay {
                    if model.localItems.isEmpty && model.remoteItems.isEmpty {
                        ContentUnavailableView.search(text: model.filter)
                    }
                }
        } else {
            list
        }
    }

    private var list: some View {
        List(selection: $model.selected) {
            Section {
                ForEach(model.localRows, id: \.key) { line in
                    switch line {
                    case .folder:
                        folderRow(line)
                            .pixelListRow()
                    case .leaf(let item, let depth, let label):
                        row(item, label: label)
                            .pixelCard(selected: editMode.isEditing && model.selected.contains(item.id))
                            .padding(.leading, Self.indent(depth))
                            .pixelListRow()
                    }
                }
            }
            if !model.remoteItems.isEmpty {
                Section(header: remoteHeader) {
                    if model.remoteOpen {
                        ForEach(model.remoteRows, id: \.key) { line in
                            switch line {
                            case .folder:
                                folderRow(line)
                                    .pixelListRow()
                            case .leaf(let item, let depth, let label):
                                row(item, label: label)
                                    .padding(.leading, Self.indent(depth))
                                    .pixelListRow()
                            }
                        }
                    }
                }
            }
        }
        .pixelList()
    }

    private static func indent(_ depth: Int) -> CGFloat { CGFloat(depth) * 16 }

    /// A branch-name folder: toggles its rows, never selectable or deletable
    /// itself. Disabled while a filter holds every matching folder open.
    @ViewBuilder
    private func folderRow(_ line: GitTreeRow) -> some View {
        if case .folder(let id, let name, let depth, let count, let expanded) = line {
            Button {
                withAnimation { model.toggleFolder(id) }
            } label: {
                HStack(spacing: 8) {
                    Image(systemName: expanded ? "chevron.down" : "chevron.right")
                        .foregroundStyle(colors.accent)
                    Text(name)
                        .chromeText()
                        .foregroundStyle(colors.text)
                    Text("(\(count))")
                        .chromeText()
                        .foregroundStyle(colors.textMuted)
                    Spacer()
                }
                .padding(.leading, Self.indent(depth))
                .padding(.vertical, 6)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .disabled(model.filterActive)
            .selectionDisabled()
            .accessibilityLabel("\(name), \(count) branches")
            .accessibilityValue(expanded ? "Expanded" : "Collapsed")
            .accessibilityIdentifier("git-folder")
        }
    }

    private var remoteHeader: some View {
        Button {
            withAnimation { model.toggleRemote() }
        } label: {
            HStack {
                Text("Remote branches").sectionHeading()
                Text("\(model.remoteItems.count)")
                    .chromeText()
                    .foregroundStyle(colors.textMuted)
                Spacer()
                Image(systemName: model.remoteOpen ? "chevron.up" : "chevron.down")
                    .foregroundStyle(colors.textMuted)
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(model.remoteOpen ? "Collapse remote branches" : "Expand remote branches")
        .accessibilityIdentifier("git-remote-header")
        .pixelPinnedHeader()
    }

    /// In edit mode the row is plain content so the `List` owns the tap; a row
    /// that cannot be deleted is never selectable. Outside it, a deletable row
    /// keeps its trailing Delete swipe, every row that can be checked out gets
    /// a leading Check out swipe plus the same entry in its context menu.
    @ViewBuilder
    private func row(_ item: GitItem, label: String) -> some View {
        let checkoutable = model.canManageBranches && item.canCheckOut
        let deletable = model.canDelete(item)
        let removable = item.canRemoveWorktree
        if editMode.isEditing {
            if deletable {
                GitItemRow(item: item, label: label)
            } else {
                GitItemRow(item: item, label: label)
                    .selectionDisabled()
            }
        } else if deletable || checkoutable || removable {
            // One batch at a time, as on Android and web: while one runs the row
            // offers no action, since a disabled row still opens its swipe actions.
            let idle = !model.isDeleting
            GitItemRow(item: item, label: label)
                .selectionDisabled(!deletable)
                .swipeActions(edge: .leading, allowsFullSwipe: false) {
                    if checkoutable && idle {
                        checkoutButton(item)
                            .tint(colors.accent)
                    }
                }
                .swipeActions(edge: .trailing) {
                    if deletable && idle {
                        Button(role: .destructive) {
                            withAnimation { model.delete(item) }
                        } label: {
                            Label("Delete", systemImage: "trash")
                        }
                    }
                }
                .contextMenu {
                    if checkoutable && idle {
                        checkoutButton(item)
                    }
                    if removable && idle {
                        Button {
                            withAnimation { model.removeWorktree(item) }
                        } label: {
                            Label("Remove worktree", systemImage: "folder.badge.minus")
                        }
                    }
                    if deletable && idle {
                        Button(role: .destructive) {
                            withAnimation { model.delete(item) }
                        } label: {
                            Label(
                                item.kind == GitItem.kindBranchWithWorktree ? "Delete branch and worktree" : "Delete",
                                systemImage: "trash"
                            )
                        }
                        Button {
                            model.select(item)
                            withAnimation { editMode = .active }
                        } label: {
                            Label("Select", systemImage: "checkmark.circle")
                        }
                    }
                }
                .disabled(model.isCheckingOut && checkoutable)
        } else {
            GitItemRow(item: item, label: label)
                .selectionDisabled()
        }
    }

    private func checkoutButton(_ item: GitItem) -> some View {
        Button {
            model.requestCheckout(item)
        } label: {
            Label("Check out", systemImage: "arrow.right.circle")
        }
    }

    private var forcePresented: Binding<Bool> {
        Binding(
            // Only the dialog's own buttons decide the outcome: SwiftUI writes
            // this binding on dismissal, which may land before the action runs.
            get: { model.forcePrompt != nil },
            set: { if !$0 { model.forcePrompt = nil } }
        )
    }

    private var remoteDeletePresented: Binding<Bool> {
        Binding(
            // Clears only the prompt: the batch stays in the model until
            // Delete or Cancel runs.
            get: { model.remoteDeletePrompt != nil },
            set: { if !$0 { model.remoteDeletePrompt = nil } }
        )
    }

    private var busyCheckoutPresented: Binding<Bool> {
        Binding(
            get: { model.busyCheckoutPrompt != nil },
            set: { if !$0 { model.busyCheckoutPrompt = nil } }
        )
    }

    private var busyPresented: Binding<Bool> {
        Binding(
            get: { model.busyDialog != nil },
            set: { if !$0 { model.busyDialog = nil } }
        )
    }

    private var checkoutPresented: Binding<Bool> {
        Binding(
            // Clears only the prompt: the row the action needs stays in the
            // model's `pendingCheckout` until Check out or Cancel runs.
            get: { model.checkoutPrompt != nil },
            set: { if !$0 { model.checkoutPrompt = nil } }
        )
    }

    private var newBranchPresented: Binding<Bool> {
        Binding(
            get: { model.newBranch != nil },
            set: { if !$0 { model.closeNewBranch() } }
        )
    }

    static func busyLine(_ holder: BusyHolder) -> String {
        switch holder.kind {
        case "session":
            return "Session: \(holder.cwd ?? "?")"
        case "auto_scan":
            return "Auto-scan \(holder.workspace_name ?? "?"): \(holder.worktree_path ?? "?")"
        default:
            return "\(holder.kind): \(holder.cwd ?? holder.worktree_path ?? "?")"
        }
    }
}

/// The hard busy dialog of a delete batch and the soft one of a checkout,
/// which offers to retry with `force`.
private struct BusyAlerts: ViewModifier {
    let model: GitScreenModel
    let busyPresented: Binding<Bool>
    let busyCheckoutPresented: Binding<Bool>

    func body(content: Content) -> some View {
        content
            .alert(
                "Item is in use",
                isPresented: busyPresented,
                presenting: model.busyDialog
            ) { _ in
                Button("OK") { model.dismissBusy() }
            } message: { holders in
                Text(Self.text("Stop the holder, then try again.", holders))
            }
            .alert(
                GitItemDisplay.busyCheckoutTitle,
                isPresented: busyCheckoutPresented,
                presenting: model.busyCheckoutPrompt
            ) { _ in
                Button("Check out anyway") { model.confirmBusyCheckout() }
                Button("Cancel", role: .cancel) { model.dismissBusyCheckoutPrompt() }
            } message: { prompt in
                Text(Self.text(GitItemDisplay.busyCheckoutMessage(branch: prompt.branch), prompt.holders))
            }
    }

    private static func text(_ lead: String, _ holders: [BusyHolder]) -> String {
        let lines: [String] = holders.map(GitContent.busyLine)
        return lead + "\n\n" + lines.joined(separator: "\n")
    }
}
