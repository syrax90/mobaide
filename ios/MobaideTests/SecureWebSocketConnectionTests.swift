import XCTest
@testable import Mobaide

private final class EventLog: @unchecked Sendable {
    private let lock = NSLock()
    private var stored: [WebSocketTransportEvent] = []

    func append(_ event: WebSocketTransportEvent) { lock.withLock { stored.append(event) } }
    var all: [WebSocketTransportEvent] { lock.withLock { stored } }

    var openedCount: Int {
        all.filter { if case .opened = $0 { true } else { false } }.count
    }

    var binaries: [Data] {
        all.compactMap { if case .binary(let data) = $0 { data } else { nil } }
    }

    var closeCode: UInt16? {
        all.compactMap { if case .closed(let code, _) = $0 { code } else { nil } }.first
    }
}

/// The time of a simulated link: it moves only when the test delivers bytes.
private final class VirtualClock: @unchecked Sendable {
    private let lock = NSLock()
    private let start = ContinuousClock.now
    private var offset = Duration.zero

    var now: ContinuousClock.Instant { lock.withLock { start.advanced(by: offset) } }
    var elapsed: Duration { lock.withLock { offset } }
    func advance(by duration: Duration) { lock.withLock { offset += duration } }
}

/// `SecureWebSocketConnection` against a real handshake: a test-only agent
/// answers as the responder over a fake socket. Covers the connection order,
/// a changed record, the 90 s rule, and the flow control (the window of the
/// sender and the ping of the receiver).
final class SecureWebSocketConnectionTests: XCTestCase {
    private let agent = TestSecureAgent()
    private let deviceId = "0f8fad5b-d9cb-469f-a165-70867728950e"
    private var socket: FakeWebSocketConnection!
    private var connection: SecureWebSocketConnection!
    private var log: EventLog!
    private var collector: Task<Void, Never>?

    override func tearDown() {
        connection?.cancel()
        collector?.cancel()
        super.tearDown()
    }

