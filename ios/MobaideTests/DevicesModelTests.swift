import XCTest
@testable import Mobaide

@MainActor
final class DevicesModelTests: XCTestCase {
    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    private func makeModel() -> DevicesModel {
        let harness = AgentHarness()
        return DevicesModel(
            deviceRepository: harness.deviceRepository,
            deviceIdentityStore: harness.deviceIdentityStore
        )
    }

    func testRevokeRemovesRowOptimisticallyThenPersists() async {
        let model = makeModel()
        StubURLProtocol.enqueue(status: 200, body: #"[{"device_id":"d1","created_at":"t"},{"device_id":"d2","created_at":"t"}]"#)
        await model.refresh()

        StubURLProtocol.enqueue(status: 204, body: "")
        model.confirmRevoke(model.devices[0])
        XCTAssertEqual(model.devices.map(\.device_id), ["d2"])  // removed immediately

        await waitUntil { StubURLProtocol.requests.count >= 2 }
        XCTAssertEqual(model.devices.map(\.device_id), ["d2"])
        XCTAssertNil(model.message)
    }

    func testRevokeRollsBackOnFailure() async {
        let model = makeModel()
        StubURLProtocol.enqueue(status: 200, body: #"[{"device_id":"d1","created_at":"t"}]"#)
        await model.refresh()

        StubURLProtocol.enqueue(status: 500, body: "boom")
        model.confirmRevoke(model.devices[0])
        XCTAssertTrue(model.devices.isEmpty)  // optimistic removal

        await waitUntil { model.message != nil }
        XCTAssertEqual(model.devices.map(\.device_id), ["d1"])  // rolled back
        XCTAssertNotNil(model.message)
    }

    func testConcurrentRevokeReinsertsOnlyTheFailedRow() async {
        let model = makeModel()
        StubURLProtocol.enqueue(status: 200, body: #"[{"device_id":"d1","created_at":"t"},{"device_id":"d2","created_at":"t"}]"#)
        await model.refresh()
        // FIFO stubs: the first revoke to fire fails, the second succeeds. A
        // whole-snapshot rollback would resurrect the successfully-revoked row,
        // leaving 2 devices; reinserting only the failed row leaves exactly 1.
        StubURLProtocol.enqueue(status: 500, body: "boom")
        StubURLProtocol.enqueue(status: 204, body: "")
        let d1 = model.devices[0]
        let d2 = model.devices[1]
        model.confirmRevoke(d1)  // removes d1 optimistically
        model.confirmRevoke(d2)  // removes d2 optimistically
        XCTAssertTrue(model.devices.isEmpty)  // both removed optimistically
        await waitUntil { StubURLProtocol.requests.count >= 2 && model.message != nil }
        XCTAssertEqual(model.devices.count, 1)
    }

    /// A computer that this device has no pinned key for gets no remove
    /// order. The report must say so and must not read as "removed everywhere".
    func testAComputerWithoutAPinShowsAsNotRemovedInAPartialReport() async {
        let harness = AgentHarness()
        let agents = [
            AgentSummaryResponse(
                agent_id: "A1", name: "Desk", online: true, created_at: "t", last_seen_at: nil, agent_protocol_version: 8
            ),
            AgentSummaryResponse(
                agent_id: "A2", name: "Old", online: true, created_at: "t", last_seen_at: nil, agent_protocol_version: 7
            ),
        ]
        let model = DevicesModel(
            deviceRepository: harness.deviceRepository,
            deviceIdentityStore: harness.deviceIdentityStore,
            agentList: { agents },
            pinnedAgentIds: { [] }
        )
        StubURLProtocol.enqueue(status: 200, body: #"[{"device_id":"d1","created_at":"t"}]"#)
        await model.refresh()

        StubURLProtocol.enqueue(status: 204, body: "")
        model.confirmRevoke(model.devices[0])
        await waitUntil { model.removalReport != nil }

        XCTAssertEqual(
            model.removalReport?.computers,
            [DevicesModel.ComputerRemoval(agentId: "A1", name: "Desk", status: .notPinned)],
            "a computer that cannot use the secure channel has no device list to remove from"
        )
        XCTAssertEqual(model.removalReport?.allRemoved, false)
    }

    /// An entry that grows too old leaves the section at its own time, also
    /// when the queue and the agent list send no change.
    func testAWaitingOrderLeavesWhenItGrowsTooOld() async {
        let harness = AgentHarness()
        let clock = AdvancingClock(start: Date(timeIntervalSince1970: 1_700_000_000))
        let start = clock.now
        let entries = [
            queuedOrder("r-old", createdAt: start.addingTimeInterval(-SecureOrderQueue.maxAge + 10)),
            queuedOrder("r-new", createdAt: start),
        ]
        let model = DevicesModel(
            deviceRepository: harness.deviceRepository,
            deviceIdentityStore: harness.deviceIdentityStore,
            // As the queue reads them: no entry older than the limit.
            queuedOrders: { entries.filter { $0.created_at >= clock.now.addingTimeInterval(-SecureOrderQueue.maxAge) } },
            now: { clock.now },
            sleeper: clock
        )
        model.loadWaitingOrders()
        let atStart = model.waitingOrders.map(\.id)

        await model.expireWaitingOrders()

        XCTAssertEqual(atStart, ["r-old", "r-new"])
        // The second wait is for "r-new": "r-old" left at the end of the first one.
        XCTAssertEqual(clock.durations, [.seconds(11), .seconds(SecureOrderQueue.maxAge - 10)])
        XCTAssertTrue(model.waitingOrders.isEmpty)
    }

    private func queuedOrder(_ requestId: String, createdAt: Date) -> SecureQueuedOrder {
        SecureQueuedOrder(
            agent_id: "A1",
            path: SecureDeviceOrders.removePath,
            body: Data("{}".utf8),
            request_id: requestId,
            created_at: createdAt
        )
    }
}

/// A sleeper whose sleep moves its clock on by the time asked, so a loop that
/// waits for a time on that clock runs at once. It stops a loop after five sleeps.
private final class AdvancingClock: Sleeper, @unchecked Sendable {
    private let lock = NSLock()
    private var current: Date
    private var recorded: [Duration] = []

    init(start: Date) {
        current = start
    }

    var now: Date { lock.withLock { current } }
    var durations: [Duration] { lock.withLock { recorded } }

    func sleep(for duration: Duration) async throws {
        try Task.checkCancellation()
        let (seconds, attoseconds) = duration.components
        let stop: Bool = lock.withLock {
            guard recorded.count < 5 else { return true }
            recorded.append(duration)
            current = current.addingTimeInterval(Double(seconds) + Double(attoseconds) / 1e18)
            return false
        }
        if stop { throw CancellationError() }
    }
}
