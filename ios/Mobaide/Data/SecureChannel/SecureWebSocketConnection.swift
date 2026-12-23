import Foundation
import os

/// PROTOCOL.md, "Secure channel close codes". A code from the relay is a hint
/// only: no code selects plaintext, and no code deletes or replaces a key.
enum SecureChannelCloseCode {
    static let handshakeFailed: UInt16 = 4020
    static let recordInvalid: UInt16 = 4021
    static let deviceNotEnrolled: UInt16 = 4022
    static let pairingRefused: UInt16 = 4023
    static let openRefused: UInt16 = 4024
    static let timeout: UInt16 = 4027
    static let unavailable: UInt16 = 4028
    /// The agent is in strict mode: the relay closed a plaintext connection.
    static let secureChannelRequired: UInt16 = 4026
    static let agentOffline: UInt16 = 4012
    /// Used by this client when it replaces a connection after a pin change.
    static let rerouted: UInt16 = 1012
}

/// The `error` of an open result. It arrives inside the channel, so it is a
/// fact. An error that this client does not know reads as `openRefused`:
/// a refusal, never a reason to open anything else.
enum SecureOpenRefusal: String, Sendable, Equatable {
    case deviceNotEnrolled = "device_not_enrolled"
    case pairingRefused = "pairing_refused"
    /// The approval ticket of this device does not work at this agent.
    case approvalRefused = "approval_refused"
    /// The agent refuses browsers, and its record of this device says browser.
    case browsersRefused = "browsers_refused"
    case openRefused = "open_refused"

    var closeCode: UInt16 {
        switch self {
        case .deviceNotEnrolled: SecureChannelCloseCode.deviceNotEnrolled
        case .pairingRefused, .approvalRefused: SecureChannelCloseCode.pairingRefused
        case .browsersRefused, .openRefused: SecureChannelCloseCode.openRefused
        }
    }
}

extension SecureChannelWire.Purpose {
    /// The name in the relay route `/relay/ws/secure/{agent_id}/{purpose}`.
    var routeName: String {
        switch self {
        case .sessionIO: "session_io"
        case .sessionsList: "sessions_list"
        case .events: "events"
        case .autoscan: "autoscan"
        case .requests: "requests"
        }
    }

    /// Session I/O carries binary frames; every other purpose carries JSON text.
    var carriesJSON: Bool { self != .sessionIO }
}

/// What a secure connection learned about its agent.
enum SecureChannelReport: Sendable, Equatable {
    /// The handshake did not complete: this device cannot prove the agent.
    case handshakeFailed(agentId: String)
    case handshakeCompleted(agentId: String)
    case opened(agentId: String)
    case refused(agentId: String, SecureOpenRefusal)
    /// The open result `approval_refused`, in place of `refused`, with its reason.
    case approvalRefused(agentId: String, reason: ApprovalTicket.Refusal)
    case keysUnreadable
    /// The key store answered again after `keysUnreadable`.
    case keysReadable
    /// The agent refused a plaintext connection (`4026`, or `403`
    /// `secure_channel_required`): it serves only enrolled devices.
    case secureChannelRequired(agentId: String)
    /// A plaintext connection of that agent carried data again.
    case plaintextServed(agentId: String)
}

protocol SecureChannelReporting: Sendable {
    func report(_ report: SecureChannelReport)
}

struct SecureConnectionParameters: Sendable {
    let agentId: String
    let purpose: SecureChannelWire.Purpose
    var sessionId = ""
    let deviceKey: X25519KeyPair
    let agentKey: Data
    /// The relay device ID of this install, as sent in `mobile_device_id`.
    let deviceId: String
    let deviceName: String
    /// Only on the `requests` connection that enrols this device.
    var pairingSecret: String?
    /// Only on a `requests` connection, while this device holds an approval
    /// ticket for the agent.
    var approvalTicket: String?

    /// The open request. It never has both a pairing secret and a ticket.
    var openRequest: [String: String] {
        var request = ["device_id": deviceId]
        if let pairingSecret {
            request["pairing_secret"] = pairingSecret
        } else if let approvalTicket {
            request["approval_ticket"] = approvalTicket
        }
        return request
    }
}

struct SecureConnectionTiming: Sendable {
    var handshakeTimeout: Duration = .seconds(10)
    var openTimeout: Duration = .seconds(10)
    var pingInterval: Duration = .seconds(30)
    var confirmTimeout: Duration = .seconds(90)
    var confirmCheckInterval: Duration = .seconds(5)
    var flowWindow = SecureChannelWire.flowWindow
    var flowAckStep = SecureChannelWire.flowAckStep
}