    private func waitUntil(
        _ what: String, timeout: Duration = .seconds(20),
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

    /// The records that the device put on the socket after handshake message 1.
    private var records: [Data] { Array(socket.sentBinaries.dropFirst()) }

    private func start(
        timing: SecureConnectionTiming = SecureConnectionTiming(),
        now: @escaping @Sendable () -> ContinuousClock.Instant = { ContinuousClock.now }
    ) {
        socket = FakeWebSocketConnection(url: URL(string: "wss://relay.test/relay/ws/secure/A1/session_io")!)
        connection = SecureWebSocketConnection(
            parameters: SecureConnectionParameters(
                agentId: "A1",
                purpose: .sessionIO,
                sessionId: "s1",
                deviceKey: X25519KeyPair(),
                agentKey: agent.key.publicKey,
                deviceId: deviceId,
                deviceName: "Test iPhone"
            ),
            inner: socket,
            timing: timing,
            now: now
        )
        let log = EventLog()
        self.log = log
        let events = connection.events
        collector = Task {
            for await event in events { log.append(event) }
        }
        connection.start()
    }

    /// Runs the handshake. Returns the agent's channel, after it read the open
    /// request.
    private func handshake(
        timing: SecureConnectionTiming = SecureConnectionTiming(),
        now: @escaping @Sendable () -> ContinuousClock.Instant = { ContinuousClock.now }
    ) async throws -> SecureChannel {
        start(timing: timing, now: now)
        socket.emit(.opened)
        await waitUntil("handshake message 1") { socket.sentBinaries.count == 1 }
        let accepted = try agent.accept(
            message1: socket.sentBinaries[0],
            prologue: try SecureChannelWire.prologue(purpose: .sessionIO, agentId: "A1", sessionId: "s1")
        )
        socket.emit(.binary(accepted.message2))
        await waitUntil("the open request") { records.count == 1 }
        _ = try accepted.channel.open(records[0])
        return accepted.channel
    }

    /// The handshake and then the open result `ok`.
    private func open(
        timing: SecureConnectionTiming = SecureConnectionTiming(),
        now: @escaping @Sendable () -> ContinuousClock.Instant = { ContinuousClock.now }
    ) async throws -> SecureChannel {
        let channel = try await handshake(timing: timing, now: now)
        socket.emit(.binary(try channel.seal(Data(#"{"ok":true}"#.utf8))[0]))
        await waitUntil("the connection opens") { log.openedCount == 1 }
        return channel
    }

    /// Random bytes in blocks of 4096. A record body has 65,518 bytes, which
    /// is no multiple of the block, so two fragments in the wrong order show.
    private func randomBytes(_ count: Int) -> Data {
        var generator = SystemRandomNumberGenerator()
        let block = Data((0..<4096).map { _ in UInt8.random(in: .min ... .max, using: &generator) })
        var data = Data(capacity: count + block.count)
        while data.count < count { data.append(block) }
        return data.prefix(count)
    }

    func testTheConnectionRunsHandshakeOpenRequestAndOpenResultBeforeAnyMessage() async throws {
        start()
        socket.emit(.opened)
        await waitUntil("handshake message 1") { socket.sentBinaries.count == 1 }
        XCTAssertGreaterThanOrEqual(socket.sentBinaries[0].count, 96)

        let accepted = try agent.accept(
            message1: socket.sentBinaries[0],
            prologue: try SecureChannelWire.prologue(purpose: .sessionIO, agentId: "A1", sessionId: "s1")
        )
        let hello = try XCTUnwrap(JSONSerialization.jsonObject(with: accepted.hello) as? [String: String])
        XCTAssertEqual(hello, ["name": "Test iPhone", "platform": "ios"])
        let unopened = await connection.send(binary: Data("early".utf8))
        XCTAssertFalse(unopened, "nothing can be sent before the open result")

        socket.emit(.binary(accepted.message2))
        await waitUntil("the open request") { records.count == 1 }
        let request = try XCTUnwrap(accepted.channel.open(records[0]))
        XCTAssertEqual(
            try JSONSerialization.jsonObject(with: request) as? [String: String], ["device_id": deviceId]
        )
        XCTAssertEqual(log.openedCount, 0, "the owner sees the connection only after the open result")
        XCTAssertTrue(socket.sentTexts.isEmpty)

        socket.emit(.text("a text frame can only come from the relay"))
        socket.emit(.binary(try accepted.channel.seal(Data(#"{"ok":true}"#.utf8))[0]))
        await waitUntil("the connection opens") { log.openedCount == 1 }

        socket.emit(.binary(try accepted.channel.seal(Data("from the agent".utf8))[0]))
        await waitUntil("the message of the agent") { log.binaries == [Data("from the agent".utf8)] }
        let sent = await connection.send(binary: Data("from the device".utf8))
        XCTAssertTrue(sent)
        XCTAssertEqual(try accepted.channel.open(records[1]), Data("from the device".utf8))
        XCTAssertEqual(log.all.count, 2, "the relay's text frame reached nobody")
    }

    func testAnOpenResultWithTheNumberOneAsOkClosesWith4021() async throws {
        let channel = try await handshake()

        socket.emit(.binary(try channel.seal(Data(#"{"ok":1}"#.utf8))[0]))
        await waitUntil("the close", timeout: .seconds(5)) { log.closeCode != nil }

        XCTAssertEqual(log.closeCode, SecureChannelCloseCode.recordInvalid)
        XCTAssertEqual(socket.closeCalls.last?.code, SecureChannelCloseCode.recordInvalid)
        XCTAssertEqual(log.openedCount, 0)
    }

    func testARecordThatWasChangedClosesWith4021AndNothingAfterItCounts() async throws {
        let channel = try await open()
        var changed = try channel.seal(Data("output".utf8))[0]
        changed[changed.count - 1] ^= 1

        socket.emit(.binary(changed))
        await waitUntil("the close") { log.closeCode != nil }

        XCTAssertEqual(log.closeCode, SecureChannelCloseCode.recordInvalid)
        XCTAssertEqual(socket.closeCalls.last?.code, SecureChannelCloseCode.recordInvalid)
        socket.emit(.binary(try channel.seal(Data("later".utf8))[0]))
        try await Task.sleep(for: .milliseconds(50))
        XCTAssertTrue(log.binaries.isEmpty)
        let sent = await connection.send(binary: Data("x".utf8))
        XCTAssertFalse(sent)
    }

    func testAPeerThatNeverConfirmsIsClosedWith4027() async throws {
        var timing = SecureConnectionTiming()
        timing.confirmTimeout = .milliseconds(200)
        timing.confirmCheckInterval = .milliseconds(20)
        _ = try await open(timing: timing)

        await waitUntil("the 4027 close", timeout: .seconds(5)) { log.closeCode != nil }

        XCTAssertEqual(log.closeCode, SecureChannelCloseCode.timeout)
        XCTAssertEqual(socket.closeCalls.last?.code, SecureChannelCloseCode.timeout)
    }

    /// The device slept past the 90 s limit and no timer ran: the records
    /// that the relay held over the sleep have no effect, also when the first
    /// one is a ping that confirms everything.
    func testRecordsHeldOverASleepPastTheLimitHaveNoEffect() async throws {
        let clock = VirtualClock()
        var timing = SecureConnectionTiming()
        timing.confirmCheckInterval = .seconds(3600)
        timing.pingInterval = .seconds(3600)
        let channel = try await open(timing: timing, now: { clock.now })

        clock.advance(by: .seconds(91))
        socket.emit(.binary(try channel.ping()))
        socket.emit(.binary(try channel.seal(Data("held back by the relay".utf8))[0]))
        await waitUntil("the 4027 close", timeout: .seconds(5)) { log.closeCode != nil }

        XCTAssertEqual(log.closeCode, SecureChannelCloseCode.timeout)
        XCTAssertTrue(log.binaries.isEmpty)
    }

    /// The receiver rule: a ping at once when the records received since the
    /// last ping of this side reach ACK_STEP bytes, and none before that.
    func testAPingGoesOutAtOnceWhenAckStepBytesArrived() async throws {
        let channel = try await open()
        let half = randomBytes(100 * 1024)

        for record in try channel.seal(half) { socket.emit(.binary(record)) }
        await waitUntil("the first message") { log.binaries.count == 1 }
        try await Task.sleep(for: .milliseconds(100))
        XCTAssertEqual(records.count, 1, "under ACK_STEP the 30 s ping is enough")

        for record in try channel.seal(half) { socket.emit(.binary(record)) }
        await waitUntil("the ping") { records.count == 2 }

        XCTAssertNil(try channel.open(records[1]), "the record is a ping: it carries no message")
        // The step is reached with the fourth record of the agent (the open
        // result and three fragments); the fifth can arrive before the ping.
        XCTAssertGreaterThanOrEqual(channel.recordsAcked, 4, "it confirms the records up to the step")
        try await Task.sleep(for: .milliseconds(100))
        XCTAssertEqual(records.count, 2, "one ping for one step")
    }

    /// The sender rule: no record with a message while WINDOW bytes or more
    /// are unconfirmed, and a ping is never held back by the window.
    func testALongMessageWaitsAtTheWindowAndAPingStillGoesOut() async throws {
        let channel = try await open()
        let connection = try XCTUnwrap(self.connection)
        let message = randomBytes(1024 * 1024)
        let finished = EventLog()
        let sending = Task {
            if await connection.send(binary: message) { finished.append(.opened) }
        }
        defer { sending.cancel() }

        let window = SecureChannelWire.flowWindow
        await waitUntil("the window fills") { records.map(\.count).reduce(0, +) >= window }
        try await Task.sleep(for: .milliseconds(150))
        let held = records
        XCTAssertLessThan(held.map(\.count).reduce(0, +), window + SecureChannelWire.maxRecordLength)
        XCTAssertEqual(finished.openedCount, 0, "the send waits for a confirmation")

        // While the writer waits, the agent sends ACK_STEP bytes: the ping of
        // this side takes the next counter, between two fragments.
        var received = Data()
        for record in held.dropFirst() { received.append(try channel.open(record) ?? Data()) }
        for record in try channel.seal(randomBytes(SecureChannelWire.flowAckStep)) { socket.emit(.binary(record)) }
        await waitUntil("the ping of this side") { records.count == held.count + 1 }
        XCTAssertNil(try channel.open(records[held.count]))
        try await Task.sleep(for: .milliseconds(100))
        XCTAssertEqual(records.count, held.count + 1, "the window is still closed for the message")

        // The agent confirms what it received: the rest of the message goes out.
        socket.emit(.binary(try channel.ping()))
        var next = held.count + 1
        while received.count < message.count {
            await waitUntil("more records") { records.count > next || finished.openedCount == 1 }
            let now = records
            guard now.count > next else { break }
            for record in now[next...] { received.append(try channel.open(record) ?? Data()) }
            next = now.count
            socket.emit(.binary(try channel.ping()))
        }
        await waitUntil("the send completes") { finished.openedCount == 1 }
        XCTAssertTrue(received.suffix(message.count) == message, "the message arrived whole and in order")
        XCTAssertNil(log.closeCode)
    }

    /// 16 MiB to the agent over a link of 100 KiB/s, in simulated time (about
    /// 164 s, more than the 90 s limit). The agent confirms as the contract
    /// says, with a ping for each ACK_STEP bytes. At no time is more than
    /// WINDOW plus one record on the wire and not confirmed, and the 90 s
    /// rule, checked after each delivery, never closes the connection.
    func testA16MiBMessageOnASlowLinkStaysInsideTheWindowAndThe90SecondRule() async throws {
        let clock = VirtualClock()
        let channel = try await open(now: { clock.now })
        let connection = try XCTUnwrap(self.connection)
        let message = randomBytes(SecureChannelWire.maxMessageLength)
        let finished = EventLog()
        let sending = Task {
            if await connection.send(binary: message) { finished.append(.opened) }
        }
        defer { sending.cancel() }

        var next = 1
        var sentBytes = 0
        var confirmedBytes = 0
        var sinceAgentPing = 0
        var mostUnconfirmed = 0
        var received: Data?
        while received == nil {
            await waitUntil("more records") { records.count > next }
            let now = records
            // What is on the wire before the agent read any of it.
            let onWire = sentBytes + now[next...].map(\.count).reduce(0, +)
            mostUnconfirmed = max(mostUnconfirmed, onWire - confirmedBytes)
            for record in now[next...] {
                clock.advance(by: .seconds(Double(record.count) / 102_400))
                connection.enforceConfirmLimit()
                sentBytes += record.count
                sinceAgentPing += record.count
                if let complete = try channel.open(record) { received = complete }
                if sinceAgentPing >= SecureChannelWire.flowAckStep {
                    sinceAgentPing = 0
                    confirmedBytes = sentBytes
                    socket.emit(.binary(try channel.ping()))
                }
            }
            next = now.count
        }

        await waitUntil("the send completes") { finished.openedCount == 1 }
        XCTAssertTrue(received == message)
        XCTAssertLessThan(mostUnconfirmed, SecureChannelWire.flowWindow + SecureChannelWire.maxRecordLength)
        XCTAssertGreaterThan(clock.elapsed, .seconds(150))
        XCTAssertNil(log.closeCode)
    }

    /// 16 MiB from the agent, which keeps to the window. Only the pings of
    /// this side open its window again: the 30 s ping is far too slow here.
    func testA16MiBMessageArrivesBecauseThisSideConfirmsEachAckStep() async throws {
        let channel = try await open()
        let message = randomBytes(SecureChannelWire.maxMessageLength)
        var sealer = try channel.sealEach(message)
        var sizes: [Int] = []
        var read = 1

        while let record = try sealer.next() {
            sizes.append(record.count)
            socket.emit(.binary(record))
            // The agent's own sender rule. Its record 0 was the open result.
            await waitUntil("a confirmation from this side") {
                for ping in records.dropFirst(read) {
                    XCTAssertNil(try? channel.open(ping))
                    read += 1
                }
                let confirmed = max(0, Int(channel.recordsAcked) - 1)
                return sizes.dropFirst(confirmed).reduce(0, +) < SecureChannelWire.flowWindow
            }
        }

        await waitUntil("the message") { log.binaries.count == 1 }
        XCTAssertTrue(log.binaries.first == message)
        XCTAssertNil(log.closeCode)
    }
}
