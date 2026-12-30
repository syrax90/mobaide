import XCTest
@testable import Mobaide

@MainActor
final class ResetPasswordModelTests: XCTestCase {
    private var harness: RepositoryHarness!
    private var sleeper: RecordingSleeper!

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
        harness = RepositoryHarness()
        sleeper = RecordingSleeper()
    }

    private func makeModel() -> ResetPasswordModel {
        ResetPasswordModel(
            email: "user@example.com",
            authRepository: harness.repository,
            sleeper: sleeper
        )
    }

    private func fillValidForm(_ model: ResetPasswordModel) {
        model.code = "123456"
        model.newPassword = "new-password-1"
        model.confirmPassword = "new-password-1"
    }

    func testSuccessEmitsSuccessEvent() async throws {
        StubURLProtocol.enqueue(status: 200, body: #"{"status":"ok"}"#)
        let model = makeModel()
        let events = StreamCollector(model.successEvents())
        fillValidForm(model)

        await model.submit()

        _ = try await events.next()
        XCTAssertNil(model.error)
    }

    func testInvalidCodeClearsCodeField() async {
        StubURLProtocol.enqueue(status: 400, body: #"{"detail":{"error":"reset_code_invalid"}}"#)
        let model = makeModel()
        fillValidForm(model)

        await model.submit()

        XCTAssertEqual(model.error, "That code isn't right. Try again.")
        XCTAssertEqual(model.code, "")
    }

    func testSameAsOldPasswordIsRejected() async {
        StubURLProtocol.enqueue(status: 400, body: #"{"detail":{"error":"new_password_same_as_old"}}"#)
        let model = makeModel()
        fillValidForm(model)

        await model.submit()

        XCTAssertEqual(model.error, "New password must differ from your current password.")
    }

    func testIpRateLimitOnSubmitShowsRetryAfterMessage() async {
        StubURLProtocol.enqueue(status: 429, body: """
        {"detail":{"error":"reset_ip_rate_limited","retry_after_seconds":9}}
        """)
        let model = makeModel()
        fillValidForm(model)

        await model.submit()

        XCTAssertEqual(model.error, "Too many requests from this network. Try again in 9s.")
    }

    func testResendStartsCooldown() async throws {
        StubURLProtocol.enqueue(status: 200, body: #"{"status":"ok"}"#)
        let model = makeModel()
        let messages = StreamCollector(model.messages())

        await model.resend()
        await model.cooldownTask?.value

        let message = try await messages.next()
        XCTAssertEqual(message, "A new code is on its way.")
        XCTAssertEqual(sleeper.durations, Array(repeating: .seconds(1), count: 60))
        XCTAssertEqual(model.cooldownSeconds, 0)
    }

    func testCooldownCatchesUpAfterTheAppWasSuspended() async {
        StubURLProtocol.enqueue(status: 200, body: #"{"status":"ok"}"#)
        let sleeper = ManualSleeper()
        var now = ContinuousClock.now
        let model = ResetPasswordModel(
            email: "user@example.com", authRepository: harness.repository, sleeper: sleeper, now: { now }
        )

        await model.resend()
        await sleeper.waitForSleep()
        XCTAssertEqual(model.cooldownSeconds, 60)

        // A real tick is always a little late.
        now += .milliseconds(1010)
        sleeper.tick()
        await sleeper.waitForSleep()
        XCTAssertEqual(model.cooldownSeconds, 59)

        now += .seconds(40)
        sleeper.tick()
        await sleeper.waitForSleep()
        XCTAssertEqual(model.cooldownSeconds, 19)

        now += .seconds(600)
        sleeper.release()
        await model.cooldownTask?.value
        XCTAssertEqual(model.cooldownSeconds, 0)
        XCTAssertEqual(sleeper.durations.count, 3, "the first tick after the deadline ends the count")
    }

    func testNetworkFailureShowsTheSystemTextAfterThePrefix() async {
        StubURLProtocol.enqueueFailure(.offline)
        StubURLProtocol.enqueueFailure(.offline)
        let model = makeModel()
        fillValidForm(model)

        await model.submit()
        XCTAssertEqual(model.error, "Couldn't reset password: The Internet connection appears to be offline.")

        await model.resend()
        XCTAssertEqual(model.error, "Couldn't request a new code: The Internet connection appears to be offline.")
    }
}
