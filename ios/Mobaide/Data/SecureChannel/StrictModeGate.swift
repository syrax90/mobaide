import Foundation
import os

/// Strict mode seen from a device without a pin: after `4026` or a `403`
/// `secure_channel_required`, a plaintext try goes at most once in 30 seconds.
/// While the agent list says strict mode, none goes; until the list answered
/// once, a plaintext connection waits at most `maxHintWait`. A refusal is not
/// an auth failure: nothing here signs out or touches a key.
final class StrictModeGate: Sendable {
    static let retryInterval: Duration = .seconds(30)
    static let maxHintWait: Duration = .seconds(5)
    /// The `detail` of the relay's `403` answer.
    static let refusedDetail = "secure_channel_required"
    /// The error of a plaintext call that strict mode refused: the relay's
    /// answer, or the answer this device gives itself while it waits. Its
    /// `detail` is the text for the user, not the code.
    static let refusedError = APIError(code: 403, errorBody: detailBody(SecureChannelCopy.encryptedOnly))

    private struct HintWait {
        var generation = 0
        var known = false
        var waiters: [UUID: CheckedContinuation<Void, Never>] = [:]
    }

    private let reporter: (any SecureChannelReporting)?
    private let now: @Sendable () -> ContinuousClock.Instant
    private let sleeper: any Sleeper
    /// Agent ID to the time of the last refusal or of the last attempt after it.
    private let held = OSAllocatedUnfairLock(initialState: [String: ContinuousClock.Instant]())
    /// The agents whose list entry has `strict_mode: true`: a hint of the relay.
    private let hinted = OSAllocatedUnfairLock(initialState: Set<String>())
    private let hintWait = OSAllocatedUnfairLock(initialState: HintWait())

    init(
        reporter: (any SecureChannelReporting)?,
        now: @escaping @Sendable () -> ContinuousClock.Instant = { ContinuousClock.now },
        sleeper: any Sleeper = ContinuousSleeper()
    ) {
        self.reporter = reporter
        self.now = now
        self.sleeper = sleeper
        startHintTimer(generation: 0)
    }

    /// Whether the strict hints of the signed-in account are known: its agent
    /// list answered once, or `maxHintWait` passed since the wait began.
    var hintsKnown: Bool {
        hintWait.withLock { $0.known }
    }

    /// Waits until the strict hints are known. True when it waited: a pin can
    /// have come meanwhile.
    @discardableResult
    func waitForHints() async -> Bool {
        if hintsKnown { return false }
        let id = UUID()
        await withTaskCancellationHandler {
            await withCheckedContinuation { continuation in
                let ready = hintWait.withLock { wait -> Bool in
                    if wait.known || Task.isCancelled { return true }
                    wait.waiters[id] = continuation
                    return false
                }
                if ready { continuation.resume() }
            }
        } onCancel: {
            hintWait.withLock { $0.waiters.removeValue(forKey: id) }?.resume()
        }
        return true
    }

    /// The agent list of the signed-in account answered, also with an error or
    /// with no agents: these are its strict hints from now on.
    func hintsRead(_ agentIds: Set<String>) {
        setStrictHints(agentIds)
        endHintWait(generation: nil)
    }

    /// Another account signed in: a plaintext connection waits again for its list.
    func accountChanged() {
        restartHintWait()
    }

