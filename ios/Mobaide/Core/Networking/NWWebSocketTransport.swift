import Foundation
import Network

struct NWWebSocketTransportFactory: WebSocketTransportFactory {
    let pingInterval: Duration
    let connectTimeout: Duration
    let sleeper: any Sleeper

    init(
        pingInterval: Duration = .seconds(30),
        connectTimeout: Duration = .seconds(30),
        sleeper: any Sleeper = ContinuousSleeper()
    ) {
        self.pingInterval = pingInterval
        self.connectTimeout = connectTimeout
        self.sleeper = sleeper
    }

    func makeConnection(url: URL) -> any WebSocketTransportConnection {
        NWWebSocketConnection(url: url, pingInterval: pingInterval, connectTimeout: connectTimeout, sleeper: sleeper)
    }
}

/// Network.framework WebSocket transport.
///
/// - Network.framework has no built-in ping interval (OkHttp's
///   `pingInterval(30s)` equivalent), so a client-driven ping task sends a
///   ping frame every `pingInterval` and fails the connection when the
///   previous ping got no pong.
/// - Network.framework has no deadline for the TLS handshake or the HTTP
///   upgrade either: a stalled one stays in `.preparing` and sends no event.
///   A connection that is not `.ready` after `connectTimeout` fails with
///   `ETIMEDOUT`, so its owner reconnects.
/// - Server close frames can arrive either as receive-loop metadata
///   (`opcode == .close`) or as a connection failure; both paths emit exactly
///   one terminal event on the stream.
/// - A rejected HTTP upgrade surfaces as an NW error without the HTTP status,
///   so it maps to `.network` (status unknown) rather than `.upgradeRejected`.
///   The backend rejects unauthenticated handshakes *before* accepting (the
///   ASGI server collapses the 4001/4010 close into a plain HTTP rejection),
///   which OkHttp on Android also sees as a non-401 failure — both platforms
///   route it to the reconnect path, and terminal auth handling happens in
///   the token-refreshing URL provider. `.upgradeRejected(statusCode:)`
///   exists for transports/intermediaries that do surface a real 401
///   (PROTOCOL.md: HTTP 401 at upgrade ≡ token rejected).
final class NWWebSocketConnection: TerminableTransportConnection, @unchecked Sendable {
    let events: AsyncStream<WebSocketTransportEvent>

    private let connection: NWConnection
    private let continuation: AsyncStream<WebSocketTransportEvent>.Continuation
    private let queue = DispatchQueue(label: "com.mobaide.app.websocket")
    private let pingInterval: Duration
    private let connectTimeout: Duration
    private let sleeper: any Sleeper
    private let lock = NSLock()
    private var pingTask: Task<Void, Never>?
    private var connectDeadlineTask: Task<Void, Never>?
    private var finished = false
    private var opened = false
    /// `close` or `cancel` ran: a `.ready` still queued must not open.
    private var stopRequested = false
    private var awaitingPong = false

    init(url: URL, pingInterval: Duration, connectTimeout: Duration, sleeper: any Sleeper) {
        self.pingInterval = pingInterval
        self.connectTimeout = connectTimeout
        self.sleeper = sleeper

        let parameters: NWParameters = url.scheme == "wss" ? .tls : .tcp
        let wsOptions = NWProtocolWebSocket.Options()
        wsOptions.autoReplyPing = true
        parameters.defaultProtocolStack.applicationProtocols.insert(wsOptions, at: 0)
        connection = NWConnection(to: .url(url), using: parameters)
        (events, continuation) = AsyncStream.makeStream(of: WebSocketTransportEvent.self)
    }

    func start() {
        connection.stateUpdateHandler = { [weak self] state in
            self?.handle(state)
        }
        // Armed before the start, so a fast `.ready` always finds it to cancel.
        startConnectDeadline()
        connection.start(queue: queue)
    }

    /// Runs on `queue`. Internal so tests can deliver a `.ready` that comes
    /// too late.
    func handle(_ state: NWConnection.State) {
        switch state {
        case .ready:
            guard markOpened() else {
                connection.cancel()
                return
            }
            cancelConnectDeadline()
            continuation.yield(.opened)
            receiveLoop()
            startPing()
        case .failed(let error):
            emitFailureAndFinish(error)
        case .waiting(let error):
            // NWConnection retries forever in .waiting; the reconnect
            // policy lives in WebSocketCore, so fail fast like OkHttp.
            connection.cancel()
            emitFailureAndFinish(error)
        case .cancelled:
            finish()
        default:
            break
        }
    }

    func send(text: String) async -> Bool {
        await sendMessage(content: Data(text.utf8), opcode: .text, identifier: "text")
    }

    func send(binary: Data) async -> Bool {
        await sendMessage(content: binary, opcode: .binary, identifier: "binary")
    }

    func close(code: UInt16, reason: String) {
        cancelTimers()
        let wasOpened = lock.withLock {
            stopRequested = true
            return opened
        }
        // Only an open WebSocket can take a close frame. Before `.ready` the
        // send completion is not documented to run, so the connection would
        // stay in `.preparing`.
        guard wasOpened else {
            connection.cancel()
            return
        }
        let metadata = NWProtocolWebSocket.Metadata(opcode: .close)
        if let defined = NWProtocolWebSocket.CloseCode.Defined(rawValue: code) {
            metadata.closeCode = .protocolCode(defined)
        } else {
            metadata.closeCode = .privateCode(code)
        }
        let context = NWConnection.ContentContext(identifier: "close", metadata: [metadata])
        let payload = reason.isEmpty ? nil : Data(reason.utf8)
        connection.send(
            content: payload,
            contentContext: context,
            isComplete: true,
            completion: .contentProcessed { [weak self] _ in
                self?.connection.cancel()
            }
        )
    }

