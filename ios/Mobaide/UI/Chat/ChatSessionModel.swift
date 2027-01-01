import Foundation
import Observation
import UIKit

/// An image picked for the next prompt: already downscaled and encoded.
struct ChatComposerImage: Identifiable {
    let id = UUID()
    let payload: ChatImagePayload
    let thumbnail: UIImage
}

/// One rich-answer card's view state, kept by the model so a card scrolled out
/// of the list or a chat opened again comes back as it was left. It is never
/// sent or stored: inputs reach the agent only in the message of a tap.
@MainActor
@Observable
final class ChatCardState {
    /// What the user changed, by path name; an input it does not name keeps its start value.
    var values: [String: ChatCardValue] = [:]
    /// The id of the block each Tabs shows, by the id of the Tabs, once the user has picked one.
    var shownTabs: [String: String] = [:]
    /// The filter text of each filterable picker, by path name. Never sent.
    var filters: [String: String] = [:]
    var showsText = false
    /// A tap is on its way or was sent: the card takes no more taps here.
    fileprivate(set) var sent = false
    /// The queue id of a tap the agent queued: removing that message undoes the tap.
    fileprivate(set) var queueId: String?
}

/// Owns one chat session's socket and its client copy of the timeline. Cached
/// by `ChatSessionStore`, so switching sessions re-renders at once and a
/// reopened socket syncs only the missed events.
///
/// The socket stays open while the screen is on screen (or a session-scoped
/// child screen holds it) and the app is active; otherwise it detaches after
/// `detachGrace`. Commands carry `<clientId>-<n>` ids; results for other ids
/// come from other clients and are ignored.
@MainActor
@Observable
final class ChatSessionModel {
    enum Connection: Equatable {
        case connecting
        case live
        case detached
        case closed
    }

    static let maxImages = 4
    static let maxImageBase64 = 1_500_000
    static let imageLoadTimeout: Duration = .seconds(120)
    /// All images of one prompt together; the frame must stay under the
    /// relay's 4 MiB limit.
    static let maxImagesBase64Total = 3_500_000
    static let maxPromptLength = 100_000
    static let detachGrace: Duration = .seconds(20)
    /// A result comes at once or within the agent's 20 s config timeout; a
    /// large frame gets extra time per MB to upload.
    static let commandTimeout: Duration = .seconds(30)
    static let commandTimeoutPerMegabyte: Duration = .seconds(20)
    static let connectionDroppedNotice = "The connection dropped. Check that the message was sent."

    let sessionId: String

    private(set) var items: [ChatItem] = []
    private(set) var state = ChatState() {
        didSet {
            syncReviewMeter()
            spendSuggestionIfDrafting()
        }
    }
    private(set) var hasSnapshot = false
    private(set) var truncated = false
    /// Bumped on every timeline content change; drives auto-follow.
    private(set) var itemsVersion = 0
    /// Bumped when the user sends: the timeline jumps to the bottom and follows.
    private(set) var followRequests = 0
    private(set) var connection: Connection = .connecting {
        didSet { syncReviewMeter() }
    }
    /// The `s` frame said `stopped`, or the session left the agent's list:
    /// the session is gone for good.
    private(set) var sessionClosed = false {
        didSet { syncReviewMeter() }
    }

    var composerText = "" {
        didSet {
            spendSuggestionIfDrafting()
            refreshMentions()
        }
    }
    /// The suggestion the user used or typed over: it does not come back when
    /// the composer is empty again.
    private(set) var spentPromptSuggestion: String?
    /// The composer's selection in character offsets (iOS 18+); nil inserts at the end.
    var composerSelection: Range<Int>? {
        didSet { refreshMentions() }
    }
    /// The agent's matches for the `@` token at the cursor; empty when none applies.
    private(set) var mentionFiles: [SessionFileEntry] = []
    private(set) var composerCursorRequest = 0
    private(set) var attachments: [ChatComposerImage] = [] {
        didSet { spendSuggestionIfDrafting() }
    }
    private(set) var preparingImages = 0 {
        didSet { spendSuggestionIfDrafting() }
    }
    private var pendingImageLoads: Set<UUID> = []
    var message: ToastMessage?

    /// Request id → the option id (or form action) being sent.
    private(set) var answering: [String: String] = [:]
    private(set) var formErrors: [String: String] = [:]
    private(set) var configOverrides: [String: ChatConfigValue] = [:]
    /// Queued messages with a remove or a Send now in flight.
    private(set) var dequeuing: Set<String> = []
    private(set) var restarting = false
    /// A `new_conversation` this client sent has no result yet.
    private(set) var startingNew = false
    /// A `fork` this client sent has no result yet.
    private(set) var forking = false
    /// The answer that fork keeps the chat up to; nil for the whole chat.
    private(set) var forkingItemId: String?
    /// The chat this screen forked, until the screen opens it.
    private(set) var openedFork: ChatForkResult?
    /// Subagents with a Stop in flight, until their item changes or the stop fails.
    private(set) var stoppingSubagents: Set<String> = []
    /// Rows the user expanded; kept here so a row scrolled out of the lazy
    /// list comes back the way it was left.
    private(set) var expandedItems: Set<String> = []
    /// Rich-answer card states by item id.
    @ObservationIgnored private var cardStates: [String: ChatCardState] = [:]

