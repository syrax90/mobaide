import XCTest
@testable import Mobaide

/// The notification service extension rebuilds the text of an attention push
/// from the names that the app cached for the account. With no entry it
/// changes nothing: the push keeps the text of the relay.
final class NotificationNameCacheTests: XCTestCase {
    private var folder: URL!
    private let sessions: [String: NotificationNameCache.Session] = [
        "s1": .init(
            agent_id: "A1", title: "Fix the bug", workspace_name: "mobaide",
            kind_label: "Codex session", updated_at: 0
        ),
    ]

    override func setUp() {
        super.setUp()
        folder = FileManager.default.temporaryDirectory
            .appendingPathComponent("NotificationCache-\(UUID().uuidString)", isDirectory: true)
    }

    override func tearDown() {
        try? FileManager.default.removeItem(at: folder)
        super.tearDown()
    }

    private func cache(agents: [String: String]) throws {
        try NotificationNameCacheFiles(folder: folder)
            .write(NotificationNameCache(agents: agents, sessions: sessions), userId: "u1", onlyIf: { true })
    }

    private func push(_ changes: [String: String] = [:]) -> [AnyHashable: Any] {
        var payload: [AnyHashable: Any] = ["session_id": "s1", "agent_id": "A1", "reason": "awaiting_permission"]
        for (key, value) in changes { payload[key] = value }
        return payload
    }

    func testAPushOfACachedSessionGetsItsNamesAndTheComputerOnlyWhenTheAccountHasMore() throws {
        let expected = try XCTUnwrap(
            AttentionText.content(reason: "awaiting_permission", label: "Fix the bug", toolKind: "execute")
        )
        try cache(agents: ["A1": "Studio Mac", "A2": "Laptop"])
        let withTwoComputers = NotificationNameCache.alert(for: push(["request_tool_kind": "execute"]), folder: folder)
        try cache(agents: ["A1": "Studio Mac"])
        let withOneComputer = NotificationNameCache.alert(for: push(["request_tool_kind": "execute"]), folder: folder)

        XCTAssertEqual(
            withTwoComputers,
            NotificationNameCache.Alert(title: expected.title, subtitle: "Studio Mac", body: expected.body)
        )
        XCTAssertEqual(
            withOneComputer,
            NotificationNameCache.Alert(title: expected.title, subtitle: nil, body: expected.body)
        )
    }

    func testAPushWithNoEntryOrFromAnOlderRelayKeepsTheTextOfTheRelay() throws {
        try cache(agents: ["A1": "Studio Mac", "A2": "Laptop"])
        let unchanged: [(String, [AnyHashable: Any])] = [
            ("no reason, as from an older relay", ["session_id": "s1", "agent_id": "A1"]),
            ("a reason that this build does not know", push(["reason": "a_newer_reason"])),
            ("a session that the app never saw", push(["session_id": "s9"])),
            ("the session of another computer", push(["agent_id": "A2"])),
            ("an agent ID that is not a name", push(["agent_id": "../u1"])),
        ]

        for (name, payload) in unchanged {
            XCTAssertNil(NotificationNameCache.alert(for: payload, folder: folder), name)
        }
    }
}
