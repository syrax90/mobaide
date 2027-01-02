import SwiftUI
import UIKit

/// The chat UI of a session: the terminal screen's chrome (sessions drawer,
/// title, status, `⋯` menu) over a structured timeline and a dock of pending
/// requests, plan, queue, config chips and the composer.
struct ChatScreen: View {
    @State private var model: ChatSessionModel
    @State private var voice: VoiceInputModel
    @State private var panel: SessionsPanelModel
    @State private var sessionRow: SessionResponse?
    @State private var customTypeNames: [String: String]
    @State private var gitCapabilities = GitCapabilities.none
    @State private var drawerOpen: Bool
    @State private var drawerDrag: CGFloat?
    @State private var pendingStop: SessionResponse?
    /// The agent of `pendingStop`; nil is the connected agent.
    @State private var pendingStopAgentId: String?
    @State private var confirmNewConversation = false
    @State private var forkRequest: ChatForkRequest?
    /// This screen sent a fork: its result opens the new chat. A result from
    /// an earlier visit (the model outlives the screen) only says so.
    @State private var awaitingFork = false
    @State private var showTemplates = false
    @State private var showSaveTemplate = false
    @State private var templateName = ""
    @State private var showSessionInfo = false
    @State private var showFullScreenComposer = false
    @State private var focusView: Bool
    @State private var showSettings = false
    @State private var pickingConfig: ChatConfigOption?
    @State private var screenHeight: CGFloat = 0
    /// The plan limits that have not reset yet.
    @State private var planMeters: [ChatPlanMeter] = []
    @State private var usageDetailsOnScreen = false
    @State private var preview: PreviewModel
    /// Built once, so the timeline sees the same action on every render.
    @State private var previewLinkAction: OpenURLAction
    @FocusState private var signInFieldFocused: Bool
    @FocusState private var composerFocused: Bool

    private let container: AppContainer
    private let sessionId: String
    private let stoppedSessionId: String?
    private let onSwitchAfterStop: (_ next: String, _ stopped: String) -> Void

    @Environment(Router.self) private var router
    @Environment(DeepLinkCoordinator.self) private var deepLink
    @Environment(\.mobaideColors) private var colors
    @Environment(\.scenePhase) private var scenePhase
    /// The model counts the screens showing it, and SwiftUI can fire `onAppear`
    /// again without an `onDisappear`, so each instance counts once per visit.
    @State private var countedVisible = false

    init(
        container: AppContainer,
        sessionId: String,
        stoppedSessionId: String?,
        onSwitchAfterStop: @escaping (_ next: String, _ stopped: String) -> Void
    ) {
        self.container = container
        self.sessionId = sessionId
        self.stoppedSessionId = stoppedSessionId
        self.onSwitchAfterStop = onSwitchAfterStop
        _model = State(initialValue: container.chatSessionStore.model(id: sessionId))
        _voice = State(initialValue: VoiceInputModel(container: container, sessionId: sessionId))
        _sessionRow = State(initialValue: container.sessionRepository.currentSessions.first { $0.session_id == sessionId })
        _customTypeNames = State(initialValue: Self.typeNames(container.customAgentTypesRepository.currentTypes))
        _panel = State(initialValue: SessionsPanelModel(container: container))
        _drawerOpen = State(initialValue: stoppedSessionId != nil)
        _focusView = State(initialValue: container.preferencesStore.isChatFocusView())
        let preview = PreviewModel(container: container, sessionId: sessionId)
        _preview = State(initialValue: preview)
        _previewLinkAction = State(initialValue: OpenURLAction { url in
            preview.handle(url) ? .handled : .systemAction
        })
    }

    // MARK: - Labels

    private var newConversationMessage: String {
        let stop = model.isRunning ? "The running turn stops. " : ""
        let queued = model.state.queue.isEmpty ? "" : "Queued messages are removed. "
        let agent = kindLabel.prefix(1).uppercased() + kindLabel.dropFirst()
        return "\(stop)\(queued)The chat starts empty, with the same folder and settings. "
            + "If \(agent) saved this conversation, open it again with Continue a session."
    }

    private var kindLabel: String {
        if let sessionRow { return SessionDisplay.kindLabel(sessionRow, customTypeNames: customTypeNames) }
        return model.state.agent?.displayName ?? "Agent"
    }

    private var title: String {
        if let title = model.state.title, !title.isBlank { return title }
        if let title = sessionRow?.title, !title.isBlank { return title }
        return kindLabel
    }

