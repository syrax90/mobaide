import XCTest
@testable import Mobaide

/// `TerminalSessionModel` template save/load results reach the user as a
/// toast (Android/web parity): a saved template is confirmed, a failed save or
/// load names the error, and a load cancelled by closing the picker stays silent.
@MainActor
final class TerminalSessionModelTemplatesTests: XCTestCase {

    private struct NoTokenProvider: UserTokenProviding {
        func userToken() async -> String? { nil }
    }

    private static let templateJSON = """
    {"template_id":"t1","name":"Deploy","body":"make deploy","is_favorite":false,\
    "last_used_at":null,"created_at":"2026-12-01T00:00:00Z","updated_at":"2026-12-01T00:00:00Z","version":1}
    """

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    private func makeModel(signedIn: Bool = true) -> TerminalSessionModel {
        TerminalTestSupport.model(
            centralAPI: TerminalTestSupport.stubbedCentralAPI(),
            userTokenProvider: signedIn ? StubUserTokenProvider() : NoTokenProvider()
        )
    }

    private func waitForMessage(_ model: TerminalSessionModel) async -> ToastMessage? {
        let deadline = ContinuousClock.now.advanced(by: .seconds(2))
        while ContinuousClock.now < deadline {
            if let message = model.terminalMessage { return message }
            try? await Task.sleep(for: .milliseconds(2))
        }
        return model.terminalMessage
    }

    // MARK: - saveInputAsTemplate

    func testSaveConfirmsWithTrimmedName() async {
        StubURLProtocol.enqueue(status: 201, body: Self.templateJSON)
        let model = makeModel()
        model.inputText = "make deploy"

        model.saveInputAsTemplate(name: "  Deploy  ")

        let message = await waitForMessage(model)
        XCTAssertEqual(message?.text, "Saved template \"Deploy\"")
        XCTAssertEqual(message?.tone, .ok)
        XCTAssertEqual(StubURLProtocol.requests.first?.httpMethod, "POST")
        XCTAssertEqual(StubURLProtocol.requests.first?.url?.path, "/api/templates")
    }

    func testSaveFailureShowsServerError() async {
        StubURLProtocol.enqueue(status: 500, body: #"{"detail":"boom"}"#)
        let model = makeModel()
        model.inputText = "make deploy"

        model.saveInputAsTemplate(name: "Deploy")

        let message = await waitForMessage(model)
        XCTAssertEqual(message?.text, #"Failed to save template: {"detail":"boom"}"#)
        XCTAssertEqual(message?.tone, .danger)
    }

    func testSaveWithoutTokenSaysNotSignedInAndSendsNothing() async {
        let model = makeModel(signedIn: false)
        model.inputText = "make deploy"

        model.saveInputAsTemplate(name: "Deploy")

        let message = await waitForMessage(model)
        XCTAssertEqual(message?.text, "Failed to save template: not signed in")
        XCTAssertEqual(message?.tone, .danger)
        XCTAssertTrue(StubURLProtocol.requests.isEmpty)
    }

    // MARK: - loadTemplates

    func testLoadSuccessReturnsTemplatesWithoutToast() async {
        StubURLProtocol.enqueue(status: 200, body: "[\(Self.templateJSON)]")
        let model = makeModel()

        let templates = await model.loadTemplates()

        XCTAssertEqual(templates.map(\.template_id), ["t1"])
        XCTAssertNil(model.terminalMessage)
    }

    func testLoadFailureReturnsEmptyAndShowsError() async {
        StubURLProtocol.enqueue(status: 503, body: "")
        let model = makeModel()

        let templates = await model.loadTemplates()

        XCTAssertTrue(templates.isEmpty)
        XCTAssertEqual(model.terminalMessage?.text, "Failed to load templates: HTTP 503")
        XCTAssertEqual(model.terminalMessage?.tone, .danger)
    }

    func testLoadWithoutTokenSaysNotSignedIn() async {
        let model = makeModel(signedIn: false)

        let templates = await model.loadTemplates()

        XCTAssertTrue(templates.isEmpty)
        XCTAssertEqual(model.terminalMessage?.text, "Failed to load templates: not signed in")
        XCTAssertTrue(StubURLProtocol.requests.isEmpty)
    }

    func testLoadCancelledByClosingThePickerStaysSilent() async {
        StubURLProtocol.hold = { _ in true }
        let model = makeModel()

        let load = Task { await model.loadTemplates() }
        let deadline = ContinuousClock.now.advanced(by: .seconds(2))
        while StubURLProtocol.requests.isEmpty, ContinuousClock.now < deadline {
            try? await Task.sleep(for: .milliseconds(2))
        }
        XCTAssertEqual(StubURLProtocol.requests.count, 1, "the load must be in flight before the cancel")
        load.cancel()
        let templates = await load.value
        StubURLProtocol.releaseHeld()

        XCTAssertTrue(templates.isEmpty)
        XCTAssertNil(model.terminalMessage, "closing the picker mid-load is not a failure")
    }
}
