import Foundation
import os

/// One agent API call on the request channel (PROTOCOL.md, "Secure channel
/// request channel").
struct AgentChannelRequest: Sendable, Equatable {
    /// At least 128 random bits. A caller that sends the same call again
    /// keeps the ID: the agent runs an ID one time only and answers a repeat
    /// with `409 {"detail": "duplicate_request"}`.
    let requestId: String
    let method: String
    let path: String
    var query: [String: String] = [:]
    /// The JSON body, already encoded. nil or empty: no body.
    var body: Data?
}

struct AgentChannelResponse: Sendable, Equatable {
    let status: Int
    /// The JSON body, encoded again. Empty when the response has none.
    let body: Data
}

enum AgentRequestRoute: Sendable, Equatable {
    /// No pinned key: the relay's HTTP proxy route.
    case proxy
    /// A pinned key: the request channel, and nothing else.
    case channel
    case blocked
}

enum SecureRequestError: Error, Equatable {
    /// The relay refused the access token of the connection (close code 4001).
    case tokenRejected
}

/// The seam between `AgentAPI` and the request channels.
protocol AgentRequestSecuring: Sendable {
    func route(agentId: String) -> AgentRequestRoute
    func newRequestId() -> String
    func send(
        _ request: AgentChannelRequest,
        agentId: String,
        relayServerURL: String,
        token: String
    ) async throws -> AgentChannelResponse
    /// For the proxy route: waits until the strict mode hints of the agent
    /// list are known. True when it waited.
    func waitForStrictHints() async -> Bool
    /// For the proxy route: false while an agent in strict mode waits for its
    /// next plaintext attempt (`StrictModeGate`).
    func claimPlaintextAttempt(agentId: String) -> Bool
    /// The proxy route answered: `refused` is `403` `secure_channel_required`.
    func notePlaintextAnswer(agentId: String, refused: Bool)
}

extension AgentRequestSecuring {
    func waitForStrictHints() async -> Bool { false }
    func claimPlaintextAttempt(agentId: String) -> Bool { true }
    func notePlaintextAnswer(agentId: String, refused: Bool) {}
}

enum SecureRequestCodec {
    static func isValidRequestId(_ id: String) -> Bool {
        (1...64).contains(id.utf8.count) && id.utf8.allSatisfy { byte in
            switch byte {
            case UInt8(ascii: "A")...UInt8(ascii: "Z"), UInt8(ascii: "a")...UInt8(ascii: "z"),
                 UInt8(ascii: "0")...UInt8(ascii: "9"),
                 UInt8(ascii: "."), UInt8(ascii: "_"), UInt8(ascii: ":"), UInt8(ascii: "-"):
                true
            default:
                false
            }
        }
    }

