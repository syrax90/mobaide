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
}