    private var cwd: String? { model.state.cwd ?? sessionRow?.cwd }

    private var statusTone: PixelTone {
        if model.sessionClosed || model.phase == .stopped || !model.isLive { return .muted }
        if model.phase == .error { return .danger }
        return SessionDisplay.stateTone(sessionRow?.state ?? "starting")
    }

    // MARK: - Body

    var body: some View {
        // The block lookup comes last: it reads the keychain.
        let accessBlocked = !model.isLive && !model.sessionClosed
            && container.connectedAgentSecureBlock?.hasSessionNotice == true
        ZStack(alignment: .top) {
            VStack(spacing: 0) {
                ChatTimelineView(
                    model: model,
                    agentLabel: model.state.agent?.displayName ?? kindLabel,
                    focusView: focusView,
                    accessBlocked: accessBlocked,
                    onFork: { forkRequest = ChatForkRequest(itemId: $0) }
                )
                    .equatable()
                    .environment(\.openURL, previewLinkAction)
                    .overlay(alignment: .leading) { edgePanStrip }
                // The timeline gives up its height first; inside the dock,
                // the request card gives way next (see `dock`).
                dock.layoutPriority(1)
            }
            if accessBlocked {
                SecureChannelBlockBanner(container: container)
            } else if !model.isLive && !model.sessionClosed {
                ChatOverlayChip(text: container.reconnectingText())
            }
            SideDrawer(isOpen: $drawerOpen, dragTranslation: drawerDrag, swipeToClose: !panel.showReorder) {
                SessionsPanel(
                    model: panel,
                    currentSessionId: sessionId,
                    departingSessionId: stoppedSessionId,
                    isOpen: drawerOpen,
                    switchingAgentId: deepLink.isSwitchingAgent ? deepLink.pendingAgentId : nil,
                    onSelectSession: { id in
                        drawerOpen = false
                        router.replaceLast(with: .sessionDetail(sessionId: id))
                    },
                    // Another agent's actions keep the drawer up: its header
                    // shows the switch until the new agent's screens replace
                    // this one, and a refusal leaves the user here.
                    onOpenOtherSession: { agentId, id in
                        deepLink.openSession(id, ofAgent: agentId)
                    },
                    onStopSession: { agentId, session in
                        pendingStopAgentId = agentId
                        pendingStop = session
                    },
                    onCreateSession: { workspace in
                        drawerOpen = false
                        router.navigate(to: .createSession(workspace: workspace))
                    },
                    onCreateOnOtherAgent: { agentId, workspace in
                        deepLink.openCreateSession(ofAgent: agentId, workspace: workspace)
                    },
                    onClose: { drawerOpen = false }
                )
            }
            .ignoresSafeArea(.keyboard, edges: .bottom)
        }
        .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { screenHeight = $0 }
        .background(colors.bg)
        .background(InteractivePopGestureDisabler())
        .navigationBarTitleDisplayMode(.inline)
        .toolbar { toolbar }
        .toast(Bindable(model).message)
        .sheet(isPresented: $showTemplates) {
            TemplatesPickerSheet(loadTemplates: loadTemplates, onPick: applyTemplate, message: Bindable(model).message)
        }
        .sheet(isPresented: Bindable(voice).setupVisible, onDismiss: { voice.hideSetup() }) {
            VoiceSetupSheet(voice: voice)
        }
        .sheet(isPresented: $showFullScreenComposer) {
            ChatFullScreenComposer(model: model, voice: voice) {
                hideKeyboard()
            }
        }
        .sheet(isPresented: $showSessionInfo) {
            ChatSessionInfoSheet(
                agent: model.state.agent,
                cwd: cwd,
                acpSessionId: model.state.acpSessionId
            )
        }
        .sheet(isPresented: $showSettings) {
            ChatSettingsSheet(model: model)
        }
        .sheet(item: $pickingConfig) { option in
            ChatConfigPickerSheet(option: option, current: model.configValue(option)) { choice in
                model.setConfig(option, to: .string(choice.value))
            }
        }
        .alert("Save as template", isPresented: $showSaveTemplate) {
            TextField("Name", text: $templateName)
            Button("Save") { saveTemplate() }
            Button("Cancel", role: .cancel) {}
        }
        .modifier(PreviewPresenter(
            model: preview,
            onOpenAgentSettings: { router.navigate(to: .agentSettings) }
        ))
        .modifier(NewConversationConfirm(isPresented: $confirmNewConversation, message: newConversationMessage, confirm: { model.newConversation() }))
        .modifier(ChatForkConfirm(request: $forkRequest) { request in
            awaitingFork = true
            model.fork(itemId: request.itemId)
        })
        .onChange(of: model.forking) { _, forking in
            if !forking, model.openedFork == nil { awaitingFork = false }
        }
        .onChange(of: model.openedFork?.sessionId, initial: true) { _, id in
            guard id != nil else { return }
            openFork()
        }
        .stopSessionConfirm(pending: $pendingStop, sessions: panel.sessions(ofAgent: pendingStopAgentId)) { session in
            SessionDisplay.dialogLabel(session, customTypeNames: panel.customTypeNames)
        } onStop: { session, force, removeWorktree in
            let agentId = pendingStopAgentId
            Task { await stopSession(session.session_id, agentId: agentId, force: force, removeWorktree: removeWorktree) }
        }
        .onChange(of: drawerOpen) { _, open in
            panel.setOpen(open)
            if open { hideKeyboard() }
        }
        .onChange(of: scenePhase) { _, phase in
            model.setAppActive(phase != .background)
            panel.setAppActive(phase != .background)
            if phase == .background { voice.interrupt() }
        }
        .onChange(of: voice.dictationTarget) { _, _ in voice.dictationTargetChanged() }
        .onChange(of: voice.dictation.isActive) { _, active in
            UIApplication.shared.isIdleTimerDisabled = active
        }
        .task { await seedSessionRow() }
        .task(id: model.state.planUsage) { await trackPlanLimits() }
        .task { await panel.observeSessions() }
        .task { await panel.observeSessionsSynced() }
        .task { await panel.observeConnection() }
        .task { await panel.observeWorkspaces() }
        .task { await panel.observeCustomTypes() }
        .task { await panel.observeAgents() }
        .task { await panel.refreshAgents() }
        .task(id: container.secureChannelStatus.accessEpoch) {
            gitCapabilities = (try? await container.agentAPI.getAgentVersion())?.gitCapabilities ?? .none
        }
        .task(id: container.secureChannelStatus.accessEpoch) {
            voice.onTranscript = { [model] text in model.insertTranscript(text) }
            voice.onNotice = { [model] text in model.message = ToastMessage(text: text, tone: .warning) }
            voice.sessionKind = sessionRow?.kind
            await voice.load()
        }
        .task { await voice.watchConnection() }
        .task(id: voice.localUnreachable) { await voice.pollWhileUnreachable() }
        .task {
            checkSessionStillExists()
            for await sessions in container.sessionRepository.sessions() {
                if let row = sessions.first(where: { $0.session_id == sessionId }) {
                    sessionRow = row
                    // Transcript cleanup is offered by session kind.
                    voice.sessionKind = row.kind
                }
                checkSessionStillExists()
            }
        }
        .task {
            for await _ in container.sessionRepository.sessionsSyncedStates() {
                checkSessionStillExists()
            }
        }
        .task {
            for await types in container.customAgentTypesRepository.types() {
                customTypeNames = Self.typeNames(types)
            }
        }
        .onAppear {
            // A fork that finished while a child screen was on top.
            openFork()
            model.setAppActive(scenePhase != .background)
            panel.setAppActive(scenePhase != .background)
            panel.setOpen(drawerOpen)
            if !countedVisible {
                countedVisible = true
                model.markVisible()
            }
            container.notificationService.remove(sessionId: sessionId)
        }
        .onDisappear {
            panel.setOpen(false)
            if countedVisible {
                countedVisible = false
                model.markHidden()
            }
            voice.leave()
            UIApplication.shared.isIdleTimerDisabled = false
        }
    }