    /// The body bytes go into the message as they are, so no number or
    /// string changes on the way.
    static func encode(_ request: AgentChannelRequest) throws -> Data {
        guard isValidRequestId(request.requestId) else {
            throw APIError(code: -1, errorBody: "Invalid request ID")
        }
        var head: [String: Any] = [
            "request_id": request.requestId,
            "method": request.method,
            "path": request.path,
        ]
        if !request.query.isEmpty {
            head["query"] = request.query
        }
        var message = try JSONSerialization.data(withJSONObject: head, options: [.sortedKeys])
        guard let body = request.body, !body.isEmpty else { return message }
        guard (try? JSONSerialization.jsonObject(with: body, options: [.fragmentsAllowed])) != nil,
              message.last == UInt8(ascii: "}")
        else {
            throw APIError(code: -1, errorBody: "Request body is not JSON")
        }
        message.removeLast()
        message.append(Data(#","body":"#.utf8))
        message.append(body)
        message.append(UInt8(ascii: "}"))
        return message
    }

    static func decodeResponse(_ text: String) -> (requestId: String, response: AgentChannelResponse)? {
        guard let object = try? JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: Any],
              let requestId = object["request_id"] as? String,
              // A cast to a number also takes a boolean.
              let number = object["status"] as? NSNumber, CFGetTypeID(number) != CFBooleanGetTypeID(),
              let status = Int(exactly: number.doubleValue)
        else { return nil }
        var body = Data()
        if let value = object["body"] {
            guard let encoded = try? JSONSerialization.data(
                withJSONObject: value, options: [.fragmentsAllowed, .withoutEscapingSlashes]
            ) else { return nil }
            body = encoded
        }
        return (requestId, AgentChannelResponse(status: status, body: body))
    }
}

/// The `requests` connection of one agent: opened when a call needs it, kept
/// while calls use it, closed after `idleLimit` with no call.
///
/// A call ends in exactly one way: its response, `504` after `responseLimit`,
/// `503` when the connection closes after the call went out, or the error of
/// a connection that did not open. The channel never sends a call again by
/// itself: only the caller knows whether a repeat is safe.
///
/// After a connection that did not open, new calls get the same `503` with no
/// new connection: `refusalHold` after `device_not_enrolled`; after failed
/// handshakes, `firstHandshakeHold` doubled each time up to `refusalHold`.
/// A connection that opens, or `close()`, ends the hold.
actor SecureRequestChannel {
    typealias Connect = @Sendable (_ token: String) -> (any WebSocketTransportConnection)?
    /// Runs each time a connection opens, with the token that opened it.
    typealias Opened = @Sendable (_ token: String) -> Void

    static let timeoutBody = #"{"detail":"Agent did not respond in time"}"#
    static let closedBody = #"{"detail":"Agent is offline"}"#
    static let unavailableBody = #"{"detail":"Secure channel is not available"}"#
    private static let maxHoldDoublings = 16

    private enum OpenOutcome: Sendable {
        case opened
        case tokenRejected
        case unreachable
        case closed
    }

    private let connect: Connect
    private let onOpened: Opened?
    private let sleeper: any Sleeper
    private let now: @Sendable () -> ContinuousClock.Instant
    private let responseLimit: Duration
    private let idleLimit: Duration
    private let refusalHold: Duration
    private let firstHandshakeHold: Duration

    private var connection: (any WebSocketTransportConnection)?
    private var connectionToken: String?
    private var isOpen = false
    // Events of an older connection carry an older number and are dropped.
    private var generation = 0
    private var openWaiters: [CheckedContinuation<OpenOutcome, Never>] = []
    private var waiters: [String: CheckedContinuation<AgentChannelResponse, any Error>] = [:]
    private var deadlines: [String: Task<Void, Never>] = [:]
    /// The calls that went out on the current connection.
    private var onWire: Set<String> = []
    private var idleTimer: Task<Void, Never>?
    /// No new connection opens before this time.
    private var holdUntil: ContinuousClock.Instant?
    /// Failed handshakes in a row, until a connection opens.
    private var handshakeFailures = 0

    init(
        connect: @escaping Connect,
        onOpened: Opened? = nil,
        sleeper: any Sleeper = ContinuousSleeper(),
        now: @escaping @Sendable () -> ContinuousClock.Instant = { ContinuousClock.now },
        responseLimit: Duration = .seconds(30),
        idleLimit: Duration = .seconds(120),
        refusalHold: Duration = .seconds(30),
        firstHandshakeHold: Duration = .seconds(1)
    ) {
        self.connect = connect
        self.onOpened = onOpened
        self.sleeper = sleeper
        self.now = now
        self.responseLimit = responseLimit
        self.idleLimit = idleLimit
        self.refusalHold = refusalHold
        self.firstHandshakeHold = firstHandshakeHold
    }

    func send(_ request: AgentChannelRequest, token: String) async throws -> AgentChannelResponse {
        let message = String(decoding: try SecureRequestCodec.encode(request), as: UTF8.self)
        let id = request.requestId
        return try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { waiter in
                guard !Task.isCancelled, waiters[id] == nil else {
                    waiter.resume(throwing: CancellationError())
                    return
                }
                waiters[id] = waiter
                idleTimer?.cancel()
                idleTimer = nil
                deadlines[id] = Task { [sleeper, responseLimit] in
                    guard (try? await sleeper.sleep(for: responseLimit)) != nil else { return }
                    self.resolve(id, .failure(APIError(code: 504, errorBody: Self.timeoutBody)))
                }
                Task { await self.dispatch(id, message: message, token: token) }
            }
        } onCancel: {
            Task { await self.resolve(id, .failure(CancellationError())) }
        }
    }

    /// Opens the connection with no call, when none is open: its open request
    /// carries the approval ticket of this device. Throws like a call whose
    /// connection did not open.
    func connect(token: String) async throws {
        switch await open(token: token) {
        case .opened:
            if waiters.isEmpty, idleTimer == nil {
                startIdleTimer()
            }
        case .tokenRejected:
            throw SecureRequestError.tokenRejected
        case .unreachable:
            throw URLError(.cannotConnectToHost)
        case .closed:
            throw Self.closedError
        }
    }

