import Network
import XCTest
@testable import Mobaide

/// Holds every sleep until the test releases its duration, and shows which
/// durations are held, so the connect deadline is told apart from the ping
/// timer. A cancelled sleep stops being held, as `Task.sleep` would.
private final class HeldSleeper: Sleeper, @unchecked Sendable {
    private let lock = NSLock()
    private var waiters: [UUID: (duration: Duration, continuation: CheckedContinuation<Void, Error>)] = [:]

    var held: [Duration] { lock.withLock { waiters.values.map(\.duration).sorted() } }

    func sleep(for duration: Duration) async throws {
        let id = UUID()
        try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, Error>) in
                lock.withLock { waiters[id] = (duration, continuation) }
                if Task.isCancelled { drop(id) }
            }
        } onCancel: {
            drop(id)
        }
    }

    func release(_ duration: Duration) {
        let due: [CheckedContinuation<Void, Error>] = lock.withLock {
            let ids = waiters.filter { $0.value.duration == duration }.map(\.key)
            return ids.compactMap { waiters.removeValue(forKey: $0)?.continuation }
        }
        due.forEach { $0.resume() }
    }

    private func drop(_ id: UUID) {
        let waiter = lock.withLock { waiters.removeValue(forKey: id) }
        waiter?.continuation.resume(throwing: CancellationError())
    }
}

/// A connection's event stream as it arrived, and whether it ended.
private final class TransportRecorder: @unchecked Sendable {
    private let lock = NSLock()
    private var recorded: [WebSocketTransportEvent] = []
    private var ended = false
    private var task: Task<Void, Never>?

    var events: [WebSocketTransportEvent] { lock.withLock { recorded } }
    var isFinished: Bool { lock.withLock { ended } }

    init(_ stream: AsyncStream<WebSocketTransportEvent>) {
        task = Task { [weak self] in
            for await event in stream {
                self?.append(event)
            }
            self?.end()
        }
    }

    deinit {
        task?.cancel()
    }

    private func append(_ event: WebSocketTransportEvent) {
        lock.withLock { recorded.append(event) }
    }

    private func end() {
        lock.withLock { ended = true }
    }
}

/// A TCP listener on the loopback interface. With `upgrades` it answers the
/// WebSocket upgrade. Without it, it reads the upgrade request and never
/// answers, which is how a stalled TLS handshake or HTTP upgrade looks to the
/// client: `NWConnection` stays in `.preparing` and sends no event.
private final class LoopbackServer: @unchecked Sendable {
    private let upgrades: Bool
    private let listener: NWListener
    private let queue = DispatchQueue(label: "com.mobaide.tests.loopback-server")
    private let lock = NSLock()
    private var accepted: [NWConnection] = []
    private var bytesRead = 0
    private var peerClosures = 0

    var upgradeRequestBytes: Int { lock.withLock { bytesRead } }
    var closedByPeerCount: Int { lock.withLock { peerClosures } }

    init(upgrades: Bool) throws {
        self.upgrades = upgrades
        let parameters = NWParameters.tcp
        if upgrades {
            let options = NWProtocolWebSocket.Options()
            options.autoReplyPing = true
            parameters.defaultProtocolStack.applicationProtocols.insert(options, at: 0)
        }
        parameters.requiredInterfaceType = .loopback
        listener = try NWListener(using: parameters, on: .any)
        listener.newConnectionHandler = { [weak self] connection in
            self?.accept(connection)
        }
    }

    /// Starts listening and returns the URL a client connects to.
    func start() async throws -> URL {
        try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<URL, Error>) in
            listener.stateUpdateHandler = { [weak self] state in
                guard let self else { return }
                switch state {
                case .ready:
                    self.listener.stateUpdateHandler = nil
                    let port = self.listener.port?.rawValue ?? 0
                    continuation.resume(returning: URL(string: "ws://127.0.0.1:\(port)/ws")!)
                case .failed(let error):
                    self.listener.stateUpdateHandler = nil
                    continuation.resume(throwing: error)
                default:
                    break
                }
            }
            listener.start(queue: queue)
        }
    }

    func stop() {
        listener.cancel()
        lock.withLock { accepted }.forEach { $0.cancel() }
    }

    private func accept(_ connection: NWConnection) {
        lock.withLock { accepted.append(connection) }
        connection.start(queue: queue)
        if !upgrades { read(connection) }
    }

    private func read(_ connection: NWConnection) {
        connection.receive(minimumIncompleteLength: 1, maximumLength: 65_536) { [weak self] data, _, isComplete, error in
            guard let self else { return }
            self.lock.withLock { self.bytesRead += data?.count ?? 0 }
            if isComplete || error != nil {
                self.lock.withLock { self.peerClosures += 1 }
                return
            }
            self.read(connection)
        }
    }
}

