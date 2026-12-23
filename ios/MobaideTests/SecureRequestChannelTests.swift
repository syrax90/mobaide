import XCTest
@testable import Mobaide

/// The request connections the channel asked for, in order.
private final class Connections: @unchecked Sendable {
    private let lock = NSLock()
    private var made: [FakeWebSocketConnection] = []

    var all: [FakeWebSocketConnection] { lock.withLock { made } }
    var count: Int { all.count }

    func make() -> FakeWebSocketConnection {
        let connection = FakeWebSocketConnection(url: URL(string: "wss://relay.test/relay/ws/secure/A1/requests")!)
        lock.withLock { made.append(connection) }
        return connection
    }
}

/// The time of the channel: it moves only when the test moves it.
private final class TestClock: @unchecked Sendable {
    private let lock = NSLock()
    private let start = ContinuousClock.now
    private var offset = Duration.zero

    var now: ContinuousClock.Instant { lock.withLock { start.advanced(by: offset) } }
    func advance(by duration: Duration) { lock.withLock { offset += duration } }
}

/// The end of one call, once it has one.
private final class CallOutcome: @unchecked Sendable {
    private let lock = NSLock()
    private var stored: Result<AgentChannelResponse, any Error>?

    var result: Result<AgentChannelResponse, any Error>? { lock.withLock { stored } }
    func set(_ result: Result<AgentChannelResponse, any Error>) { lock.withLock { stored = result } }
}

/// The hold of `SecureRequestChannel` after a connection that did not open
/// (PROTOCOL.md, "Secure channel client rules", Requests): new calls get the
/// same `503` and open no connection until the hold ends.
final class SecureRequestChannelTests: XCTestCase {
    private static let offline = APIError(code: 503, errorBody: SecureRequestChannel.closedBody)

    private let connections = Connections()
    private let clock = TestClock()
    private let sleeper = ManualSleeper()
    private var channel: SecureRequestChannel!
    private var calls = 0

    override func setUp() {
        super.setUp()
        let connections = connections
        let clock = clock
        channel = SecureRequestChannel(
            connect: { _ in connections.make() },
            sleeper: sleeper,
            now: { clock.now }
        )
    }

    override func tearDown() async throws {
        await channel.close()
        try await super.tearDown()
    }

    private func waitUntil(
        _ what: String, timeout: Duration = .seconds(5),
        file: StaticString = #filePath, line: UInt = #line,
        _ condition: () -> Bool
    ) async {
        let deadline = ContinuousClock.now.advanced(by: timeout)
        while !condition() {
            guard ContinuousClock.now < deadline else {
                return XCTFail("timed out: \(what)", file: file, line: line)
            }
            try? await Task.sleep(for: .milliseconds(2))
        }
    }

    private func call() -> (id: String, outcome: CallOutcome) {
        calls += 1
        let request = AgentChannelRequest(requestId: "request-\(calls)", method: "GET", path: "/api/sessions")
        let outcome = CallOutcome()
        let channel = channel!
        Task {
            do {
                outcome.set(.success(try await channel.send(request, token: "tok")))
            } catch {
                outcome.set(.failure(error))
            }
        }
        return (request.requestId, outcome)
    }

    /// The `number`th connection, once the channel started it.
    private func connection(
        _ number: Int, file: StaticString = #filePath, line: UInt = #line
    ) async throws -> FakeWebSocketConnection {
        await waitUntil("connection \(number)", file: file, line: line) {
            connections.count >= number && connections.all[number - 1].started
        }
        return try XCTUnwrap(connections.all.dropFirst(number - 1).first, file: file, line: line)
    }

    private func error(
        of outcome: CallOutcome, file: StaticString = #filePath, line: UInt = #line
    ) async -> APIError? {
        await waitUntil("the call ends", file: file, line: line) { outcome.result != nil }
        guard case .failure(let error) = outcome.result else { return nil }
        return error as? APIError
    }