    func cancel() {
        cancelTimers()
        lock.withLock { stopRequested = true }
        connection.cancel()
    }

    func terminate(code: UInt16) {
        emitCloseAndFinish(code: code, reason: "")
        connection.cancel()
    }

    private func sendMessage(content: Data, opcode: NWProtocolWebSocket.Opcode, identifier: String) async -> Bool {
        await withCheckedContinuation { done in
            let metadata = NWProtocolWebSocket.Metadata(opcode: opcode)
            let context = NWConnection.ContentContext(identifier: identifier, metadata: [metadata])
            connection.send(
                content: content,
                contentContext: context,
                isComplete: true,
                completion: .contentProcessed { error in
                    done.resume(returning: error == nil)
                }
            )
        }
    }

    private func receiveLoop() {
        connection.receiveMessage { [weak self] data, context, _, error in
            guard let self else { return }
            if let metadata = context?.protocolMetadata(definition: NWProtocolWebSocket.definition)
                as? NWProtocolWebSocket.Metadata {
                switch metadata.opcode {
                case .close:
                    let code: UInt16
                    switch metadata.closeCode {
                    case .protocolCode(let defined):
                        code = UInt16(defined.rawValue)
                    case .applicationCode(let raw), .privateCode(let raw):
                        code = raw
                    @unknown default:
                        code = 1005
                    }
                    let reason = data.map { String(decoding: $0, as: UTF8.self) } ?? ""
                    self.emitCloseAndFinish(code: code, reason: reason)
                    self.connection.cancel()
                    return
                case .text:
                    self.continuation.yield(.text(String(decoding: data ?? Data(), as: UTF8.self)))
                case .binary:
                    self.continuation.yield(.binary(data ?? Data()))
                default:
                    break
                }
            }
            if let error {
                self.emitFailureAndFinish(error)
                self.connection.cancel()
                return
            }
            self.receiveLoop()
        }
    }

    private func startPing() {
        let task = Task { [weak self, sleeper, pingInterval] in
            while !Task.isCancelled {
                guard (try? await sleeper.sleep(for: pingInterval)) != nil, !Task.isCancelled else { return }
                guard let self else { return }
                self.sendPing()
            }
        }
        // `terminate` can finish the connection off `queue` between
        // `markOpened` and here; its `cancelTimers` ran before this task existed.
        let stored = lock.withLock {
            guard !finished else { return false }
            pingTask = task
            return true
        }
        if !stored { task.cancel() }
    }

    /// A ping still unanswered at the next tick means the peer is gone even
    /// though TCP keeps taking bytes (a half-open socket), so the connection
    /// fails and `WebSocketCore` reconnects (OkHttp `pingInterval` parity).
    private func sendPing() {
        let missedPong = lock.withLock {
            let missed = awaitingPong
            awaitingPong = true
            return missed
        }
        if missedPong {
            emitFailureAndFinish(.posix(.ETIMEDOUT))
            connection.cancel()
            return
        }
        let metadata = NWProtocolWebSocket.Metadata(opcode: .ping)
        metadata.setPongHandler(queue) { [weak self] error in
            guard let self, error == nil else { return }
            self.lock.withLock { self.awaitingPong = false }
        }
        let context = NWConnection.ContentContext(identifier: "ping", metadata: [metadata])
        connection.send(content: nil, contentContext: context, isComplete: true, completion: .contentProcessed { _ in })
    }

    /// The check runs on `queue`, after any state update already queued
    /// there, so a `.ready` delivered first wins and one delivered later
    /// finds the connection finished.
    private func startConnectDeadline() {
        let task = Task { [weak self, sleeper, connectTimeout] in
            guard (try? await sleeper.sleep(for: connectTimeout)) != nil, !Task.isCancelled else { return }
            guard let self else { return }
            self.queue.async { [weak self] in
                self?.expireConnectDeadline()
            }
        }
        lock.withLock { connectDeadlineTask = task }
    }

    private func expireConnectDeadline() {
        guard lock.withLock({ !opened && !finished && !stopRequested }) else { return }
        emitFailureAndFinish(.posix(.ETIMEDOUT))
        connection.cancel()
    }

    /// True when the connection may open: no terminal event, `close`,
    /// `cancel` or connect timeout came first.
    private func markOpened() -> Bool {
        lock.withLock {
            guard !finished, !stopRequested else { return false }
            opened = true
            return true
        }
    }

    private func cancelConnectDeadline() {
        lock.withLock {
            connectDeadlineTask?.cancel()
            connectDeadlineTask = nil
        }
    }

    private func cancelTimers() {
        lock.withLock {
            pingTask?.cancel()
            pingTask = nil
            connectDeadlineTask?.cancel()
            connectDeadlineTask = nil
        }
    }

    private func emitCloseAndFinish(code: UInt16, reason: String) {
        guard markFinished() else { return }
        continuation.yield(.closed(code: code, reason: reason))
        continuation.finish()
        cancelTimers()
    }

    private func emitFailureAndFinish(_ error: NWError) {
        guard markFinished() else { return }
        continuation.yield(.failed(.network(String(describing: error))))
        continuation.finish()
        cancelTimers()
    }

    private func finish() {
        guard markFinished() else { return }
        continuation.finish()
        cancelTimers()
    }

    /// Exactly-one-terminal-event guard across the receive-metadata close and
    /// connection-failure races; true only for the first caller.
    private func markFinished() -> Bool {
        lock.withLock {
            let wasFinished = finished
            finished = true
            return !wasFinished
        }
    }
}