/// A transport connection that this client can end as if the peer had closed
/// it, so the owner's normal reconnect logic opens a new one.
protocol TerminableTransportConnection: AnyObject, WebSocketTransportConnection {
    func terminate(code: UInt16)
}

/// One secure connection over one WebSocket: handshake message 1 and 2, the
/// open request, the open result, then records.
///
/// The owner sees the same events as on a plaintext connection: `.opened`
/// only after the open result is `ok`, then each decrypted message. A failed
/// check ends the connection with a `.closed` event and its code; the owner
/// reconnects with a new handshake. Nothing here ever sends plaintext.
///
/// Concurrency: one reader task owns the handshake and opens records in wire
/// order. One writer task seals each record just before it sends it, so every
/// record reaches the wire in counter order. A ping can go between two
/// fragments of a long message; the fragments of two messages never mix.
///
/// Flow control: the writer holds a record that carries a message while
/// `flowWindow` bytes or more are unconfirmed, and it never holds a ping. The
/// reader asks for a ping at once when `flowAckStep` bytes arrived since the
/// last ping of this side. So a long message on a slow link is confirmed
/// piece by piece and never meets the 90 s limit.
final class SecureWebSocketConnection: TerminableTransportConnection, Sendable {
    let events: AsyncStream<WebSocketTransportEvent>

    private enum Phase: Sendable {
        case idle
        case awaitingMessage2
        case awaitingOpenResult
        case open
        case closed
    }

    private struct State: Sendable {
        var phase = Phase.idle
        var channel: SecureChannel?
        var refusal: SecureOpenRefusal?
        /// Each record that the peer did not confirm yet: its number, its
        /// size on the wire, and the time it was handed to the WebSocket.
        var unconfirmed: [(index: UInt64, size: Int, at: ContinuousClock.Instant)] = []
        var unconfirmedBytes = 0
        var queue: [WriteJob] = []
        var firstRecordSent = false
        var pingDue = false
        /// The bytes of the records received since this side last sent a ping.
        var receivedSincePing = 0
        var tasks: [Task<Void, Never>] = []
    }

    private enum WriteJob: Sendable {
        case openRequest(Data)
        case message(Data, CheckedContinuation<Bool, Never>)
    }

    private enum WriteStep {
        case closed
        /// Nothing may go out now: wait for a job, a due ping or a confirmation.
        case wait
        case ping(SecureChannel)
        case start(WriteJob, SecureChannel)
        case fragment(SecureChannel)
    }

    private let parameters: SecureConnectionParameters
    private let inner: any WebSocketTransportConnection
    private let timing: SecureConnectionTiming
    private let sleeper: any Sleeper
    private let now: @Sendable () -> ContinuousClock.Instant
    private let reporter: (any SecureChannelReporting)?
    private let eventSink: AsyncStream<WebSocketTransportEvent>.Continuation
    // Wakes the writer. One buffered element is enough: it reads the whole
    // state again after each wake.
    private let wakeups: AsyncStream<Void>
    private let wake: AsyncStream<Void>.Continuation
    private let state = OSAllocatedUnfairLock(initialState: State())

    init(
        parameters: SecureConnectionParameters,
        inner: any WebSocketTransportConnection,
        timing: SecureConnectionTiming = SecureConnectionTiming(),
        sleeper: any Sleeper = ContinuousSleeper(),
        now: @escaping @Sendable () -> ContinuousClock.Instant = { ContinuousClock.now },
        reporter: (any SecureChannelReporting)? = nil
    ) {
        self.parameters = parameters
        self.inner = inner
        self.timing = timing
        self.sleeper = sleeper
        self.now = now
        self.reporter = reporter
        (events, eventSink) = AsyncStream.makeStream(of: WebSocketTransportEvent.self)
        (wakeups, wake) = AsyncStream.makeStream(of: Void.self, bufferingPolicy: .bufferingNewest(1))
    }

    /// The refusal of the open result, when the agent refused this connection.
    var refusal: SecureOpenRefusal? { state.withLock { $0.refusal } }

    // MARK: - WebSocketTransportConnection

    func start() {
        let reader = Task { await self.read() }
        // The writer is not tracked: it ends by itself after a close, when it
        // has answered the sender of the message it was sending.
        Task { await self.write() }
        track(reader)
        inner.start()
    }

    func send(text: String) async -> Bool {
        await enqueue(Data(text.utf8))
    }

    func send(binary: Data) async -> Bool {
        await enqueue(binary)
    }