    /// A limit can reset while nothing else changes on the screen.
    private func trackPlanLimits() async {
        while !Task.isCancelled {
            planMeters = ChatPlanLimits.current(model.state.planUsage, now: Date())
            guard let reset = planMeters.compactMap(ChatPlanLimits.resetDate).min() else { return }
            try? await Task.sleep(for: .seconds(min(3600, max(1, reset.timeIntervalSinceNow))))
        }
    }

    // MARK: - Top bar

    @ToolbarContentBuilder
    private var toolbar: some ToolbarContent {
        ToolbarItem(placement: .topBarLeading) {
            Button {
                drawerDrag = nil
                drawerOpen = true
            } label: {
                Image(systemName: "sidebar.left")
            }
            .accessibilityLabel("Sessions")
            .accessibilityIdentifier("chat-sessions-button")
        }
        ToolbarItem(placement: .principal) {
            ChatTitleView(
                title: title,
                tone: statusTone,
                model: model,
                // Read only when needed: the block lookup reads the keychain.
                reconnecting: model.isLive ? "Reconnecting…" : container.reconnectingText()
            )
        }
        ToolbarItemGroup(placement: .topBarTrailing) {
            if usageDetailsOnScreen || ChatUsageIndicator.hasContent(usage: model.state.usage, planMeters: planMeters) {
                ChatUsageIndicator(
                    usage: model.state.usage,
                    planMeters: planMeters,
                    detailsOnScreen: $usageDetailsOnScreen
                )
            }
            Menu {
                if cwd != nil {
                    SessionGitMenuItems(
                        sessionId: sessionId,
                        workspaceName: sessionRow?.workspace_name,
                        capabilities: gitCapabilities,
                        navigate: { router.navigate(to: $0) }
                    )
                }
                Section {
                    Toggle(isOn: focusViewBinding) {
                        Label("Focus view", systemImage: "scope")
                    }
                    .accessibilityHint("Shows answers and questions only; the steps fold into one line")
                }
                Section {
                    if model.phase == .error, !model.sessionClosed {
                        Button {
                            model.restart()
                        } label: {
                            Label("Restart agent", systemImage: "arrow.clockwise")
                        }
                        .disabled(!model.isLive || model.restarting)
                    }
                    if model.offersNewConversation {
                        Button {
                            if model.newConversationNeedsConfirm {
                                confirmNewConversation = true
                            } else {
                                model.newConversation()
                            }
                        } label: {
                            Label("New conversation", systemImage: "plus.bubble")
                        }
                        .disabled(!model.canStartNew)
                        .accessibilityHint("Clears the chat and keeps the folder and settings")
                    }
                    if model.offersForkChat {
                        Button {
                            forkRequest = ChatForkRequest(itemId: nil)
                        } label: {
                            Label("Fork chat", systemImage: "arrow.triangle.branch")
                        }
                        .disabled(!model.canForkChat)
                        .accessibilityHint("Copies the conversation into a new chat; this one stays")
                    }
                    PreviewMenuItem(model: preview)
                    Button {
                        showSessionInfo = true
                    } label: {
                        Label("Session info", systemImage: "info.circle")
                    }
                    if let sessionRow, SessionDisplay.canStop(sessionRow.state) {
                        Button(role: .destructive) {
                            pendingStopAgentId = nil
                            pendingStop = sessionRow
                        } label: {
                            Label("Close session", systemImage: "stop.circle")
                        }
                    }
                }
            } label: {
                Image(systemName: "ellipsis.circle")
            }
            .menuOrder(.fixed)
            .accessibilityLabel("More options")
        }
    }

