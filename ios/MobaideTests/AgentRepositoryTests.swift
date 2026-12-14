import XCTest
@testable import Mobaide

@MainActor
final class AgentRepositoryTests: XCTestCase {
    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    private func makeRepo() -> AgentRepository {
        AgentHarness().agentRepository
    }

    private func agentsJSON(id: String, online: Bool) -> String {
        #"[{"agent_id":"\#(id)","name":"Agent","online":\#(online),"created_at":"t"}]"#
    }

    func testRefreshReplacesCache() async throws {
        let repo = makeRepo()
        StubURLProtocol.enqueue(status: 200, body: agentsJSON(id: "a1", online: true))
        try await repo.refreshAgents()
        XCTAssertEqual(repo.currentAgents.map(\.agent_id), ["a1"])
        XCTAssertEqual(repo.currentAgents.first?.online, true)
    }

    func testUpdateAgentOnlinePatchesInPlace() async throws {
        let repo = makeRepo()
        StubURLProtocol.enqueue(status: 200, body: agentsJSON(id: "a1", online: false))
        try await repo.refreshAgents()
        await repo.updateAgentOnline(agentId: "a1", online: true, protocolVersion: nil)
        XCTAssertEqual(repo.currentAgents.first?.online, true)
    }

    func testUpdateAgentOnlinePatchesProtocolVersionAndKeepsItWhenTheEventHasNone() async throws {
        // A just-paired computer is fetched before its tunnel connects, so its
        // row has no version and the list asked to update Mobaide until a
        // manual refresh. The online event's version must land in the cache.
        let repo = makeRepo()
        StubURLProtocol.enqueue(status: 200, body: agentsJSON(id: "a1", online: false))
        try await repo.refreshAgents()

        await repo.updateAgentOnline(agentId: "a1", online: true, protocolVersion: 8)
        XCTAssertEqual(repo.currentAgents.first?.online, true)
        XCTAssertEqual(repo.currentAgents.first?.agent_protocol_version, 8)

        await repo.updateAgentOnline(agentId: "a1", online: false, protocolVersion: nil)
        XCTAssertEqual(repo.currentAgents.first?.online, false)
        XCTAssertEqual(repo.currentAgents.first?.agent_protocol_version, 8)
    }

    func testUpdateAgentOnlineKeepsTheCapabilityFlags() async throws {
        // A status event must not reset the flags: a reset to false would stop
        // the device orders to an updated computer.
        let repo = makeRepo()
        StubURLProtocol.enqueue(
            status: 200,
            body: #"[{"agent_id":"a1","name":"Agent","online":false,"created_at":"t","supports_uninstall":true,"supports_device_orders":true}]"#
        )
        try await repo.refreshAgents()

        await repo.updateAgentOnline(agentId: "a1", online: true, protocolVersion: 8)

        XCTAssertEqual(repo.currentAgents.first?.online, true)
        XCTAssertEqual(repo.currentAgents.first?.supports_uninstall, true)
        XCTAssertEqual(repo.currentAgents.first?.supports_device_orders, true)
    }