    /// Closes the connection and ends a hold: the next call opens a new
    /// connection at once. Each open call gets `503`.
    func close() {
        holdUntil = nil
        handshakeFailures = 0
        closeConnection()
    }

    private func closeConnection() {
        guard let connection else { return }
        connection.close(code: WebSocketCore.normalCloseCode, reason: "")
        tearDown(.closed)
    }

    private func dispatch(_ id: String, message: String, token: String) async {
        let outcome = await open(token: token)
        guard waiters[id] != nil else { return }
        switch outcome {
        case .opened:
            guard let connection else {
                resolve(id, .failure(Self.closedError))
                return
            }
            onWire.insert(id)
            if await !connection.send(text: message) {
                resolve(id, .failure(Self.closedError))
            }
        case .tokenRejected:
            resolve(id, .failure(SecureRequestError.tokenRejected))
        case .unreachable:
            resolve(id, .failure(URLError(.cannotConnectToHost)))
        case .closed:
            resolve(id, .failure(Self.closedError))
        }
    }

    private static var closedError: APIError { APIError(code: 503, errorBody: closedBody) }

    private func open(token: String) async -> OpenOutcome {
        if isOpen, connection != nil { return .opened }
        if connection == nil {
            if let holdUntil, now() < holdUntil { return .closed }
            holdUntil = nil
            guard let fresh = connect(token) else { return .closed }
            generation += 1
            let mine = generation
            connection = fresh
            connectionToken = token
            isOpen = false
            let events = fresh.events
            Task {
                for await event in events {
                    self.handle(event, generation: mine)
                }
                self.handle(.closed(code: 1006, reason: ""), generation: mine)
            }
            fresh.start()
        }
        return await withCheckedContinuation { openWaiters.append($0) }
    }

    private func handle(_ event: WebSocketTransportEvent, generation eventGeneration: Int) {
        guard eventGeneration == generation else { return }
        switch event {
        case .opened:
            isOpen = true
            holdUntil = nil
            handshakeFailures = 0
            settleOpen(.opened)
            if let connectionToken {
                onOpened?(connectionToken)
            }
        case .text(let text):
            guard let (id, response) = SecureRequestCodec.decodeResponse(text) else {
                connection?.close(code: SecureChannelCloseCode.recordInvalid, reason: "")
                tearDown(.closed)
                return
            }
            resolve(id, .success(response))
        case .binary:
            break
        case .closed(let code, _):
            if !isOpen {
                holdAfterFailedOpen(code: code)
            }
            tearDown(code == WebSocketCore.authFailedCloseCode ? .tokenRejected : .closed)
        case .failed:
            tearDown(isOpen ? .closed : .unreachable)
        }
    }

    /// The secure connection ends with 4022 after the open result
    /// `device_not_enrolled`, and with 4020 after a failed handshake.
    private func holdAfterFailedOpen(code: UInt16) {
        let hold: Duration
        switch code {
        case SecureChannelCloseCode.deviceNotEnrolled:
            hold = refusalHold
        case SecureChannelCloseCode.handshakeFailed:
            handshakeFailures += 1
            let doublings = min(handshakeFailures - 1, Self.maxHoldDoublings)
            hold = min(refusalHold, firstHandshakeHold * (1 << doublings))
        default:
            return
        }
        holdUntil = now() + hold
    }

    private func settleOpen(_ outcome: OpenOutcome) {
        let waiting = openWaiters
        openWaiters = []
        waiting.forEach { $0.resume(returning: outcome) }
    }

    private func tearDown(_ outcome: OpenOutcome) {
        generation += 1
        connection = nil
        connectionToken = nil
        isOpen = false
        idleTimer?.cancel()
        idleTimer = nil
        settleOpen(outcome)
        for id in onWire {
            resolve(id, .failure(Self.closedError))
        }
        onWire = []
    }

    private func resolve(_ id: String, _ result: Result<AgentChannelResponse, any Error>) {
        guard let waiter = waiters.removeValue(forKey: id) else { return }
        deadlines.removeValue(forKey: id)?.cancel()
        onWire.remove(id)
        waiter.resume(with: result)
        if waiters.isEmpty {
            startIdleTimer()
        }
    }

    private func startIdleTimer() {
        guard connection != nil else { return }
        idleTimer?.cancel()
        idleTimer = Task { [sleeper, idleLimit] in
            guard (try? await sleeper.sleep(for: idleLimit)) != nil else { return }
            self.closeWhenIdle()
        }
    }