    // MARK: - Dock

    private var dock: some View {
        VStack(spacing: 0) {
            if let request = model.state.requests.first {
                ChatRequestCard(
                    model: model,
                    request: request,
                    moreWaiting: model.state.requests.count - 1,
                    bodyCap: max(120, screenHeight * 0.3),
                    signInFieldFocused: $signInFieldFocused,
                    collapsed: requestCollapsed
                )
                .id(request.id)
                .padding(EdgeInsets(top: signInTyping ? 4 : 12, leading: 12, bottom: hasPlanOrQueue && !signInTyping ? 0 : 4, trailing: 12))
            }
            // On a small phone there is no room above the keyboard for the
            // card and the composer both: while the sign-in code is typed,
            // the card alone stays; while a message is typed, the card
            // shrinks to its header line.
            if !signInTyping {
                if hasPlanOrQueue {
                    ChatCappedScroll(maxHeight: planQueueCap) { planAndQueue }
                }
                configChips
                if let suggestion = model.promptSuggestion {
                    ChatPromptSuggestionChip(text: suggestion) {
                        model.applyPromptSuggestion(suggestion)
                        composerFocused = true
                    }
                    .padding(EdgeInsets(top: 8, leading: 12, bottom: 0, trailing: 12))
                }
                ChatComposer(
                    model: model,
                    voice: voice,
                    focused: $composerFocused,
                    onOpenTemplates: { showTemplates = true },
                    onSaveTemplate: {
                        templateName = ""
                        showSaveTemplate = true
                    },
                    onExpand: { showFullScreenComposer = true }
                )
            }
        }
        .background(colors.surface)
        .overlay(alignment: .top) { PixelDivider() }
    }