    func close(code: UInt16, reason: String) {
        guard shutDown(emitting: nil) else { return }
        inner.close(code: code, reason: reason)
    }

    func cancel() {
        guard shutDown(emitting: nil) else { return }
        inner.cancel()
    }

    func terminate(code: UInt16) {
        guard shutDown(emitting: .closed(code: code, reason: "")) else { return }
        inner.close(code: WebSocketCore.normalCloseCode, reason: "")
    }

    // MARK: - Reader

    private func read() async {
        var handshake: DeviceHandshake?
        for await event in inner.events {
            switch event {
            case .opened:
                guard let (started, message1) = makeHandshake() else {
                    failHandshake()
                    return
                }
                handshake = started
                guard advance(from: .idle, to: .awaitingMessage2) else { return }
                arm(timing.handshakeTimeout, while: .awaitingMessage2)
                if await !inner.send(binary: message1) {
                    loseTransport()
                    return
                }
            case .binary(let data):
                switch state.withLock({ $0.phase }) {
                case .awaitingMessage2:
                    guard let channel = try? handshake?.finish(message2: data) else {
                        failHandshake()
                        return
                    }
                    handshake = nil
                    guard beginOpen(channel) else { return }
                case .awaitingOpenResult:
                    guard readOpenResult(data) else { return }
                case .open:
                    guard deliver(data) else { return }
                case .idle, .closed:
                    break
                }
            case .text:
                // Only the relay can send text on a secure connection. It is
                // never agent data: shown to nobody, no parameter taken from it.
                break
            case .closed(let code, let reason):
                let inHandshake = state.withLock { $0.phase == .awaitingMessage2 }
                if inHandshake, code == SecureChannelCloseCode.handshakeFailed {
                    reporter?.report(.handshakeFailed(agentId: parameters.agentId))
                }
                shutDown(emitting: .closed(code: code, reason: reason))
                return
            case .failed(let error):
                shutDown(emitting: .failed(error))
                return
            }
        }
        if shutDown(emitting: nil) {
            inner.cancel()
        }
    }

    private func makeHandshake() -> (DeviceHandshake, Data)? {
        do {
            let prologue = try SecureChannelWire.prologue(
                purpose: parameters.purpose,
                agentId: parameters.agentId,
                sessionId: parameters.sessionId
            )
            let handshake = try DeviceHandshake(
                deviceKey: parameters.deviceKey,
                agentPublicKey: parameters.agentKey,
                prologue: prologue
            )
            let hello = DeviceHello(name: DeviceHello.cleanName(parameters.deviceName))
            return (handshake, try handshake.start(hello: hello))
        } catch {
            return nil
        }
    }

    /// Message 2 is valid: send the open request as the first record, then
    /// start the liveness timers.
    private func beginOpen(_ channel: SecureChannel) -> Bool {
        guard let encoded = try? JSONEncoder().encode(parameters.openRequest) else {
            fail(code: SecureChannelCloseCode.recordInvalid)
            return false
        }
        let opened = state.withLock { state -> Bool in
            guard state.phase == .awaitingMessage2 else { return false }
            state.channel = channel
            state.phase = .awaitingOpenResult
            state.queue.append(.openRequest(encoded))
            return true
        }
        guard opened else { return false }
        reporter?.report(.handshakeCompleted(agentId: parameters.agentId))
        wake.yield()
        arm(timing.openTimeout, while: .awaitingOpenResult)
        startLiveness()
        return true
    }

    private func readOpenResult(_ record: Data) -> Bool {
        guard let opened = open(record) else { return false }
        guard case .message(let message) = opened else { return true }
        guard let result = try? JSONSerialization.jsonObject(with: message) as? [String: Any],
              // A cast to Bool also takes the number 1.
              let ok = result["ok"] as? NSNumber, CFGetTypeID(ok) == CFBooleanGetTypeID()
        else {
            fail(code: SecureChannelCloseCode.recordInvalid)
            return false
        }
        guard ok.boolValue else {
            let refusal = (result["error"] as? String).flatMap(SecureOpenRefusal.init(rawValue:)) ?? .openRefused
            state.withLock { $0.refusal = refusal }
            if refusal == .approvalRefused {
                let reason = ApprovalTicket.Refusal(reason: result["reason"] as? String)
                reporter?.report(.approvalRefused(agentId: parameters.agentId, reason: reason))
            } else {
                reporter?.report(.refused(agentId: parameters.agentId, refusal))
            }
            fail(code: refusal.closeCode, closingWith: WebSocketCore.normalCloseCode)
            return false
        }
        guard advance(from: .awaitingOpenResult, to: .open) else { return false }
        reporter?.report(.opened(agentId: parameters.agentId))
        eventSink.yield(.opened)
        return true
    }