/// The connect deadline of `NWWebSocketConnection`, on a real `NWConnection`
/// to a loopback listener. The sleeper stands in for the clock, so no test
/// waits the 30 s.
@MainActor
final class NWWebSocketConnectionTests: XCTestCase {
    private static let connectTimeout: Duration = .seconds(30)
    private static let pingInterval: Duration = .seconds(25)

    private func makeConnection(_ url: URL, sleeper: HeldSleeper) -> NWWebSocketConnection {
        NWWebSocketConnection(
            url: url,
            pingInterval: Self.pingInterval,
            connectTimeout: Self.connectTimeout,
            sleeper: sleeper
        )
    }

    func testConnectionThatNeverOpensFailsOnceAtTheDeadlineAndDropsTheSocket() async throws {
        let server = try LoopbackServer(upgrades: false)
        defer { server.stop() }
        let url = try await server.start()
        let sleeper = HeldSleeper()
        let connection = makeConnection(url, sleeper: sleeper)
        let recorder = TransportRecorder(connection.events)
        connection.start()
        await waitUntil { server.upgradeRequestBytes > 0 && sleeper.held == [Self.connectTimeout] }
        XCTAssertGreaterThan(server.upgradeRequestBytes, 0)
        XCTAssertEqual(sleeper.held, [Self.connectTimeout])

        sleeper.release(Self.connectTimeout)

        await waitUntil { recorder.isFinished && server.closedByPeerCount == 1 }
        XCTAssertTrue(recorder.isFinished)
        let events = recorder.events
        XCTAssertEqual(events.count, 1, "\(events)")
        guard case .failed(let error) = events.first else {
            return XCTFail("expected one .failed, got \(events)")
        }
        XCTAssertEqual(error, .network(String(describing: NWError.posix(.ETIMEDOUT))))
        XCTAssertEqual(server.closedByPeerCount, 1, "the stalled NWConnection was not cancelled")

        // A `.ready` that comes after the deadline opens nothing and arms no ping.
        connection.handle(.ready)
        XCTAssertEqual(recorder.events.count, 1, "\(recorder.events)")
        XCTAssertEqual(sleeper.held, [])
    }

    func testCloseBeforeReadyCancelsTheConnectionAtOnceAndALateReadyOpensNothing() async throws {
        // A close frame cannot go out before `.ready`, and its send completion
        // is not documented to run there, so waiting for it kept the
        // connection in `.preparing`.
        let server = try LoopbackServer(upgrades: false)
        defer { server.stop() }
        let url = try await server.start()
        let sleeper = HeldSleeper()
        let connection = makeConnection(url, sleeper: sleeper)
        let recorder = TransportRecorder(connection.events)
        connection.start()
        await waitUntil { server.upgradeRequestBytes > 0 && sleeper.held == [Self.connectTimeout] }
        XCTAssertGreaterThan(server.upgradeRequestBytes, 0)

        connection.close(code: 1000, reason: "")
        // A `.ready` already queued when the owner closed must not open.
        connection.handle(.ready)

        await waitUntil { recorder.isFinished && server.closedByPeerCount == 1 }
        XCTAssertTrue(recorder.isFinished, "the closed connection never ended its stream")
        XCTAssertTrue(recorder.events.isEmpty, "\(recorder.events)")
        XCTAssertEqual(server.closedByPeerCount, 1)
        XCTAssertEqual(sleeper.held, [], "a timer is still armed after close()")
    }

    func testConnectionThatOpensInTimeDisarmsTheDeadline() async throws {
        let server = try LoopbackServer(upgrades: true)
        defer { server.stop() }
        let url = try await server.start()
        let sleeper = HeldSleeper()
        let connection = makeConnection(url, sleeper: sleeper)
        defer { connection.cancel() }
        let recorder = TransportRecorder(connection.events)
        connection.start()

        // After `.ready` only the ping timer may still be waiting.
        await waitUntil { !recorder.events.isEmpty && sleeper.held == [Self.pingInterval] }
        let events = recorder.events
        XCTAssertEqual(events.count, 1, "\(events)")
        guard case .opened = events.first else {
            return XCTFail("expected .opened, got \(events)")
        }
        XCTAssertEqual(sleeper.held, [Self.pingInterval], "the connect deadline is still armed after .ready")
        XCTAssertFalse(recorder.isFinished)
    }
}