    /// The focus flag alone could outlive the field, and the composer must
    /// never stay hidden without a code field on screen.
    private var signInTyping: Bool {
        guard signInFieldFocused, case .signIn(let signIn) = model.state.requests.first else { return false }
        return signIn.waiting && signIn.input != nil
    }

    private var requestCollapsed: Bool {
        composerFocused && !signInTyping
    }

    private var hasPlanOrQueue: Bool {
        !model.state.plan.isEmpty || !model.state.queue.isEmpty
    }

    /// Smaller while a request card is shown, which takes its own space.
    private var planQueueCap: CGFloat {
        model.state.requests.isEmpty ? max(160, screenHeight * 0.55) : max(100, screenHeight * 0.2)
    }

    private var planAndQueue: some View {
        VStack(spacing: 10) {
            if !model.state.plan.isEmpty {
                ChatPlanBar(plan: model.state.plan)
            }
            if !model.state.queue.isEmpty {
                ChatQueueList(model: model)
            }
        }
        .padding(EdgeInsets(top: model.state.requests.isEmpty ? 12 : 10, leading: 12, bottom: 4, trailing: 12))
    }

    @ViewBuilder
    private var configChips: some View {
        let chips = ChatConfigCategory.chipOptions(model.state.config)
        let hasOthers = !ChatConfigCategory.otherOptions(model.state.config).isEmpty
        if !chips.isEmpty || hasOthers {
            // Wraps onto a second line rather than scrolling, so no chip is out of sight.
            ChipFlowLayout(horizontalSpacing: 8, verticalSpacing: 0) {
                ForEach(chips) { option in
                    chip(option)
                }
                if hasOthers {
                    ChatConfigChip(icon: "gearshape", text: "", tone: .muted, accessibilityLabel: "More settings") {
                        showSettings = true
                    }
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 12)
            .disabled(!model.canAct)
        }
    }

    private func chip(_ option: ChatConfigOption) -> some View {
        let value = model.configValue(option)
        let current: String
        if case .string(let raw) = value {
            current = option.options.first { $0.value == raw }?.name ?? raw
        } else {
            current = option.name
        }
        var tone = PixelTone.muted
        if option.category == "mode", case .string(let raw) = value {
            tone = ChatConfigCategory.modeTone(raw, name: current)
        }
        return ChatConfigChip(
            icon: ChatConfigCategory.icon(option),
            text: current,
            tone: tone,
            accessibilityLabel: "\(option.name): \(current)"
        ) {
            pickingConfig = option
        }
    }

    // MARK: - Drawer edge

    /// The left edge opens the drawer, as on the terminal screen.
    private var edgePanStrip: some View {
        Color.clear
            .frame(width: 16)
            .frame(maxHeight: .infinity)
            .contentShape(Rectangle())
            .gesture(
                DragGesture(minimumDistance: 10)
                    .onChanged { value in
                        if !drawerOpen { drawerDrag = value.translation.width }
                    }
                    .onEnded { value in
                        drawerDrag = nil
                        if SideDrawer<EmptyView>.shouldOpen(
                            translation: value.translation.width,
                            velocity: value.velocity.width
                        ) {
                            drawerOpen = true
                        }
                    }
            )
            .accessibilityHidden(true)
            .allowsHitTesting(!drawerOpen)
    }

    // MARK: - Actions

    private func hideKeyboard() {
        ChatKeyboard.hide()
    }

    private var focusViewBinding: Binding<Bool> {
        Binding(
            get: { focusView },
            set: { on in
                focusView = on
                container.preferencesStore.setChatFocusView(on)
            }
        )
    }

    /// Stopping the session on screen moves to the nearest open session, or
    /// the list when none is left, unless the user moved on meanwhile.
    private func stopSession(_ id: String, agentId: String?, force: Bool, removeWorktree: Bool) async {
        let stopped: SessionsPanelModel.StoppedSession
        do {
            guard let result = try await panel.stopSession(
                id, agentId: agentId, force: force, removeWorktree: removeWorktree
            ) else { return }
            stopped = result
        } catch {
            model.noteReviewError()
            model.message = ToastMessage(text: "Failed to stop session: \(String(describing: error))", tone: .danger)
            return
        }
        let onScreenAgent = agentId == nil || agentId == panel.connectedAgentId
        guard onScreenAgent, id == sessionId else {
            model.message = ToastMessage(text: "Session stopped", tone: .ok)
            return
        }
        guard router.path.last == .sessionDetail(sessionId: id) else { return }
        model.markEndedByUser()
        guard let next = stopped.nextSessionId else {
            drawerOpen = false
            router.popTo(.sessionList)
            return
        }
        if drawerOpen {
            onSwitchAfterStop(next, id)
        } else {
            router.replaceLast(with: .sessionDetail(sessionId: next))
        }
    }

    /// Opens the chat this screen forked, as switching sessions does: the row
    /// first, as after a create, so the new screen does not read it as ended.
    private func openFork() {
        guard router.path.last == .sessionDetail(sessionId: sessionId), let forked = model.takeOpenedFork() else {
            return
        }
        if let row = forked.session {
            container.sessionRepository.noteCreatedSession(row)
        }
        guard awaitingFork else {
            model.message = ToastMessage(text: "Forked the chat. Open it from Sessions.", tone: .ok)
            return
        }
        awaitingFork = false
        // The chat the user goes on in, as after a create.
        container.preferencesStore.setLastUsedSessionId(forked.sessionId)
        drawerOpen = false
        router.replaceLast(with: .sessionDetail(sessionId: forked.sessionId))
    }

    private func checkSessionStillExists() {
        let repository = container.sessionRepository
        let isListed = repository.currentSessions.contains { $0.session_id == sessionId }
        guard model.noteSessionSnapshot(isListed: isListed, synced: repository.sessionsSynced) else { return }
        repository.notifySessionEnded(id: sessionId)
        router.popTo(.sessionList)
    }

    /// Read-only cold-start seed of the header (see the terminal screen).
    private func seedSessionRow() async {
        guard sessionRow == nil else { return }
        let list = try? await container.agentAPI.listSessions()
        guard sessionRow == nil else { return }
        sessionRow = list?.first { $0.session_id == sessionId }
        if let kind = sessionRow?.kind { voice.sessionKind = kind }
    }

    private func loadTemplates() async -> [TemplateDto] {
        guard let token = await container.userTokenProvider.userToken() else {
            model.message = ToastMessage(text: "Failed to load templates: not signed in", tone: .danger)
            return []
        }
        do {
            return try await container.centralAPI.listTemplates(userToken: token)
        } catch {
            // Closing the picker mid-load cancels its task: not a failure.
            if !Task.isCancelled, !(error is CancellationError) {
                model.message = ToastMessage(text: "Failed to load templates: \(ErrorText.message(for: error))", tone: .danger)
            }
            return []
        }
    }

    private func applyTemplate(_ template: TemplateDto) {
        model.insertTemplate(template)
        let centralAPI = container.centralAPI
        let tokens = container.userTokenProvider
        Task {
            guard let token = await tokens.userToken() else { return }
            _ = try? await centralAPI.touchTemplate(userToken: token, templateId: template.template_id)
        }
    }

    private func saveTemplate() {
        let name = templateName.trimmingCharacters(in: .whitespacesAndNewlines)
        let body = model.composerText
        guard !name.isEmpty, !body.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return }
        let centralAPI = container.centralAPI
        let tokens = container.userTokenProvider
        Task { [model] in
            guard let token = await tokens.userToken() else {
                model.message = ToastMessage(text: "Failed to save template: not signed in", tone: .danger)
                return
            }
            do {
                _ = try await centralAPI.createTemplate(userToken: token, name: name, body: body)
                model.message = ToastMessage(text: "Saved template \"\(name)\"", tone: .ok)
            } catch is CancellationError {
            } catch {
                model.message = ToastMessage(text: "Failed to save template: \(ErrorText.message(for: error))", tone: .danger)
            }
        }
    }