    /// The `@` token (start, query) the last listing was asked for, so cursor moves do not ask again.
    @ObservationIgnored private var mentionRequest: (start: Int, query: String)?
    @ObservationIgnored private var mentionTask: Task<Void, Never>?
    /// Files picked from the `@` suggestions for the draft, as their tokens name them.
    @ObservationIgnored private var pickedMentions: [String] = []
    @ObservationIgnored private let listSessionFiles: SessionFilesLister?

    @ObservationIgnored private var timeline = ChatTimeline()
    @ObservationIgnored private let clientId = String(UUID().uuidString.prefix(8)).lowercased()
    @ObservationIgnored private var commandCounter = 0
    @ObservationIgnored private var pending: [String: PendingCommand] = [:]
    @ObservationIgnored private var deadlines: [String: Task<Void, Never>] = [:]
    @ObservationIgnored private var lastSync: (request: ChatTimeline.SyncRequest, at: Date)?

    @ObservationIgnored private let webSocketFactory: WebSocketCoreFactory
    @ObservationIgnored private let sessionManager: SessionManager
    @ObservationIgnored private let tokenStore: TokenStore
    @ObservationIgnored private let foregroundSessionTracker: ForegroundSessionTracker
    @ObservationIgnored private let reviewPrompt: ReviewPromptCoordinator
    @ObservationIgnored private var core: WebSocketCore?
    @ObservationIgnored private var eventTask: Task<Void, Never>?
    @ObservationIgnored private var sendTask: Task<Void, Never>?
    @ObservationIgnored private var detachTask: Task<Void, Never>?
    @ObservationIgnored private let outbound: AsyncStream<Outbound>
    @ObservationIgnored private let outboundContinuation: AsyncStream<Outbound>.Continuation
    /// Chat screens showing this model. Usually one, but two can overlap: a
    /// push of the same session, or a new screen that appears before the old one
    /// disappears. A single flag would read "hidden" while one is on screen.
    @ObservationIgnored private var visibleScreens = 0
    private var screenVisible: Bool { visibleScreens > 0 }
    @ObservationIgnored private var appActive = true
    /// Healthy use of this visit, for the review prompt.
    @ObservationIgnored private var reviewMeter = HealthyTimeMeter()
    /// The user stopped this session, so leaving it is a clean end rather than a failure.
    @ObservationIgnored private var endedByUser = false
    @ObservationIgnored private var isTornDown = false
    /// Once the session is known to exist it is never treated as missing: a
    /// session that ends while the user reads it keeps its timeline on screen.
    @ObservationIgnored private var everSeenAlive = false
    @ObservationIgnored private var sessionEndedEmitted = false

    private struct Outbound: Sendable {
        let commandId: String?
        let data: Data
    }

    private enum PendingCommand {
        case prompt(text: String, images: [ChatComposerImage], mentions: [String])
        case setConfig(configId: String)
        case respond(requestId: String)
        case signIn(requestId: String)
        case dequeue(queueId: String)
        case steer(queueId: String)
        case cancel
        case cancelSubagent(subagentId: String)
        case restart
        case newConversation
        case fork
        /// A tap on a button of the card of item `itemId`.
        case cardPrompt(itemId: String)

        var configId: String? {
            if case .setConfig(let configId) = self { return configId }
            return nil
        }

        var isPrompt: Bool {
            switch self {
            case .prompt, .cardPrompt: return true
            default: return false
            }
        }
    }

    init(
        sessionId: String,
        webSocketFactory: WebSocketCoreFactory,
        sessionManager: SessionManager,
        tokenStore: TokenStore,
        foregroundSessionTracker: ForegroundSessionTracker,
        reviewPrompt: ReviewPromptCoordinator,
        listSessionFiles: SessionFilesLister? = nil
    ) {
        self.sessionId = sessionId
        self.webSocketFactory = webSocketFactory
        self.sessionManager = sessionManager
        self.tokenStore = tokenStore
        self.foregroundSessionTracker = foregroundSessionTracker
        self.reviewPrompt = reviewPrompt
        self.listSessionFiles = listSessionFiles
        (outbound, outboundContinuation) = AsyncStream.makeStream(of: Outbound.self)
    }

    // MARK: - Derived state

    var phase: ChatPhase { state.phase }
    var isLive: Bool { connection == .live }
    var isRunning: Bool { phase == .running }
    var isLoading: Bool { !hasSnapshot || phase == .starting || phase == .loading }

    /// Whether commands can reach a running agent.
    var canAct: Bool {
        isLive && !sessionClosed && phase != .error && phase != .stopped
    }

    var hasDraft: Bool {
        !composerText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || !attachments.isEmpty
    }

    var canSend: Bool { canAct && hasDraft && preparingImages == 0 }

    var showsStop: Bool { isRunning && !hasDraft }

    /// The agent's predicted next prompt, while the chat can take it now: an
    /// empty composer, ready, live, not restarting, with no request card and no
    /// queued message, except those that wait for the user after a restart.
    var promptSuggestion: String? {
        guard let suggestion = state.promptSuggestions.first, suggestion != spentPromptSuggestion,
              isLive, !sessionClosed, !restarting, !startingNew, phase == .ready,
              state.requests.isEmpty, state.queue.isEmpty || state.queueHeld,
              composerText.isEmpty, attachments.isEmpty, preparingImages == 0
        else { return nil }
        return suggestion
    }