    /// A screen that polls every second. Each new connection fails its
    /// handshake, and each call gets `503`.
    private func pollEverySecond(
        for seconds: Int, file: StaticString = #filePath, line: UInt = #line
    ) async throws {
        for _ in 0..<seconds {
            let before = connections.count
            let pending = call().outcome
            await waitUntil("the call ends or opens a connection", file: file, line: line) {
                pending.result != nil || connections.count > before
            }
            if connections.count > before {
                let socket = try await connection(before + 1, file: file, line: line)
                socket.emit(.closed(code: SecureChannelCloseCode.handshakeFailed, reason: ""))
            }
            let failure = await error(of: pending, file: file, line: line)
            XCTAssertEqual(failure, Self.offline, file: file, line: line)
            clock.advance(by: .seconds(1))
        }
    }

    func testAResponseWithoutAnIntegerStatusClosesWith4021() async throws {
        for (index, status) in [#""200""#, "null", "200.5", "true"].enumerated() {
            let pending = call()
            let socket = try await connection(index + 1)
            socket.emit(.opened)
            await waitUntil("the request") { !socket.sentTexts.isEmpty }

            socket.emit(.text(#"{"request_id":"\#(pending.id)","status":\#(status)}"#))

            let failure = await error(of: pending.outcome)
            XCTAssertEqual(failure, Self.offline, status)
            XCTAssertEqual(socket.closeCalls.map(\.code), [SecureChannelCloseCode.recordInvalid], status)
            await channel.close()
        }
    }

    func testDeviceNotEnrolledHoldsNewConnectionsFor30Seconds() async throws {
        let refused = call().outcome
        try await connection(1).emit(.closed(code: SecureChannelCloseCode.deviceNotEnrolled, reason: ""))
        let refusedError = await error(of: refused)
        XCTAssertEqual(refusedError, Self.offline)

        clock.advance(by: .milliseconds(29_999))
        let held = await error(of: call().outcome)
        XCTAssertEqual(held, Self.offline, "a call inside the hold gets the same 503")
        XCTAssertEqual(connections.count, 1, "a call inside the hold opens no connection")

        clock.advance(by: .milliseconds(1))
        _ = call()
        _ = try await connection(2)
    }

    func testFailedHandshakesInARowHoldLongerEachTimeUntilAConnectionOpens() async throws {
        try await pollEverySecond(for: 120)
        // Opened at 0, 1, 3, 7, 15, 31, 61 and 91 s: 1 s, doubled after each failure, up to 30 s.
        XCTAssertEqual(connections.count, 8)

        clock.advance(by: .seconds(1))
        let (id, answered) = call()
        let socket = try await connection(9)
        socket.emit(.opened)
        await waitUntil("the call goes out") { socket.sentTexts.count == 1 }
        socket.emit(.text(#"{"request_id":"\#(id)","status":200,"body":[]}"#))
        await waitUntil("the call is answered") { answered.result != nil }
        let response = try XCTUnwrap(answered.result).get()
        XCTAssertEqual(response.status, 200)

        // The idle limit passes and closes the connection, with no hold.
        await waitUntil("the idle connection closes") {
            sleeper.tick()
            return socket.closeCalls.count == 1
        }

        try await pollEverySecond(for: 2)
        // The open connection started the count again: 1 s, not 30 s.
        XCTAssertEqual(connections.count, 11)
    }

    func testCloseEndsTheHoldAndStartsTheCountAgain() async throws {
        // Fails at 0 and 1 s: no new connection before 3 s.
        try await pollEverySecond(for: 2)
        XCTAssertEqual(connections.count, 2)

        // As `SecureRequestRouter.close(agentId:)` does after a new pin.
        await channel.close()

        // Opens at once at 2 s, then 1 s later: the count started again.
        try await pollEverySecond(for: 2)
        XCTAssertEqual(connections.count, 4)
    }

    func testAConnectionThatClosesBeforeOpeningForAnotherReasonHoldsNothing() async throws {
        let first = call().outcome
        try await connection(1).emit(.closed(code: SecureChannelCloseCode.agentOffline, reason: ""))
        let firstError = await error(of: first)
        XCTAssertEqual(firstError, Self.offline)

        _ = call()
        _ = try await connection(2)
    }
}