    private static func typeNames(_ types: [CustomAgentTypeDto]) -> [String: String] {
        Dictionary(types.map { ("custom_\($0.id)", $0.name) }, uniquingKeysWith: { _, last in last })
    }
}

@MainActor
enum ChatKeyboard {
    static func hide() {
        UIApplication.shared.sendAction(#selector(UIResponder.resignFirstResponder), to: nil, from: nil, for: nil)
    }
}

/// Title over the status line (Working · 12s, Waiting for you, …).
private struct ChatTitleView: View {
    let title: String
    let tone: PixelTone
    let model: ChatSessionModel
    /// The line while the chat is not live: the secure channel block when there is one.
    let reconnecting: String

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        VStack(spacing: 1) {
            HStack(spacing: 6) {
                PixelStatusSquare(tone: tone)
                    .accessibilityHidden(true)
                Text(title)
                    .font(MobaideTypography.chrome(15, relativeTo: .headline))
                    .foregroundStyle(colors.accent)
                    .lineLimit(1)
            }
            if model.isRunning && model.isLive && model.state.requests.isEmpty && !model.state.cancelling {
                TimelineView(.periodic(from: .now, by: 1)) { context in
                    statusText(ChatStatusLine.text(for: model, now: context.date, reconnecting: reconnecting))
                }
            } else {
                statusText(ChatStatusLine.text(for: model, now: Date(), reconnecting: reconnecting))
            }
        }
        .accessibilityElement(children: .combine)
        .onChange(of: ChatStatusLine.text(for: model, now: nil, reconnecting: reconnecting).text) { _, status in
            AccessibilityNotification.Announcement(status).post()
        }
    }