    /// Fills the composer with `text`, the cursor at the end. It never sends:
    /// the user reads or edits it, then taps Send.
    func applyPromptSuggestion(_ text: String) {
        spentPromptSuggestion = text
        composerText = text
        composerSelection = nil
        if #available(iOS 18.0, *) {
            composerSelection = composerText.count..<composerText.count
            composerCursorRequest += 1
        }
    }

    /// Spent once the composer gets content. A withdrawn list (a new turn)
    /// resets it, so the next turn may offer the same text again.
    private func spendSuggestionIfDrafting() {
        guard let suggestion = state.promptSuggestions.first else {
            if spentPromptSuggestion != nil { spentPromptSuggestion = nil }
            return
        }
        guard suggestion != spentPromptSuggestion,
              !composerText.isEmpty || !attachments.isEmpty || preparingImages > 0
        else { return }
        spentPromptSuggestion = suggestion
    }

    var canAttachImages: Bool { state.promptImages && attachments.count + preparingImages < Self.maxImages }

    /// The tool call ids a pending permission request is waiting on.
    var waitingToolIds: Set<String> {
        Set(state.requests.compactMap(\.toolCallId))
    }

    func configValue(_ option: ChatConfigOption) -> ChatConfigValue {
        configOverrides[option.id] ?? option.value
    }

    // MARK: - Lifecycle

    func markVisible() {
        visibleScreens += 1
        if visibleScreens == 1 {
            reviewPrompt.terminalVisitStarted()
        }
        foregroundSessionTracker.setVisible(sessionId)
        syncWatch()
    }

    func markHidden() {
        guard visibleScreens > 0 else { return }
        visibleScreens -= 1
        guard visibleScreens == 0 else { return }
        reportReviewVisit()
        foregroundSessionTracker.clearVisible(sessionId)
        syncWatch()
    }

    func setAppActive(_ active: Bool) {
        // Every appearing screen reports the scene phase; only a change matters.
        guard active != appActive else { return }
        appActive = active
        syncWatch()
    }

    func markEndedByUser() {
        endedByUser = true
    }

    /// An error the chat screen showed the user, e.g. a failed stop.
    func noteReviewError() {
        reviewPrompt.noteError()
    }

    /// Read before the hide takes effect: a visit ends cleanly when the user
    /// stopped the session or the agent is still reachable as they leave.
    private func reportReviewVisit() {
        let endedCleanly = endedByUser || isReviewHealthyConnection
        reviewPrompt.recordTerminalVisit(healthySeconds: reviewMeter.finish(), endedCleanly: endedCleanly)
        endedByUser = false
    }

    private var isReviewHealthyConnection: Bool {
        isLive && !sessionClosed && phase != .error
    }

    private func syncReviewMeter() {
        reviewMeter.update(healthy: screenVisible && appActive && isReviewHealthyConnection)
    }

    /// Opens the socket at once when the session is read, and detaches after a
    /// grace when it is not: a quick trip to a child screen or another session
    /// keeps the socket, a longer absence costs one sync on return.
    private func syncWatch() {
        syncReviewMeter()
        guard !isTornDown else { return }
        if screenVisible && appActive {
            detachTask?.cancel()
            detachTask = nil
            if core == nil {
                openConnection()
            } else if connection != .live, let core {
                Task { await core.forceReconnect() }
            }
            return
        }
        guard detachTask == nil, core != nil else { return }
        detachTask = Task { [weak self] in
            try? await Task.sleep(for: Self.detachGrace)
            guard !Task.isCancelled, let self else { return }
            self.detachTask = nil
            if self.foregroundSessionTracker.isHeld(self.sessionId) && self.appActive {
                self.syncWatch()
                return
            }
            self.detach()
        }
    }

    private func openConnection() {
        guard !isTornDown, core == nil else { return }
        connection = .connecting
        let core = webSocketFactory.make(
            SessionSocketURL.provider(sessionId: sessionId, tokenStore: tokenStore, sessionManager: sessionManager),
            { [sessionManager] in await sessionManager.isLoggedIn() }
        )
        self.core = core
        eventTask = Task { [weak self] in
            for await event in core.events {
                await self?.handle(event)
            }
        }
        if sendTask == nil {
            sendTask = Task { [weak self, outbound] in
                for await item in outbound {
                    guard let current = self?.core else {
                        self?.sendFailed(item.commandId)
                        continue
                    }
                    self?.armDeadline(item.commandId, frameBytes: item.data.count)
                    if await !current.send(binary: item.data) {
                        self?.sendFailed(item.commandId)
                    }
                }
            }
        }
        Task { await core.connect() }
    }

    private func detach() {
        guard let core else { return }
        self.core = nil
        eventTask?.cancel()
        eventTask = nil
        connection = .detached
        dropInFlight()
        Task { await core.disconnect() }
    }

    /// The session left the agent's session list: show it as closed, not as
    /// reconnecting, and keep the timeline readable.
    func markSessionClosed() {
        sessionClosed = true
    }

    func disconnect() {
        isTornDown = true
        cancelDeadlines()
        detachTask?.cancel()
        eventTask?.cancel()
        sendTask?.cancel()
        outboundContinuation.finish()
        connection = .closed
        if screenVisible {
            foregroundSessionTracker.clearVisible(sessionId)
        }
        if let core {
            self.core = nil
            Task { await core.disconnect() }
        }
    }

    /// Feeds the agent's session list in; `true` exactly once when it proves
    /// this session never existed (a stale deep link), so the screen can leave.
    func noteSessionSnapshot(isListed: Bool, synced: Bool) -> Bool {
        if isListed || hasSnapshot {
            everSeenAlive = true
            return false
        }
        guard synced, !everSeenAlive, !sessionEndedEmitted else { return false }
        sessionEndedEmitted = true
        return true
    }

    // MARK: - Inbound

    private func handle(_ event: WebSocketEvent) async {
        switch event {
        case .connected:
            connection = .live
            lastSync = nil
            requestSync(timeline.syncRequest)
        case .binary(let data):
            await handleBinary(data)
        case .disconnected, .tokenRejected, .accountRemoved, .incompatibleServer:
            connectionLost()
        case .message, .error:
            break
        }
    }

    private func handleBinary(_ data: Data) async {
        guard let type = data.first else { return }
        switch type {
        case ChatFrameType.agent:
            let payload = Data(data.dropFirst())
            // Snapshots can reach megabytes; parse those off the main actor.
            let frame = payload.count > 32_768
                ? await Task.detached(priority: .userInitiated) { ChatServerFrame.decode(payload) }.value
                : ChatServerFrame.decode(payload)
            guard let frame, !isTornDown else { return }
            apply(frame)
        case TerminalFrameType.state:
            let status = Self.parseStatus(data.dropFirst())
            if status == "stopped" || status == "crashed" {
                sessionClosed = true
            }
        default:
            break
        }
    }

    private func apply(_ frame: ChatServerFrame) {
        if case .result(let result) = frame {
            handleResult(result)
            return
        }
        let epochBefore = timeline.epoch
        let (changes, sync) = timeline.apply(frame)
        if let epochBefore, timeline.epoch != epochBefore {
            // A restarted agent counts its queue ids from the start again.
            for state in cardStates.values { state.queueId = nil }
        }
        if case .snapshot = frame {
            lastSync = nil
            let inFlight = Set(pending.values.compactMap(\.configId))
            configOverrides = configOverrides.filter { inFlight.contains($0.key) }
        }
        if changes.contains(.items) {
            if !stoppingSubagents.isEmpty {
                pruneStoppingSubagents(old: items, new: timeline.items)
            }
            items = timeline.items
            truncated = timeline.truncated
            itemsVersion &+= 1
        }
        if timeline.state != state {
            state = timeline.state
            pruneOptimisticState()
        }
        if !hasSnapshot, timeline.hasSnapshot {
            hasSnapshot = true
        }
        if let sync {
            requestSync(sync)
        }
    }

    /// A sync already asked for is not repeated for a few seconds: frames that
    /// arrive while its answer is on the way would otherwise each ask again.
    private func requestSync(_ request: ChatTimeline.SyncRequest) {
        if let lastSync, lastSync.request == request, Date().timeIntervalSince(lastSync.at) < 3 {
            return
        }
        lastSync = (request, Date())
        enqueue(.sync(id: nextCommandId(), epoch: request.epoch, afterSeq: request.afterSeq), pending: nil)
    }

    private func pruneStoppingSubagents(old: [ChatItem], new: [ChatItem]) {
        func subagent(_ id: String, _ items: [ChatItem]) -> ChatSubagent? {
            for item in items {
                if case .subagent(let subagent) = item.body, subagent.subagentId == id { return subagent }
            }
            return nil
        }
        stoppingSubagents = stoppingSubagents.filter { id in
            guard let current = subagent(id, new) else { return false }
            return current == subagent(id, old)
        }
    }

    private func pruneOptimisticState() {
        let requestIds = Set(state.requests.map(\.id))
        answering = answering.filter { requestIds.contains($0.key) }
        formErrors = formErrors.filter { requestIds.contains($0.key) }
        let queueIds = Set(state.queue.map(\.id))
        dequeuing = dequeuing.filter { queueIds.contains($0) }
        configOverrides = configOverrides.filter { entry in
            state.config.first { $0.id == entry.key }?.value != entry.value
        }
        if restarting, phase != .error {
            restarting = false
        }
    }

    private func handleResult(_ result: ChatResultFrame) {
        guard let id = result.id, let command = takePending(id) else { return }
        switch command {
        case .prompt(let text, let images, let mentions):
            guard !result.ok else { return }
            restoreDraft(text: text, images: images, mentions: mentions)
            message = ToastMessage(text: result.error ?? "The message was not sent", tone: .danger)
        case .setConfig(let configId):
            guard !result.ok else { return }
            configOverrides[configId] = nil
            message = ToastMessage(text: result.error ?? "The setting was not changed", tone: .danger)
        case .respond(let requestId):
            // An answered request keeps its spinner until the state drops it;
            // a late duplicate answer counts as answered.
            guard !result.ok, result.error != "This request was already answered" else { return }
            answering[requestId] = nil
            let error = result.error ?? "The answer was not accepted"
            if case .form? = state.requests.first(where: { $0.id == requestId }) {
                formErrors[requestId] = error
            } else {
                message = ToastMessage(text: error, tone: .danger)
            }
        case .dequeue(let queueId):
            guard !result.ok else {
                // The queued tap of a card was removed: nothing was sent.
                for state in cardStates.values where state.queueId == queueId {
                    state.sent = false
                    state.queueId = nil
                }
                return
            }
            dequeuing.remove(queueId)
            if let error = result.error, error != "This message was already sent" {
                message = ToastMessage(text: error, tone: .danger)
            }
        case .steer(let queueId):
            // A message the turn did not take stays queued and runs next.
            dequeuing.remove(queueId)
            if !result.ok, let error = result.error, error != "This message was already sent" {
                message = ToastMessage(text: error, tone: .danger)
            }
        case .cancel:
            if !result.ok, let error = result.error {
                message = ToastMessage(text: error, tone: .danger)
            }
        case .cancelSubagent(let subagentId):
            guard !result.ok else { return }
            stoppingSubagents.remove(subagentId)
            message = ToastMessage(text: result.error ?? "The subagent was not stopped", tone: .danger)
        case .restart:
            restarting = false
            if !result.ok {
                message = ToastMessage(text: result.error ?? "The agent did not restart", tone: .danger)
            }
        case .newConversation:
            startingNew = false
            if !result.ok {
                message = ToastMessage(text: result.error ?? "Could not start a new conversation", tone: .danger)
            }
        case .fork:
            forking = false
            forkingItemId = nil
            guard result.ok else {
                reviewPrompt.noteError()
                message = ToastMessage(text: result.error ?? "Could not fork the chat", tone: .danger)
                return
            }
            guard let forked = ChatForkResult(data: result.data) else {
                message = ToastMessage(text: "Could not open the forked chat", tone: .danger)
                return
            }
            openedFork = forked
        case .signIn(let requestId):
            // The request stays across its stages, so the spinner ends with the result.
            answering[requestId] = nil
            if !result.ok {
                formErrors[requestId] = result.error ?? "The sign-in did not respond"
            }
        case .cardPrompt(let itemId):
            guard result.ok else {
                cardStates[itemId]?.sent = false
                message = ToastMessage(text: result.error ?? "Could not send", tone: .danger)
                return
            }
            cardStates[itemId]?.queueId = Self.queueId(of: result.data)
        }
    }

    /// The `queue_id` of a `prompt` answer that queued the message.
    private static func queueId(of data: JSONValue?) -> String? {
        guard case .object(let fields)? = data, fields["queued"] == .bool(true),
              case .string(let id)? = fields["queue_id"]
        else { return nil }
        return id
    }

    private func connectionLost() {
        if connection != .closed, connection != .detached {
            connection = .connecting
        }
        dropInFlight()
    }

    /// A dropped socket loses the answers to whatever was in flight; the next
    /// sync shows the real state, so the optimistic marks are cleared. Prompts
    /// already handed to the socket go back to the composer, newest first so
    /// the restored draft keeps the sent order; queued ones are sent after the
    /// reconnect.
    private func dropInFlight() {
        let lostPrompts = pending.compactMap { id, command -> String? in
            guard command.isPrompt, deadlines[id] != nil else { return nil }
            return id
        }
        for id in lostPrompts.sorted(by: { Self.commandNumber($0) > Self.commandNumber($1) }) {
            sendFailed(id, promptNotice: Self.connectionDroppedNotice)
        }
        cancelDeadlines()
        answering = [:]
        dequeuing = []
        configOverrides = [:]
        restarting = false
        startingNew = false
        forking = false
        forkingItemId = nil
        stoppingSubagents = []
        pending = pending.filter { _, command in command.isPrompt }
    }

    private func sendFailed(_ commandId: String?, promptNotice: String = "Not sent. Check the connection.") {
        guard let commandId, let command = takePending(commandId) else { return }
        switch command {
        case .prompt(let text, let images, let mentions):
            restoreDraft(text: text, images: images, mentions: mentions)
            message = ToastMessage(text: promptNotice, tone: .danger)
        case .setConfig(let configId):
            configOverrides[configId] = nil
        case .respond(let requestId), .signIn(let requestId):
            answering[requestId] = nil
        case .dequeue(let queueId), .steer(let queueId):
            dequeuing.remove(queueId)
        case .restart:
            restarting = false
        case .newConversation:
            startingNew = false
        case .fork:
            forking = false
            forkingItemId = nil
        case .cancelSubagent(let subagentId):
            stoppingSubagents.remove(subagentId)
        case .cardPrompt(let itemId):
            cardStates[itemId]?.sent = false
            message = ToastMessage(text: promptNotice, tone: .danger)
        case .cancel:
            break
        }
    }

    private func takePending(_ commandId: String) -> PendingCommand? {
        deadlines.removeValue(forKey: commandId)?.cancel()
        return pending.removeValue(forKey: commandId)
    }

    /// `NWConnection.send` succeeds once TCP takes the bytes, so on a half-open
    /// socket a command would wait for minutes with no answer.
    private func armDeadline(_ commandId: String?, frameBytes: Int) {
        guard let commandId, !isTornDown, pending[commandId] != nil else { return }
        let timeout = Self.commandTimeout + Self.commandTimeoutPerMegabyte * (Double(frameBytes) / 1_000_000)
        deadlines[commandId]?.cancel()
        deadlines[commandId] = Task { [weak self] in
            try? await Task.sleep(for: timeout)
            guard !Task.isCancelled, let self else { return }
            self.commandTimedOut(commandId)
        }
    }

    /// `forceReconnect()` emits no `.disconnected`, so the loss is applied here.
    private func commandTimedOut(_ commandId: String) {
        guard !isTornDown, pending[commandId] != nil else { return }
        sendFailed(commandId, promptNotice: Self.connectionDroppedNotice)
        connectionLost()
        if let core {
            Task { await core.forceReconnect() }
        }
    }

    private func cancelDeadlines() {
        for task in deadlines.values {
            task.cancel()
        }
        deadlines = [:]
    }

    private func restoreDraft(text: String, images: [ChatComposerImage], mentions: [String]) {
        if composerText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            composerText = text
        } else if !text.isEmpty {
            composerText = text + "\n" + composerText
        }
        composerSelection = nil
        pickedMentions = mentions + pickedMentions.filter { !mentions.contains($0) }
        var total = 0
        attachments = (images + attachments).prefix(Self.maxImages).filter { image in
            total += image.payload.data.utf8.count
            return total <= Self.maxImagesBase64Total
        }
    }

    // MARK: - Commands

    private func nextCommandId() -> String {
        commandCounter += 1
        return "\(clientId)-\(commandCounter)"
    }

    private static func commandNumber(_ commandId: String) -> Int {
        commandId.split(separator: "-").last.flatMap { Int($0) } ?? 0
    }

    private func enqueue(_ command: ChatCommand, pending entry: PendingCommand?) {
        if let entry {
            pending[command.id] = entry
        }
        outboundContinuation.yield(Outbound(commandId: entry == nil ? nil : command.id, data: command.encoded))
    }

    func send() {
        guard canSend else { return }
        let text = composerText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard text.count <= Self.maxPromptLength else {
            message = ToastMessage(text: "The message is too long", tone: .danger)
            return
        }
        let images = attachments
        let mentions = ChatMentions.inText(text, picked: pickedMentions)
        pickedMentions = []
        composerText = ""
        composerSelection = nil
        attachments = []
        followRequests &+= 1
        let id = nextCommandId()
        enqueue(
            .prompt(id: id, text: text, images: images.map(\.payload), mentions: mentions),
            pending: .prompt(text: text, images: images, mentions: mentions)
        )
    }

    /// The view state of the card of item `itemId`, made on first use.
    func cardState(_ itemId: String) -> ChatCardState {
        if let state = cardStates[itemId] { return state }
        let state = ChatCardState()
        cardStates[itemId] = state
        return state
    }

    /// A tap on a card's button sends its message as a normal prompt, so it
    /// queues while a turn runs, and turns the card off in this app.
    func sendCardAction(_ card: ChatCard, itemId: String, buttonId: String) {
        let cardState = cardState(itemId)
        guard canAct, !cardState.sent,
              let text = card.actionMessage(buttonId: buttonId, values: cardState.values)
        else { return }
        cardState.sent = true
        cardState.queueId = nil
        followRequests &+= 1
        enqueue(.prompt(id: nextCommandId(), text: text, images: []), pending: .cardPrompt(itemId: itemId))
    }

    func stop() {
        guard isLive, isRunning, !state.cancelling else { return }
        enqueue(.cancel(id: nextCommandId()), pending: .cancel)
    }

    func cancelSubagent(_ subagentId: String) {
        guard isLive, !stoppingSubagents.contains(subagentId) else { return }
        stoppingSubagents.insert(subagentId)
        enqueue(
            .cancelSubagent(id: nextCommandId(), subagentId: subagentId),
            pending: .cancelSubagent(subagentId: subagentId)
        )
    }

    func setConfig(_ option: ChatConfigOption, to value: ChatConfigValue) {
        guard canAct, configValue(option) != value else { return }
        configOverrides[option.id] = value
        enqueue(
            .setConfig(id: nextCommandId(), configId: option.id, value: value.jsonValue),
            pending: .setConfig(configId: option.id)
        )
    }

    func respond(to request: ChatPendingRequest.Permission, option: ChatPermissionOption) {
        guard isLive, answering[request.id] == nil else { return }
        answering[request.id] = option.id
        enqueue(
            .respondPermission(id: nextCommandId(), requestId: request.id, optionId: option.id),
            pending: .respond(requestId: request.id)
        )
    }

    func respond(to request: ChatPendingRequest.Form, action: String, values: [String: JSONValue]?) {
        guard isLive, answering[request.id] == nil else { return }
        answering[request.id] = action
        formErrors[request.id] = nil
        enqueue(
            .respondForm(id: nextCommandId(), requestId: request.id, action: action, values: action == "accept" ? values : nil),
            pending: .respond(requestId: request.id)
        )
    }

    func startSignIn(_ request: ChatPendingRequest.SignIn, method: ChatPendingRequest.SignIn.Method) {
        sendSignIn(request, key: Self.signInStartKey(method.id), .signInStart(id: nextCommandId(), method: method.id))
    }

    func submitSignIn(_ request: ChatPendingRequest.SignIn, value: String) {
        let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, !request.busy else { return }
        sendSignIn(request, key: Self.signInSubmitKey, .signInSubmit(id: nextCommandId(), value: trimmed))
    }

    func cancelSignIn(_ request: ChatPendingRequest.SignIn) {
        sendSignIn(request, key: Self.signInCancelKey, .signInCancel(id: nextCommandId()))
    }

    private func sendSignIn(_ request: ChatPendingRequest.SignIn, key: String, _ command: ChatCommand) {
        guard isLive, answering[request.id] == nil else { return }
        answering[request.id] = key
        formErrors[request.id] = nil
        enqueue(command, pending: .signIn(requestId: request.id))
    }

    static func signInStartKey(_ methodId: String) -> String { "start:\(methodId)" }
    static let signInSubmitKey = "submit"
    static let signInCancelKey = "cancel"

    func dequeue(_ queued: ChatQueuedMessage) {
        guard isLive, !dequeuing.contains(queued.id) else { return }
        dequeuing.insert(queued.id)
        enqueue(.dequeue(id: nextCommandId(), queueId: queued.id), pending: .dequeue(queueId: queued.id))
    }

    /// "Send now" on a queued message: into the running turn, or at once when
    /// the queue waits for the user after a restart.
    var canSteer: Bool { isRunning ? state.steering : state.queueHeld && phase == .ready }

    func steer(_ queued: ChatQueuedMessage) {
        guard isLive, canSteer, !dequeuing.contains(queued.id) else { return }
        dequeuing.insert(queued.id)
        enqueue(.steer(id: nextCommandId(), queueId: queued.id), pending: .steer(queueId: queued.id))
    }

    func restart() {
        guard isLive, phase == .error, !restarting else { return }
        restarting = true
        enqueue(.restart(id: nextCommandId()), pending: .restart)
    }

    /// The agent offers a new conversation at all; `canStartNew` says whether it can start now.
    var offersNewConversation: Bool { state.newConversation && !sessionClosed }

    /// Ask first only when a new conversation would stop a turn or drop queued messages.
    var newConversationNeedsConfirm: Bool { isRunning || !state.queue.isEmpty }

    var canStartNew: Bool {
        offersNewConversation && isLive && !restarting && !startingNew
            && [.ready, .running, .error].contains(phase)
    }

    /// Start an empty conversation with the same folder and settings.
    func newConversation() {
        guard canStartNew else {
            // The dialog stayed open while the chat lost the connection or began a restart.
            if !startingNew {
                message = ToastMessage(text: "Could not start a new conversation now. Try again.", tone: .danger)
            }
            return
        }
        startingNew = true
        enqueue(.newConversation(id: nextCommandId()), pending: .newConversation)
    }

    /// **Fork chat** in the `⋯` menu; `canFork` says whether a fork can be sent now.
    var offersForkChat: Bool { state.fork.chat && !sessionClosed }

    /// **Fork from here** on the answers marked `fork_point`.
    var offersForkAtAnswer: Bool { state.fork.atAnswer && !sessionClosed }

    /// The agent refuses a fork while a turn runs or the chat starts: the
    /// control says so by being disabled.
    var canFork: Bool { isLive && !sessionClosed && !restarting && !startingNew && !forking && phase == .ready }

    /// A whole-chat fork also needs a conversation to copy.
    var canForkChat: Bool {
        canFork && items.contains { item in
            switch item.body {
            case .user, .agent: return true
            default: return false
            }
        }
    }

    /// Copies the conversation into a new chat: all of it, or up to the answer `itemId`.
    func fork(itemId: String?) {
        guard canFork, offersForkChat, itemId == nil || offersForkAtAnswer else {
            if !forking {
                message = ToastMessage(text: "Could not fork the chat now. Try again.", tone: .danger)
            }
            return
        }
        forking = true
        forkingItemId = itemId
        enqueue(.fork(id: nextCommandId(), itemId: itemId), pending: .fork)
    }

    /// The forked chat to open, once: the screen that opens it takes it.
    func takeOpenedFork() -> ChatForkResult? {
        defer { openedFork = nil }
        return openedFork
    }

    func toggleExpanded(_ id: String) {
        if expandedItems.remove(id) == nil {
            expandedItems.insert(id)
        }
    }

    // MARK: - Composer

    func insertTranscript(_ transcript: String) {
        let clean = transcript.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty else { return }
        insertAtCursor(clean, spaced: true)
    }

    private func insertAtCursor(_ text: String, spaced: Bool) {
        let result = ComposerInsertion.insert(text, into: composerText, selection: composerSelection, spaced: spaced)
        composerText = result.text
        if #available(iOS 18.0, *) {
            composerSelection = result.cursor..<result.cursor
            composerCursorRequest += 1
        }
    }

    /// Replaces the `@` token at the cursor with `entry`; a folder keeps the list open inside it.
    func pickMention(_ entry: SessionFileEntry) {
        guard let token = ChatMentions.token(
            in: composerText, cursor: mentionCursor ?? composerText.count, picked: pickedMentions
        ) else { return }
        let value = ChatMentions.value(path: entry.path, dir: entry.dir)
        let result = ChatMentions.insert(value, replacing: token, in: composerText)
        pickedMentions.removeAll { $0 == value }
        pickedMentions.append(value)
        composerSelection = nil
        composerText = result.text
        if #available(iOS 18.0, *) {
            composerSelection = result.cursor..<result.cursor
            composerCursorRequest += 1
        }
    }

    /// The cursor for the `@` token: the end of the text where the selection
    /// is unknown (before iOS 18); nil while a range is selected.
    private var mentionCursor: Int? {
        guard let selection = composerSelection else { return composerText.count }
        return selection.isEmpty ? selection.upperBound : nil
    }

    /// Asks the agent for matches when the cursor sits in an `@` token, after a short pause.
    private func refreshMentions() {
        guard listSessionFiles != nil, state.promptMentions, isLive, !sessionClosed,
              let cursor = mentionCursor,
              let token = ChatMentions.token(in: composerText, cursor: cursor, picked: pickedMentions)
        else {
            mentionTask?.cancel()
            mentionTask = nil
            mentionRequest = nil
            if !mentionFiles.isEmpty { mentionFiles = [] }
            return
        }
        if let last = mentionRequest, last.start == token.start, last.query == token.query { return }
        // Another token: the list of the last one does not apply to it.
        if mentionRequest?.start != token.start, !mentionFiles.isEmpty { mentionFiles = [] }
        mentionRequest = (token.start, token.query)
        mentionTask?.cancel()
        mentionTask = Task { [weak self, sessionId, listSessionFiles] in
            try? await Task.sleep(for: ChatMentions.debounce)
            guard !Task.isCancelled, let listSessionFiles else { return }
            // No suggestions is the whole failure mode: the user types the path.
            let entries = (try? await listSessionFiles(sessionId, token.query)) ?? []
            guard !Task.isCancelled else { return }
            self?.mentionFiles = entries
        }
    }

    /// Replaces the composer with `/name ` for a picked slash command.
    func applySlashCommand(_ command: ChatSlashCommand) {
        composerText = "/\(command.name) "
        composerSelection = nil
        if #available(iOS 18.0, *) {
            composerSelection = composerText.count..<composerText.count
            composerCursorRequest += 1
        }
    }

    /// Counts the image as preparing from the start of `load` (an iCloud photo
    /// can take seconds), so Send waits for it. A load that does not finish in
    /// `imageLoadTimeout` fails, so Send cannot stay blocked.
    func addImage(loading load: @escaping @MainActor () async -> Data?) {
        guard canAttachImages else { return }
        preparingImages += 1
        let token = UUID()
        pendingImageLoads.insert(token)
        let timeout = Task { [weak self] in
            try? await Task.sleep(for: Self.imageLoadTimeout)
            guard !Task.isCancelled else { return }
            await self?.finishImageLoad(token, data: nil)
        }
        Task { [weak self] in
            let data = await load()
            timeout.cancel()
            await self?.finishImageLoad(token, data: data)
        }
    }

    private func finishImageLoad(_ token: UUID, data: Data?) async {
        // The load and its timeout race; only the first one counts.
        guard pendingImageLoads.remove(token) != nil else { return }
        let limit = Self.maxImageBase64
        let prepared: ChatImageEncoder.Prepared? = if let data {
            await Task.detached(priority: .userInitiated) {
                ChatImageEncoder.prepare(data, maxBase64: limit)
            }.value
        } else {
            nil
        }
        preparingImages -= 1
        guard let prepared else {
            message = ToastMessage(text: "This image could not be attached", tone: .danger)
            return
        }
        guard attachments.count < Self.maxImages else { return }
        let total = attachments.reduce(prepared.payload.data.utf8.count) { $0 + $1.payload.data.utf8.count }
        guard total <= Self.maxImagesBase64Total else {
            message = ToastMessage(text: "These images are too large to send together", tone: .danger)
            return
        }
        attachments.append(ChatComposerImage(payload: prepared.payload, thumbnail: prepared.thumbnail))
    }

    func removeImage(_ id: UUID) {
        attachments.removeAll { $0.id == id }
    }

    private static func parseStatus(_ payload: Data) -> String? {
        guard let object = try? JSONSerialization.jsonObject(with: payload) as? [String: Any] else { return nil }
        return object["status"] as? String
    }
}