    private func deliver(_ record: Data) -> Bool {
        guard let opened = open(record) else { return false }
        guard case .message(let message) = opened else { return true }
        guard parameters.purpose.carriesJSON else {
            eventSink.yield(.binary(message))
            return true
        }
        guard let text = String(data: message, encoding: .utf8),
              (try? JSONSerialization.jsonObject(with: message, options: [.fragmentsAllowed])) != nil
        else {
            fail(code: SecureChannelCloseCode.recordInvalid)
            return false
        }
        eventSink.yield(.text(text))
        return true
    }

    private enum Opened {
        case message(Data)
        /// A fragment or a ping: valid, and it completes no message.
        case nothing
    }

    /// nil: the record failed a check and the connection is closed.
    private func open(_ record: Data) -> Opened? {
        guard let channel = state.withLock({ $0.channel }) else { return nil }
        // Before the record: after a wake, a record that the relay held over
        // the sleep can come before the wake check, and a late ping must not
        // confirm what was already too old.
        guard !hasOverdueRecord() else {
            fail(code: SecureChannelCloseCode.timeout)
            return nil
        }
        // After it too: the limit can pass while the record is read.
        defer { enforceConfirmLimit() }
        do {
            let opened = try channel.open(record).map(Opened.message) ?? .nothing
            state.withLock { state in
                state.receivedSincePing += record.count
                if state.receivedSincePing >= timing.flowAckStep {
                    state.pingDue = true
                }
            }
            // The record can be a ping that confirms what the writer waits for.
            wake.yield()
            return opened
        } catch {
            fail(code: SecureChannelCloseCode.recordInvalid)
            return nil
        }
    }

    // MARK: - Writer

    private func enqueue(_ message: Data) async -> Bool {
        await withCheckedContinuation { done in
            let accepted = state.withLock { state -> Bool in
                guard state.phase == .open else { return false }
                state.queue.append(.message(message, done))
                return true
            }
            if accepted {
                wake.yield()
            } else {
                done.resume(returning: false)
            }
        }
    }

    private func write() async {
        var sealer: SecureChannel.RecordSealer?
        var done: CheckedContinuation<Bool, Never>?
        var wakeups = wakeups.makeAsyncIterator()
        while true {
            enforceConfirmLimit()
            switch nextStep(sending: sealer != nil) {
            case .closed:
                done?.resume(returning: false)
                return
            case .wait:
                _ = await wakeups.next()
            case .ping(let channel):
                guard let record = try? channel.ping() else {
                    fail(code: SecureChannelCloseCode.recordInvalid)
                    continue
                }
                await put(record, of: channel)
            case .start(let job, let channel):
                let message: Data
                switch job {
                case .openRequest(let request):
                    message = request
                case .message(let body, let sender):
                    message = body
                    done = sender
                }
                do {
                    sealer = try channel.sealEach(message)
                } catch {
                    // The message cannot be sent (too long). Nothing went on
                    // the wire, and the connection stays open.
                    done?.resume(returning: false)
                    done = nil
                }
            case .fragment(let channel):
                do {
                    guard let record = try sealer?.next() else {
                        sealer = nil
                        continue
                    }
                    guard await put(record, of: channel) else { continue }
                } catch {
                    fail(code: SecureChannelCloseCode.recordInvalid)
                    continue
                }
                if sealer?.isDone == true {
                    done?.resume(returning: true)
                    done = nil
                    sealer = nil
                }
            }
        }
    }

    /// What the writer may do now. A due ping always goes first and is never
    /// held back. A record that carries a message waits while the unconfirmed
    /// bytes are at the window or over it.
    private func nextStep(sending: Bool) -> WriteStep {
        state.withLock { state in
            guard state.phase != .closed else { return .closed }
            guard let channel = state.channel else { return .wait }
            if state.pingDue, state.firstRecordSent {
                state.pingDue = false
                state.receivedSincePing = 0
                return .ping(channel)
            }
            Self.dropConfirmed(&state, by: channel)
            guard state.unconfirmedBytes < timing.flowWindow else { return .wait }
            if sending { return .fragment(channel) }
            guard !state.queue.isEmpty else { return .wait }
            return .start(state.queue.removeFirst(), channel)
        }
    }