    private func statusText(_ line: (text: String, tone: PixelTone?)) -> some View {
        Text(line.text)
            .font(.caption2)
            .foregroundStyle(line.tone.map(colors.color) ?? colors.textMuted)
            .lineLimit(1)
            .monospacedDigit()
    }
}

/// The status line under the title; the first matching condition wins.
@MainActor
enum ChatStatusLine {
    /// With no `now` the running line leaves out the elapsed time.
    static func text(
        for model: ChatSessionModel,
        now: Date?,
        reconnecting: String = "Reconnecting…"
    ) -> (text: String, tone: PixelTone?) {
        if model.sessionClosed { return ("Session closed", nil) }
        if !model.isLive { return (reconnecting, nil) }
        if model.forking { return ("Forking the chat…", nil) }
        if !model.state.requests.isEmpty { return ("Waiting for you", .accent) }
        switch model.phase {
        case .starting: return ("Starting…", nil)
        case .loading: return ("Opening the session…", nil)
        default: break
        }
        if model.state.cancelling { return ("Stopping…", nil) }
        switch model.phase {
        case .running:
            if let retry = model.state.retry { return (ChatDates.retryText(retry), nil) }
            // The turn waits only on background work it started (a Copilot async shell).
            let label = model.state.background == .waiting ? "Background task" : "Working"
            guard let now, let started = model.state.turnStartedAt.flatMap(ChatDates.parse) else { return (label, nil) }
            return ("\(label) · \(elapsed(max(0, now.timeIntervalSince(started))))", nil)
        case .error: return ("Stopped", .danger)
        case .stopped: return ("Session closed", nil)
        default: break
        }
        // The turn ended but left work running; the composer still takes a message.
        switch model.state.background {
        case .working: return ("Working in background", nil)
        case .waiting: return ("Background task", nil)
        case nil: return ("Ready", nil)
        }
    }

    static func elapsed(_ seconds: TimeInterval) -> String {
        let total = Int(seconds)
        let hours = total / 3600
        let minutes = (total % 3600) / 60
        let secs = total % 60
        if hours > 0 { return String(format: "%dh %02dm", hours, minutes) }
        if minutes > 0 { return String(format: "%dm %02ds", minutes, secs) }
        return "\(secs)s"
    }
}

enum ChatDates {
    static func parse(_ raw: String) -> Date? {
        if let date = try? Date(raw, strategy: .iso8601) { return date }
        return try? Date(raw, strategy: Date.ISO8601FormatStyle(includingFractionalSeconds: true))
    }

    /// "Usage limit reached. Continues automatically at 5:30 PM." in local
    /// time, with the date first when it is not today.
    static func limitWaitText(_ continuesAt: String, now: Date = Date(), calendar: Calendar = .current) -> String {
        guard let date = parse(continuesAt) else {
            return "Usage limit reached. Continues automatically when it resets."
        }
        return "Usage limit reached. Continues automatically at \(clock(date, now: now, calendar: calendar))."
    }

    /// "5:30 PM" in local time, with the date first when it is not today.
    static func clock(_ date: Date, now: Date, calendar: Calendar = .current) -> String {
        let time = date.formatted(date: .omitted, time: .shortened)
        if calendar.isDate(date, inSameDayAs: now) { return time }
        return "\(date.formatted(.dateTime.month(.abbreviated).day())), \(time)"
    }

    /// "Retry 2 at 5:30 PM · Rate limit": the model call failed and the agent
    /// retries it then, in local time. The time comes first: a narrow header
    /// cuts the end of the line.
    static func retryText(_ retry: ChatRetry) -> String {
        let reason = switch retry.reason {
        case "rate_limit": "Rate limit"
        case "overloaded": "Model overloaded"
        // Not the agent's message: it can be long.
        default: "Model error"
        }
        let at = retry.retryAt.flatMap(parse).map { " at \($0.formatted(date: .omitted, time: .shortened))" } ?? ""
        return "Retry \(retry.attempt)\(at) · \(reason)"
    }

