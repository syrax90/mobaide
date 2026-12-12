import XCTest
@testable import Mobaide

@MainActor
final class SessionsPanelFoldsTests: XCTestCase {
    func testFoldsPersistNewestLastCappedAndExpandOnlyWhatIsFolded() {
        let defaults = UserDefaults(suiteName: "folds-\(UUID().uuidString)")!
        // A stored value that is not all strings keeps only its strings.
        defaults.set(["a1", 7, "a1/w:web"], forKey: PreferencesStore.keySessionsPanelCollapsed)
        let preferences = PreferencesStore(defaults: defaults)
        let folds = SessionsPanelFolds(preferences: preferences)
        XCTAssertEqual(folds.collapsed, ["a1", "a1/w:web"])

        folds.toggle("a1")
        for index in 0..<SessionsPanelFolds.maxCollapsed {
            folds.toggle("k\(index)")
        }
        XCTAssertEqual(folds.collapsed.count, SessionsPanelFolds.maxCollapsed, "the oldest fold drops off")
        XCTAssertFalse(folds.isCollapsed("a1/w:web"))

        folds.expand(["k0", "not-folded"])

        XCTAssertEqual(
            SessionsPanelFolds(preferences: preferences).collapsed,
            (1..<SessionsPanelFolds.maxCollapsed).map { "k\($0)" }
        )
    }
}