    func testCreateRefreshesAfter() async throws {
        let repo = makeRepo()
        StubURLProtocol.enqueue(status: 200, body: #"{"agent_id":"a1","name":"A","token":"tok"}"#)
        StubURLProtocol.enqueue(status: 200, body: agentsJSON(id: "a1", online: false))
        let created = try await repo.createAgent(name: "A")
        XCTAssertEqual(created.token, "tok")
        XCTAssertEqual(repo.currentAgents.map(\.agent_id), ["a1"])
        XCTAssertEqual(StubURLProtocol.requests.count, 2)
    }

    func testReregisterDoesNotRefresh() async throws {
        let repo = makeRepo()
        StubURLProtocol.enqueue(status: 200, body: #"{"agent_id":"a1","token":"tok2"}"#)
        let response = try await repo.reregisterAgent(agentId: "a1")
        XCTAssertEqual(response.token, "tok2")
        XCTAssertEqual(StubURLProtocol.requests.count, 1)
    }

    func testClaimRefreshesAfter() async throws {
        let repo = makeRepo()
        StubURLProtocol.enqueue(status: 200, body: #"{"agent_id":"a1","agent_friendly_name":"A","ws_delivered":true}"#)
        StubURLProtocol.enqueue(status: 200, body: agentsJSON(id: "a1", online: true))
        let response = try await repo.claimAgentByPairing(
            request: PairingClaimRequest(nonce: "n", trust_key_fp: "f", mobile_device_id: "d")
        )
        XCTAssertEqual(response.agent_id, "a1")
        XCTAssertEqual(repo.currentAgents.first?.online, true)
    }

    func testCreateReturnsTokenEvenWhenRefreshFails() async throws {
        let repo = makeRepo()
        StubURLProtocol.enqueue(status: 200, body: #"{"agent_id":"a1","name":"A","token":"tok"}"#)  // create ok
        StubURLProtocol.enqueue(status: 500, body: "boom")                                            // refresh fails
        let created = try await repo.createAgent(name: "A")
        XCTAssertEqual(created.token, "tok")  // one-time token preserved despite refresh failure
    }

    func testDeleteRemovesRowLocallyEvenWhenRefreshFails() async throws {
        let repo = makeRepo()
        StubURLProtocol.enqueue(status: 200, body: agentsJSON(id: "a1", online: true))
        try await repo.refreshAgents()
        XCTAssertEqual(repo.currentAgents.count, 1)

        StubURLProtocol.enqueue(status: 204, body: "")     // DELETE ok
        StubURLProtocol.enqueue(status: 500, body: "boom")  // best-effort refresh fails
        try await repo.deleteAgent(agentId: "a1")
        XCTAssertTrue(repo.currentAgents.isEmpty)  // removed locally, no stale tappable row
    }

    func testRefreshDropsResponseWhenAccountSwitchesMidFlight() async throws {
        let session = SessionHarness(userLoggedIn: true)
        let repo = AgentHarness(session: session).agentRepository
        let identity = session.userIdentityStore
        StubURLProtocol.enqueue(status: 200, body: agentsJSON(id: "a1", online: true))
        StubURLProtocol.onRequest = { _ in
            identity.saveUserSession(
                accessToken: "user-token-2",
                email: "other@example.com",
                userId: "u2",
                role: "user"
            )
        }

        try await repo.refreshAgents()

        XCTAssertTrue(
            repo.currentAgents.isEmpty,
            "a list landing after an account switch must not show the previous account's agents"
        )
    }

    func testRefreshAppliesResponseWhenTokenRotatesForSameUserMidFlight() async throws {
        let session = SessionHarness(userLoggedIn: true)
        let repo = AgentHarness(session: session).agentRepository
        let identity = session.userIdentityStore
        StubURLProtocol.enqueue(status: 200, body: agentsJSON(id: "a1", online: true))
        StubURLProtocol.onRequest = { _ in
            identity.saveUserSession(
                accessToken: "rotated-token",
                email: "user@example.com",
                userId: "u1",
                role: "user"
            )
        }

        try await repo.refreshAgents()

        XCTAssertEqual(repo.currentAgents.map(\.agent_id), ["a1"], "the guard keys on user id, not on the token")
    }

    private func listRead(_ repo: AgentRepository) async -> Bool? {
        for await read in repo.listReads() {
            return read
        }
        return nil
    }

    /// The strict-mode hints are known after the first answer of the agent
    /// list: an empty list and an error are answers too. Sign-out starts over.
    func testAnEmptyListAndAnErrorAreListReadsAndClearStartsOver() async throws {
        let repo = makeRepo()
        let beforeAnyRead = await listRead(repo)

        StubURLProtocol.enqueue(status: 200, body: "[]")
        try await repo.refreshAgents()
        let afterAnEmptyList = await listRead(repo)
        await repo.clear()
        let afterClear = await listRead(repo)
        StubURLProtocol.enqueue(status: 500, body: "boom")
        _ = try? await repo.refreshAgents()
        let afterAnError = await listRead(repo)

        XCTAssertEqual(beforeAnyRead, false)
        XCTAssertEqual(afterAnEmptyList, true)
        XCTAssertEqual(afterClear, false)
        XCTAssertEqual(afterAnError, true)
    }

    /// A read that was cancelled answered nothing: the hints stay unknown.
    func testACancelledReadIsNoListRead() async throws {
        let repo = makeRepo()
        StubURLProtocol.hold = { _ in true }
        let read = Task { try await repo.refreshAgents() }
        await waitUntil { !StubURLProtocol.requests.isEmpty }
        XCTAssertEqual(StubURLProtocol.requests.count, 1)

        read.cancel()
        _ = try? await read.value

        let state = await listRead(repo)
        XCTAssertEqual(state, false)
    }

    // MARK: - Agent order

    private func orderedAgentsJSON(_ ids: [String], offline: Set<String> = []) -> String {
        let items = ids.map { #"{"agent_id":"\#($0)","name":"\#($0)","online":\#(!offline.contains($0)),"created_at":"t"}"# }
        return "[\(items.joined(separator: ","))]"
    }

    private func sentOrders() -> [[String]] {
        zip(StubURLProtocol.requests, StubURLProtocol.bodies).compactMap { request, body in
            guard request.httpMethod == "PUT" else { return nil }
            return (try? JSONDecoder().decode(AgentOrderRequest.self, from: body))?.agent_ids
        }
    }

    func testReorderShowsTheNewOrderAtOnceThenTakesTheServersAnswer() async throws {
        let repo = makeRepo()
        StubURLProtocol.enqueue(status: 200, body: orderedAgentsJSON(["a", "b", "c"]))
        try await repo.refreshAgents()
        StubURLProtocol.hold = { $0.httpMethod == "PUT" }
        StubURLProtocol.enqueue(status: 200, body: orderedAgentsJSON(["c", "a", "b"], offline: ["b"]))

        let save = Task { try await repo.reorderAgents(["c", "a", "b"]) }
        await waitUntil { StubURLProtocol.requests.count == 2 }
        XCTAssertEqual(repo.currentAgents.map(\.agent_id), ["c", "a", "b"])
        XCTAssertEqual(StubURLProtocol.requests.last?.url?.path, "/api/agents/order")
        XCTAssertEqual(sentOrders(), [["c", "a", "b"]])

        StubURLProtocol.releaseHeld()
        try await save.value
        XCTAssertEqual(repo.currentAgents.map(\.online), [true, true, false])
    }

    func testAReorderReplacedWhileQueuedIsNeverSentAndALateAnswerDoesNotLand() async throws {
        let repo = makeRepo()
        StubURLProtocol.enqueue(status: 200, body: orderedAgentsJSON(["a", "b", "c"]))
        try await repo.refreshAgents()
        StubURLProtocol.hold = { $0.httpMethod == "PUT" }
        StubURLProtocol.enqueue(status: 200, body: orderedAgentsJSON(["b", "a", "c"]))
        StubURLProtocol.enqueue(status: 200, body: orderedAgentsJSON(["a", "c", "b"]))

        let first = Task { try await repo.reorderAgents(["b", "a", "c"]) }
        await waitUntil { StubURLProtocol.requests.count == 2 }
        let second = Task { try await repo.reorderAgents(["c", "b", "a"]) }
        await waitUntil { repo.currentAgents.map(\.agent_id) == ["c", "b", "a"] }
        let third = Task { try await repo.reorderAgents(["a", "c", "b"]) }
        await waitUntil { repo.currentAgents.map(\.agent_id) == ["a", "c", "b"] }
        StubURLProtocol.hold = nil
        StubURLProtocol.releaseHeld()
        try await first.value
        try await second.value
        try await third.value

        XCTAssertEqual(sentOrders(), [["b", "a", "c"], ["a", "c", "b"]], "the middle drop was replaced while it waited")
        XCTAssertEqual(repo.currentAgents.map(\.agent_id), ["a", "c", "b"])
    }

    func testAFailedReorderReloadsTheListAndThrows() async throws {
        let repo = makeRepo()
        StubURLProtocol.enqueue(status: 200, body: orderedAgentsJSON(["a", "b", "c"]))
        try await repo.refreshAgents()
        StubURLProtocol.enqueue(status: 422, body: #"{"detail":"duplicate agent id"}"#)
        StubURLProtocol.enqueue(status: 200, body: orderedAgentsJSON(["a", "b", "c"]))

        do {
            try await repo.reorderAgents(["c", "b", "a"])
            XCTFail("expected the save to throw")
        } catch {}

        XCTAssertEqual(repo.currentAgents.map(\.agent_id), ["a", "b", "c"])
        XCTAssertEqual(StubURLProtocol.requests.map(\.httpMethod), ["GET", "PUT", "GET"])
    }

    func testAFailedReorderThatALaterDropReplacedNeitherReloadsNorThrows() async throws {
        let repo = makeRepo()
        StubURLProtocol.enqueue(status: 200, body: orderedAgentsJSON(["a", "b", "c"]))
        try await repo.refreshAgents()
        StubURLProtocol.hold = { $0.httpMethod == "PUT" }
        StubURLProtocol.enqueue(status: 422, body: #"{"detail":"duplicate agent id"}"#)
        StubURLProtocol.enqueue(status: 200, body: orderedAgentsJSON(["c", "b", "a"]))

        let first = Task { try await repo.reorderAgents(["b", "a", "c"]) }
        await waitUntil { StubURLProtocol.requests.count == 2 }
        let second = Task { try await repo.reorderAgents(["c", "b", "a"]) }
        await waitUntil { repo.currentAgents.map(\.agent_id) == ["c", "b", "a"] }
        StubURLProtocol.hold = nil
        StubURLProtocol.releaseHeld()
        let firstResult = await first.result
        try await second.value

        if case .failure(let error) = firstResult { XCTFail("a replaced save must not throw: \(error)") }
        XCTAssertEqual(sentOrders(), [["b", "a", "c"], ["c", "b", "a"]])
        XCTAssertEqual(StubURLProtocol.requests.map(\.httpMethod), ["GET", "PUT", "PUT"], "no reload for a replaced save")
        XCTAssertEqual(repo.currentAgents.map(\.agent_id), ["c", "b", "a"])
    }

    func testAReorderQueuedUnderAnAccountThatThenSignedOutIsNeverSent() async throws {
        let session = SessionHarness(userLoggedIn: true)
        let repo = AgentHarness(session: session).agentRepository
        StubURLProtocol.enqueue(status: 200, body: orderedAgentsJSON(["a", "b", "c"]))
        try await repo.refreshAgents()
        StubURLProtocol.hold = { $0.httpMethod == "PUT" }
        StubURLProtocol.enqueue(status: 200, body: orderedAgentsJSON(["b", "a", "c"]))
        StubURLProtocol.enqueue(status: 200, body: orderedAgentsJSON(["c", "b", "a"]))

        let first = Task { try await repo.reorderAgents(["b", "a", "c"]) }
        await waitUntil { StubURLProtocol.requests.count == 2 }
        let second = Task { try await repo.reorderAgents(["c", "b", "a"]) }
        await waitUntil { repo.currentAgents.map(\.agent_id) == ["c", "b", "a"] }
        // Another account signs in while the first save is out.
        session.userIdentityStore.saveUserSession(
            accessToken: "other-token",
            email: "other@example.com",
            userId: "u2",
            role: "user"
        )
        StubURLProtocol.hold = nil
        StubURLProtocol.releaseHeld()
        try await first.value
        try await second.value

        XCTAssertEqual(sentOrders(), [["b", "a", "c"]])
    }

    func testAnOrderFromTheServerIsSkippedWhileASaveIsOutAndAppliedOnceItSettles() async throws {
        let repo = makeRepo()
        StubURLProtocol.enqueue(status: 200, body: orderedAgentsJSON(["a", "b", "c"]))
        try await repo.refreshAgents()
        StubURLProtocol.hold = { $0.httpMethod == "PUT" }
        StubURLProtocol.enqueue(status: 200, body: orderedAgentsJSON(["c", "a", "b"]))

        let save = Task { try await repo.reorderAgents(["c", "a", "b"]) }
        await waitUntil { StubURLProtocol.requests.count == 2 }
        // The echo of an earlier save lands while this one is out.
        await repo.applyAgentOrder(["b", "c", "a"])
        XCTAssertEqual(repo.currentAgents.map(\.agent_id), ["c", "a", "b"])

        StubURLProtocol.releaseHeld()
        try await save.value
        XCTAssertEqual(repo.currentAgents.map(\.agent_id), ["c", "a", "b"])

        // Another device's order, with nothing saving here.
        await repo.applyAgentOrder(["b", "c", "a"])
        XCTAssertEqual(repo.currentAgents.map(\.agent_id), ["b", "c", "a"])
    }

    func testAFailedReorderWhileOfflinePutsTheLastSavedOrderBackAndThrows() async throws {
        let repo = makeRepo()
        StubURLProtocol.enqueue(status: 200, body: orderedAgentsJSON(["a", "b", "c"]))
        try await repo.refreshAgents()
        // The relay is out of reach: the save fails, and so does the reload.
        StubURLProtocol.enqueue(status: 503, body: #"{"detail":"relay unreachable"}"#)
        StubURLProtocol.enqueue(status: 503, body: #"{"detail":"relay unreachable"}"#)

        do {
            try await repo.reorderAgents(["c", "a", "b"])
            XCTFail("expected the save to throw")
        } catch {}

        XCTAssertEqual(repo.currentAgents.map(\.agent_id), ["a", "b", "c"])
        XCTAssertEqual(StubURLProtocol.requests.map(\.httpMethod), ["GET", "PUT", "GET"])
    }

    func testApplyAgentOrderPutsAgentsItDoesNotNameLastInTheirOldOrder() async throws {
        let repo = makeRepo()
        StubURLProtocol.enqueue(status: 200, body: orderedAgentsJSON(["a", "b", "c", "d"]))
        try await repo.refreshAgents()

        // Another device saved an order before `b` and `d` were paired here.
        await repo.applyAgentOrder(["c", "gone", "a"])

        XCTAssertEqual(repo.currentAgents.map(\.agent_id), ["c", "a", "b", "d"])
    }
}