    /// "Just now", "5 min ago", "3 h ago", "Yesterday", "4 days ago", then a date.
    static func relative(_ date: Date, now: Date = Date(), calendar: Calendar = .current) -> String {
        let seconds = now.timeIntervalSince(date)
        if seconds < 60 { return "Just now" }
        if seconds < 3600 { return "\(Int(seconds / 60)) min ago" }
        if calendar.isDateInToday(date) { return "\(Int(seconds / 3600)) h ago" }
        if calendar.isDateInYesterday(date) { return "Yesterday" }
        let days = calendar.dateComponents([.day], from: calendar.startOfDay(for: date), to: calendar.startOfDay(for: now)).day ?? 0
        if days < 7 { return "\(days) days ago" }
        let sameYear = calendar.component(.year, from: date) == calendar.component(.year, from: now)
        return date.formatted(sameYear ? .dateTime.month(.abbreviated).day() : .dateTime.year().month(.abbreviated).day())
    }
}

/// The terminal's `.terminal-overlay` chip.
struct ChatOverlayChip: View {
    let text: String

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        Text(text)
            .chromeText()
            .foregroundStyle(colors.text)
            .padding(EdgeInsets(top: 6, leading: 14, bottom: 6, trailing: 14))
            .background(colors.surface.opacity(0.92))
            .pixelRing(colors.rule)
            .padding(.top, 8)
            .allowsHitTesting(false)
            .accessibilityAddTraits(.updatesFrequently)
    }
}

/// Agent, folder and session ID, each copyable and shown in full.
private struct ChatSessionInfoSheet: View {
    let agent: ChatAgentInfo?
    let cwd: String?
    let acpSessionId: String?

    @Environment(\.dismiss) private var dismiss

    private var agentText: String? {
        guard let agent else { return nil }
        let name = agent.displayName ?? ""
        let text = [name, agent.version ?? ""].filter { !$0.isEmpty }.joined(separator: " ")
        return text.isEmpty ? nil : text
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: 12) {
                    if let agentText {
                        CopyableCodeBlock(label: "Agent", code: agentText, singleLine: false)
                    }
                    if let cwd {
                        CopyableCodeBlock(label: "Folder", code: cwd, singleLine: false)
                    }
                    if let acpSessionId {
                        CopyableCodeBlock(label: "Session ID", code: acpSessionId, singleLine: false)
                    }
                    if agentText == nil, cwd == nil, acpSessionId == nil {
                        PixelEmptyState("No details yet", systemImage: "info.circle")
                    }
                }
                .padding(16)
            }
            .pixelScreenBackground()
            .navigationTitle("Session info")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { dismiss() }
                }
            }
        }
        .pixelSheet()
        .presentationDetents([.medium, .large])
    }
}

/// The fork the dialog asks about: up to the answer `itemId`, or (nil) the whole chat.
struct ChatForkRequest: Identifiable, Equatable {
    let itemId: String?

    var id: String { itemId ?? "chat" }
}

/// Confirms `fork`, as on Android and web. The chat's confirms are alerts, not
/// confirmation dialogs: iOS 26 shows those as a popover anchored to the whole
/// screen, which points at an unrelated message.
private struct ChatForkConfirm: ViewModifier {
    @Binding var request: ChatForkRequest?
    let confirm: (ChatForkRequest) -> Void

    private var isPresented: Binding<Bool> {
        Binding(get: { request != nil }, set: { if !$0 { request = nil } })
    }

    func body(content: Content) -> some View {
        content.alert(
            request?.itemId == nil ? "Fork this chat?" : "Fork from here?",
            isPresented: isPresented,
            presenting: request
        ) { request in
            Button("Fork") { confirm(request) }
            Button("Cancel", role: .cancel) {}
        } message: { request in
            Text(request.itemId == nil
                ? "Start a new chat with a copy of this conversation? This chat stays as it is. Both chats work in the same folder."
                : "Start a new chat with the conversation up to this answer? This chat stays as it is. Files on your PC are not changed back.")
        }
    }
}

private struct NewConversationConfirm: ViewModifier {
    @Binding var isPresented: Bool
    let message: String
    let confirm: () -> Void

    func body(content: Content) -> some View {
        content.alert("Start a new conversation?", isPresented: $isPresented) {
            Button("New conversation", action: confirm)
            Button("Cancel", role: .cancel) {}
        } message: {
            Text(message)
        }
    }
}
