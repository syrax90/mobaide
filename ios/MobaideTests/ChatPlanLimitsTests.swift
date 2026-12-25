import XCTest
@testable import Mobaide

/// The top bar warns about the fullest plan limit that is close and has not
/// reset yet.
final class ChatPlanLimitsTests: XCTestCase {
    private let meters = [
        ChatPlanMeter(
            label: "5-hour limit", percent: 97, windowMinutes: 300, level: .danger,
            resetsAt: "2026-11-07T12:00:00+00:00"
        ),
        ChatPlanMeter(
            label: "Weekly limit", percent: 85, windowMinutes: 10080, level: .warning,
            resetsAt: "2026-11-07T13:00:00+00:00"
        ),
        ChatPlanMeter(label: "Opus weekly", percent: 12, windowMinutes: 10080, level: .ok, resetsAt: nil),
    ]

    private func current(at iso: String) throws -> [ChatPlanMeter] {
        ChatPlanLimits.current(meters, now: try XCTUnwrap(ChatDates.parse(iso)))
    }

    func testALimitPastItsResetIsGoneAndTheNextFullestTakesTheWarning() throws {
        let before = try current(at: "2026-11-07T11:59:59+00:00")
        XCTAssertEqual(before, meters)
        XCTAssertEqual(ChatPlanLimits.alert(before)?.label, "5-hour limit")
        XCTAssertEqual(ChatPlanLimits.alert(before.reversed())?.label, "5-hour limit")

        XCTAssertEqual(ChatPlanLimits.alert(try current(at: "2026-11-07T12:00:00+00:00"))?.label, "Weekly limit")

        let after = try current(at: "2026-11-07T14:00:00+00:00")
        XCTAssertEqual(after.map(\.label), ["Opus weekly"])
        XCTAssertNil(ChatPlanLimits.alert(after))
    }
}
