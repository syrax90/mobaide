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
              let status = (object["status"] as? NSNumber)?.intValue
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
actor SecureRequestChannel {
    typealias Connect = @Sendable (_ token: String) -> (any WebSocketTransportConnection)?

    static let timeoutBody = #"{"detail":"Agent did not respond in time"}"#
    static let closedBody = #"{"detail":"Agent is offline"}"#
    static let unavailableBody = #"{"detail":"Secure channel is not available"}"#

    private enum OpenOutcome: Sendable {
        case opened
        case tokenRejected
        case unreachable
        case closed
    }

    private let connect: Connect
    private let sleeper: any Sleeper
    private let responseLimit: Duration
    private let idleLimit: Duration

    private var connection: (any WebSocketTransportConnection)?
    private var isOpen = false
    // Events of an older connection carry an older number and are dropped.
    private var generation = 0
    private var openWaiters: [CheckedContinuation<OpenOutcome, Never>] = []
    private var waiters: [String: CheckedContinuation<AgentChannelResponse, any Error>] = [:]
    private var deadlines: [String: Task<Void, Never>] = [:]
    /// The calls that went out on the current connection.
    private var onWire: Set<String> = []
    private var idleTimer: Task<Void, Never>?

    init(
        connect: @escaping Connect,
        sleeper: any Sleeper = ContinuousSleeper(),
        responseLimit: Duration = .seconds(30),
        idleLimit: Duration = .seconds(120)
    ) {
        self.connect = connect
        self.sleeper = sleeper
        self.responseLimit = responseLimit
        self.idleLimit = idleLimit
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

    /// Closes the connection. Each open call gets `503`.
    func close() {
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
            guard let fresh = connect(token) else { return .closed }
            generation += 1
            let mine = generation
            connection = fresh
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
            settleOpen(.opened)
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
            tearDown(code == WebSocketCore.authFailedCloseCode ? .tokenRejected : .closed)
        case .failed:
            tearDown(isOpen ? .closed : .unreachable)
        }
    }

    private func settleOpen(_ outcome: OpenOutcome) {
        let waiting = openWaiters
        openWaiters = []
        waiting.forEach { $0.resume(returning: outcome) }
    }

    private func tearDown(_ outcome: OpenOutcome) {
        generation += 1
        connection = nil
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
        if waiters.isEmpty, connection != nil {
            idleTimer?.cancel()
            idleTimer = Task { [sleeper, idleLimit] in
                guard (try? await sleeper.sleep(for: idleLimit)) != nil else { return }
                self.closeWhenIdle()
            }
        }
    }

    private func closeWhenIdle() {
        guard waiters.isEmpty else { return }
        close()
    }
}

/// One request channel for each agent that the device talks to.
final class SecureRequestRouter: AgentRequestSecuring, Sendable {
    private let keyring: SecureChannelKeyring
    private let transports: SecureTransportFactory
    private let sleeper: any Sleeper
    private let randomBytes: @Sendable (Int) -> [UInt8]
    private let channels = OSAllocatedUnfairLock(initialState: [String: SecureRequestChannel]())

    init(
        keyring: SecureChannelKeyring,
        transports: SecureTransportFactory,
        sleeper: any Sleeper = ContinuousSleeper(),
        randomBytes: @escaping @Sendable (Int) -> [UInt8] = SecureRequestRouter.systemRandomBytes
    ) {
        self.keyring = keyring
        self.transports = transports
        self.sleeper = sleeper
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

    /// Closes the request channel of one agent, for example after its pin changed.
    func close(agentId: String) async {
        let closing = channels.withLock { channels in
            channels.filter { $0.key.hasSuffix("|" + agentId) }.map(\.value)
        }
        for channel in closing {
            await channel.close()
        }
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
                sleeper: sleeper
            )
            channels[key] = fresh
            return fresh
        }
    }
}