    /// Hands one sealed record to the WebSocket. Its 90 s clock starts here,
    /// after any wait for the window. The counters moved with the seal, so a
    /// record that does not reach the wire leaves both sides out of step, and
    /// the connection ends.
    @discardableResult
    private func put(_ record: Data, of channel: SecureChannel) async -> Bool {
        let entry = (index: channel.recordsSent - 1, size: record.count, at: now())
        state.withLock { state in
            guard state.phase != .closed else { return }
            state.unconfirmed.append(entry)
            state.unconfirmedBytes += entry.size
            state.firstRecordSent = true
        }
        guard await inner.send(binary: record) else {
            loseTransport()
            return false
        }
        return true
    }

    private static func dropConfirmed(_ state: inout State, by channel: SecureChannel) {
        let confirmed = channel.recordsAcked
        while let oldest = state.unconfirmed.first, oldest.index < confirmed {
            state.unconfirmedBytes -= oldest.size
            state.unconfirmed.removeFirst()
        }
    }

    // MARK: - Timers

    private func arm(_ limit: Duration, while phase: Phase) {
        track(Task { [sleeper] in
            guard (try? await sleeper.sleep(for: limit)) != nil else { return }
            guard self.state.withLock({ $0.phase == phase }) else { return }
            if phase == .awaitingMessage2 {
                self.failHandshake()
            } else {
                self.fail(code: SecureChannelCloseCode.timeout)
            }
        })
    }

    /// After the open request: a ping every 30 s, and a close when a record
    /// sent 90 s ago is still not confirmed.
    private func startLiveness() {
        track(Task { [sleeper, timing] in
            while !Task.isCancelled {
                guard (try? await sleeper.sleep(for: timing.pingInterval)) != nil else { return }
                self.state.withLock { $0.pingDue = true }
                self.wake.yield()
            }
        })
        track(Task { [sleeper, timing] in
            while !Task.isCancelled {
                guard (try? await sleeper.sleep(for: timing.confirmCheckInterval)) != nil else { return }
                self.enforceConfirmLimit()
            }
        })
    }

    /// Closes with 4027 when a record that this side sent `confirmTimeout` ago
    /// is still not confirmed. The times come from `ContinuousClock`, which
    /// keeps counting while the device sleeps or the app is suspended. The
    /// timer loop cannot run then, so the check also runs when the app wakes
    /// and before each record is read or written.
    func enforceConfirmLimit() {
        if hasOverdueRecord() {
            fail(code: SecureChannelCloseCode.timeout)
        }
    }

    private func hasOverdueRecord() -> Bool {
        let time = now()
        return state.withLock { state in
            guard let channel = state.channel else { return false }
            Self.dropConfirmed(&state, by: channel)
            guard let oldest = state.unconfirmed.first else { return false }
            return time - oldest.at >= timing.confirmTimeout
        }
    }

    // MARK: - State

    private func track(_ task: Task<Void, Never>) {
        let closed = state.withLock { state -> Bool in
            guard state.phase != .closed else { return true }
            state.tasks.append(task)
            return false
        }
        if closed { task.cancel() }
    }

    private func advance(from: Phase, to: Phase) -> Bool {
        state.withLock { state in
            guard state.phase == from else { return false }
            state.phase = to
            return true
        }
    }

    private func failHandshake() {
        reporter?.report(.handshakeFailed(agentId: parameters.agentId))
        fail(code: SecureChannelCloseCode.handshakeFailed)
    }

    /// This side found the fault: tell the owner with `code` and close the
    /// WebSocket with the same code unless another one is given.
    private func fail(code: UInt16, closingWith wireCode: UInt16? = nil) {
        guard shutDown(emitting: .closed(code: code, reason: "")) else { return }
        inner.close(code: wireCode ?? code, reason: "")
    }

    private func loseTransport() {
        guard shutDown(emitting: .failed(.network("WebSocket send failed"))) else { return }
        inner.cancel()
    }

    /// True for the one caller that closes the connection. After it, no
    /// record is opened or sealed, so a late record has no effect.
    @discardableResult
    private func shutDown(emitting event: WebSocketTransportEvent?) -> Bool {
        let closing = state.withLock { state -> (tasks: [Task<Void, Never>], queue: [WriteJob])? in
            guard state.phase != .closed else { return nil }
            state.phase = .closed
            state.channel = nil
            state.unconfirmed = []
            state.unconfirmedBytes = 0
            defer {
                state.tasks = []
                state.queue = []
            }
            return (state.tasks, state.queue)
        }
        guard let closing else { return false }
        closing.tasks.forEach { $0.cancel() }
        for case .message(_, let done) in closing.queue {
            done.resume(returning: false)
        }
        wake.finish()
        if let event {
            eventSink.yield(event)
        }
        eventSink.finish()
        return true
    }
}
