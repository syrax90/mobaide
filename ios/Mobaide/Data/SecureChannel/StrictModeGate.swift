import Foundation
import os

/// Strict mode seen from a device without a pin: after `4026` or a `403`
/// `secure_channel_required`, this device tries a plaintext connection to that
/// agent at most once in 30 seconds. A refusal is not an auth failure: nothing
/// here signs out or touches a key.
final class StrictModeGate: Sendable {
    static let retryInterval: Duration = .seconds(30)
    /// The `detail` of the relay's `403` answer.
    static let refusedDetail = "secure_channel_required"
    /// The error of a plaintext call that strict mode refused: the relay's
    /// answer, or the answer this device gives itself while it waits. Its
    /// `detail` is the text for the user, not the code.
    static let refusedError = APIError(code: 403, errorBody: detailBody(SecureChannelCopy.encryptedOnly))

    private let reporter: (any SecureChannelReporting)?
    private let now: @Sendable () -> ContinuousClock.Instant
    /// Agent ID to the time of the last refusal or of the last attempt after it.
    private let held = OSAllocatedUnfairLock(initialState: [String: ContinuousClock.Instant]())

    init(
        reporter: (any SecureChannelReporting)?,
        now: @escaping @Sendable () -> ContinuousClock.Instant = { ContinuousClock.now }
    ) {
        self.reporter = reporter
        self.now = now
    }

    /// True when a plaintext connection to the agent may go out now. An agent
    /// that refused plaintext gets one attempt each `retryInterval`.
    func claimAttempt(agentId: String) -> Bool {
        let current = now()
        let allowed = held.withLock { held -> Bool in
            guard let last = held[agentId] else { return true }
            guard current - last >= Self.retryInterval else { return false }
            held[agentId] = current
            return true
        }
        if !allowed {
            reporter?.report(.secureChannelRequired(agentId: agentId))
        }
        return allowed
    }

    /// The relay or the agent refused a plaintext connection of the agent.
    func refused(agentId: String) {
        let current = now()
        held.withLock { $0[agentId] = current }
        reporter?.report(.secureChannelRequired(agentId: agentId))
    }

    /// Sign-out: the waits belong to the account that left.
    func forgetAll() {
        held.withLock { $0.removeAll() }
    }

    /// A plaintext connection of the agent carried data: the agent left strict mode.
    func served(agentId: String) {
        let wasHeld = held.withLock { $0.removeValue(forKey: agentId) != nil }
        if wasHeld {
            reporter?.report(.plaintextServed(agentId: agentId))
        }
    }

    static func isRefusal(status: Int, body: String) -> Bool {
        status == 403 && ConflictDetail.stringOrNil(from: body) == refusedDetail
    }

    private static func detailBody(_ text: String) -> String {
        guard let data = try? JSONEncoder().encode(["detail": text]) else { return text }
        return String(decoding: data, as: UTF8.self)
    }
}

/// A plaintext WebSocket of an agent with no pin, unchanged for its owner.
/// It tells the gate when the relay closes it with `4026`, and when the first
/// message shows that the agent serves plaintext again.
final class StrictModeWatchedConnection: TerminableTransportConnection, Sendable {
    let events: AsyncStream<WebSocketTransportEvent>
    private let inner: any WebSocketTransportConnection
    private let agentId: String
    private let gate: StrictModeGate
    private let sink: AsyncStream<WebSocketTransportEvent>.Continuation
    private let forward = OSAllocatedUnfairLock<Task<Void, Never>?>(initialState: nil)

    init(inner: any WebSocketTransportConnection, agentId: String, gate: StrictModeGate) {
        self.inner = inner
        self.agentId = agentId
        self.gate = gate
        (events, sink) = AsyncStream.makeStream(of: WebSocketTransportEvent.self)
    }

    func start() {
        let task = Task { [inner, agentId, gate, sink] in
            var served = false
            for await event in inner.events {
                switch event {
                case .text, .binary:
                    if !served {
                        served = true
                        gate.served(agentId: agentId)
                    }
                case .closed(let code, _) where code == SecureChannelCloseCode.secureChannelRequired:
                    gate.refused(agentId: agentId)
                default:
                    break
                }
                sink.yield(event)
            }
            sink.finish()
        }
        forward.withLock { $0 = task }
        inner.start()
    }

    func send(text: String) async -> Bool { await inner.send(text: text) }
    func send(binary: Data) async -> Bool { await inner.send(binary: binary) }
    func close(code: UInt16, reason: String) { inner.close(code: code, reason: reason) }
    func cancel() { inner.cancel() }

    func terminate(code: UInt16) {
        if let terminable = inner as? any TerminableTransportConnection {
            terminable.terminate(code: code)
        } else {
            sink.yield(.closed(code: code, reason: ""))
            sink.finish()
            forward.withLock { $0?.cancel() }
        }
    }
}