    /// True when a plaintext connection to the agent may go out now. An agent
    /// that refused plaintext gets one attempt each `retryInterval`; an agent
    /// that the list shows in strict mode gets none.
    func claimAttempt(agentId: String) -> Bool {
        if hinted.withLock({ $0.contains(agentId) }) { return false }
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

    /// The agents that the agent list shows in strict mode. Only the plaintext
    /// path asks: a pinned agent never gets here. An agent whose hint went
    /// left strict mode, the relay says: its refusals are over too.
    func setStrictHints(_ agentIds: Set<String>) {
        // The waits go before the hint does: a claim in between must not meet
        // a wait that is over. claimAttempt never holds both locks.
        hinted.withLock { hinted in
            let left = hinted.subtracting(agentIds)
            if !left.isEmpty {
                held.withLock { held in left.forEach { held.removeValue(forKey: $0) } }
            }
            hinted = agentIds
        }
    }

    /// Sign-out: the waits belong to the account that left.
    func forgetAll() {
        held.withLock { $0.removeAll() }
        hinted.withLock { $0.removeAll() }
        restartHintWait()
    }

    /// A plaintext connection of the agent carried data: the agent left strict mode.
    func served(agentId: String) {
        let wasHeld = held.withLock { $0.removeValue(forKey: agentId) != nil }
        if wasHeld {
            reporter?.report(.plaintextServed(agentId: agentId))
        }
    }

    private func restartHintWait() {
        let generation = hintWait.withLock { wait -> Int in
            wait.generation += 1
            wait.known = false
            return wait.generation
        }
        startHintTimer(generation: generation)
    }

    private func startHintTimer(generation: Int) {
        Task { [weak self, sleeper] in
            try? await sleeper.sleep(for: Self.maxHintWait)
            self?.endHintWait(generation: generation)
        }
    }

    /// nil: the list answered, whichever wait runs.
    private func endHintWait(generation: Int?) {
        let waiters = hintWait.withLock { wait -> [CheckedContinuation<Void, Never>] in
            if let generation, generation != wait.generation { return [] }
            wait.known = true
            defer { wait.waiters.removeAll() }
            return Array(wait.waiters.values)
        }
        waiters.forEach { $0.resume() }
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

/// A plaintext WebSocket of an agent with no pin while the strict hints of the
/// account are not known. It opens nothing until they are, then asks the
/// factory again, so a hint or a pin that came meanwhile decides.
final class StrictHintWaitConnection: TerminableTransportConnection, Sendable {
    private enum Phase {
        case waiting
        case open(any WebSocketTransportConnection)
        case ended
    }

    let events: AsyncStream<WebSocketTransportEvent>
    private let gate: StrictModeGate
    private let make: @Sendable () -> any WebSocketTransportConnection
    private let sink: AsyncStream<WebSocketTransportEvent>.Continuation
    private let phase = OSAllocatedUnfairLock(initialState: Phase.waiting)
    private let forward = OSAllocatedUnfairLock<Task<Void, Never>?>(initialState: nil)

    init(gate: StrictModeGate, make: @escaping @Sendable () -> any WebSocketTransportConnection) {
        self.gate = gate
        self.make = make
        (events, sink) = AsyncStream.makeStream(of: WebSocketTransportEvent.self)
    }

    func start() {
        let task = Task { [gate, make, phase, sink] in
            await gate.waitForHints()
            guard phase.withLock({ if case .waiting = $0 { true } else { false } }) else { return }
            let inner = make()
            let opened = phase.withLock { phase -> Bool in
                guard case .waiting = phase else { return false }
                phase = .open(inner)
                return true
            }
            guard opened else {
                inner.cancel()
                return
            }
            inner.start()
            for await event in inner.events {
                sink.yield(event)
            }
            sink.finish()
        }
        forward.withLock { $0 = task }
    }

    func send(text: String) async -> Bool { await inner?.send(text: text) ?? false }
    func send(binary: Data) async -> Bool { await inner?.send(binary: binary) ?? false }

    func close(code: UInt16, reason: String) {
        if let inner = end() {
            inner.close(code: code, reason: reason)
        } else {
            stopWaiting()
        }
    }

    func cancel() {
        if let inner = end() {
            inner.cancel()
        } else {
            stopWaiting()
        }
    }

    func terminate(code: UInt16) {
        if let terminable = end() as? any TerminableTransportConnection {
            terminable.terminate(code: code)
            return
        }
        sink.yield(.closed(code: code, reason: ""))
        stopWaiting()
    }

    private var inner: (any WebSocketTransportConnection)? {
        phase.withLock { phase -> (any WebSocketTransportConnection)? in
            if case .open(let inner) = phase { inner } else { nil }
        }
    }

    /// The open connection, else nil and the wait ends.
    private func end() -> (any WebSocketTransportConnection)? {
        phase.withLock { phase -> (any WebSocketTransportConnection)? in
            if case .open(let inner) = phase { return inner }
            phase = .ended
            return nil
        }
    }

    private func stopWaiting() {
        sink.finish()
        forward.withLock { $0?.cancel() }
    }
}