extension ChatSessionModel {
    func insertTemplate(_ template: TemplateDto) {
        insertAtCursor(template.body, spaced: false)
    }
}

/// Downscales a picked image to the prompt limits: longest side 1568 px, JPEG,
/// quality lowered until the base64 fits.
enum ChatImageEncoder {
    struct Prepared: Sendable {
        let payload: ChatImagePayload
        let thumbnail: UIImage
    }

    static let maxSide: CGFloat = 1568

    static func prepare(_ data: Data, maxBase64: Int) -> Prepared? {
        guard case .image(let image) = ChatImageDecoder.decode(data, maxPixelSize: Int(maxSide), maxSourcePixels: nil) else {
            return nil
        }
        let scaled = resized(image, maxSide: maxSide)
        var quality: CGFloat = 0.8
        var jpeg = scaled.jpegData(compressionQuality: quality)
        while let current = jpeg, (current.count + 2) / 3 * 4 > maxBase64, quality > 0.25 {
            quality -= 0.15
            jpeg = scaled.jpegData(compressionQuality: quality)
        }
        guard let jpeg, (jpeg.count + 2) / 3 * 4 <= maxBase64 else { return nil }
        return Prepared(
            payload: ChatImagePayload(mime: "image/jpeg", data: jpeg.base64EncodedString()),
            thumbnail: resized(scaled, maxSide: 160)
        )
    }

    private static func resized(_ image: UIImage, maxSide: CGFloat) -> UIImage {
        let size = image.size
        let longest = max(size.width, size.height)
        let scale = longest > maxSide ? maxSide / longest : 1
        let target = CGSize(width: max(1, (size.width * scale).rounded()), height: max(1, (size.height * scale).rounded()))
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        format.opaque = true
        return UIGraphicsImageRenderer(size: target, format: format).image { context in
            UIColor.white.setFill()
            context.fill(CGRect(origin: .zero, size: target))
            image.draw(in: CGRect(origin: .zero, size: target))
        }
    }
}