    private func closeWhenIdle() {
        guard waiters.isEmpty else { return }
        closeConnection()
    }
}

/// One request channel for each agent that the device talks to.
final class SecureRequestRouter: AgentRequestSecuring, Sendable {
    private let keyring: SecureChannelKeyring
    private let transports: SecureTransportFactory
    private let sleeper: any Sleeper
    private let now: @Sendable () -> ContinuousClock.Instant
    private let randomBytes: @Sendable (Int) -> [UInt8]
    private let channels = OSAllocatedUnfairLock(initialState: [String: SecureRequestChannel]())
    private let openedHandler = OSAllocatedUnfairLock<OpenedHandler?>(initialState: nil)

    /// Agent ID, relay URL, and the token of a `requests` connection that opened.
    typealias OpenedHandler = @Sendable (_ agentId: String, _ relayServerURL: String, _ token: String) -> Void

    init(
        keyring: SecureChannelKeyring,
        transports: SecureTransportFactory,
        sleeper: any Sleeper = ContinuousSleeper(),
        now: @escaping @Sendable () -> ContinuousClock.Instant = { ContinuousClock.now },
        randomBytes: @escaping @Sendable (Int) -> [UInt8] = SecureRequestRouter.systemRandomBytes
    ) {
        self.keyring = keyring
        self.transports = transports
        self.sleeper = sleeper
        self.now = now
        self.randomBytes = randomBytes
    }

    static func systemRandomBytes(_ count: Int) -> [UInt8] {
        var generator = SystemRandomNumberGenerator()
        return (0..<count).map { _ in UInt8.random(in: .min ... .max, using: &generator) }
    }

    func route(agentId: String) -> AgentRequestRoute {
        switch keyring.access(agentId: agentId) {
        case .plaintext: .proxy
        case .secure: .channel
        case .blocked: .blocked
        }
    }

    /// 160 random bits as 40 hex characters.
    func newRequestId() -> String {
        randomBytes(20).map { String(format: "%02x", $0) }.joined()
    }

    func send(
        _ request: AgentChannelRequest,
        agentId: String,
        relayServerURL: String,
        token: String
    ) async throws -> AgentChannelResponse {
        try await channel(agentId: agentId, relayServerURL: relayServerURL).send(request, token: token)
    }

    func waitForStrictHints() async -> Bool {
        await transports.strictMode.waitForHints()
    }

    func claimPlaintextAttempt(agentId: String) -> Bool {
        transports.strictMode.claimAttempt(agentId: agentId)
    }

    func notePlaintextAnswer(agentId: String, refused: Bool) {
        if refused {
            transports.strictMode.refused(agentId: agentId)
        } else {
            transports.strictMode.served(agentId: agentId)
        }
    }

    /// Opens the `requests` connection of one agent with no call, for the
    /// approval ticket that this device holds for it.
    func connect(agentId: String, relayServerURL: String, token: String) async throws {
        try await channel(agentId: agentId, relayServerURL: relayServerURL).connect(token: token)
    }

    /// Closes the request channel of one agent, for example after its pin
    /// changed. The next call to it opens a connection at once.
    func close(agentId: String) async {
        let closing = channels.withLock { channels in
            channels.filter { $0.key.hasSuffix("|" + agentId) }.map(\.value)
        }
        for channel in closing {
            await channel.close()
        }
    }

    /// Set once at start: the order queue sends its entries for an agent on
    /// each `requests` connection that opens to it.
    func onRequestsConnectionOpened(_ handler: @escaping OpenedHandler) {
        openedHandler.withLock { $0 = handler }
    }

    func closeAll() async {
        let closing = channels.withLock { Array($0.values) }
        for channel in closing {
            await channel.close()
        }
    }

    private func channel(agentId: String, relayServerURL: String) -> SecureRequestChannel {
        channels.withLock { channels in
            let key = relayServerURL + "|" + agentId
            if let existing = channels[key] { return existing }
            let fresh = SecureRequestChannel(
                connect: { [transports] token in
                    transports.makeRequestsConnection(
                        agentId: agentId, relayServerURL: relayServerURL, token: token
                    )
                },
                onOpened: { [openedHandler] token in
                    openedHandler.withLock { $0 }?(agentId, relayServerURL, token)
                },
                sleeper: sleeper,
                now: now
            )
            channels[key] = fresh
            return fresh
        }
    }
}
