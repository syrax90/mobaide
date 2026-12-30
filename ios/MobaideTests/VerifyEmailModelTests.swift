import XCTest
@testable import Mobaide

@MainActor
final class VerifyEmailModelTests: XCTestCase {
    private var harness: RepositoryHarness!
    private var sleeper: RecordingSleeper!

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
        harness = RepositoryHarness()
        sleeper = RecordingSleeper()
    }

    private func makeModel(email: String = "user@example.com") -> VerifyEmailModel {
        VerifyEmailModel(email: email, authRepository: harness.repository, sleeper: sleeper)
    }

    func testShortCodeIsGatedWithoutARequest() async {
        let model = makeModel()
        model.code = "123"

        await model.submit()

        XCTAssertEqual(model.error, "Enter the 6-digit code we emailed you")
        XCTAssertTrue(StubURLProtocol.requests.isEmpty)
    }

    func testSuccessEmitsEventAndPersistsSession() async throws {
        StubURLProtocol.enqueue(status: 200, body: """
        {"access_token":"jwt-v","user_id":"u1","email":"user@example.com","role":"user"}
        """)
        let model = makeModel()
        let events = StreamCollector(model.successEvents())
        model.code = "123456"

        await model.submit()

        _ = try await events.next()
        XCTAssertEqual(harness.session.userIdentityStore.getUserAccessToken(), "jwt-v")
        let state = await harness.session.sessionManager.currentAuthState
        XCTAssertEqual(state, .userOnly)
    }

    func testWrongCode400ClearsCodeWithFriendlyMessage() async {
        StubURLProtocol.enqueue(status: 400, body: #"{"detail":{"error":"verification_code_invalid"}}"#)
        let model = makeModel()
        model.code = "000000"

        await model.submit()

        XCTAssertEqual(model.error, "That code isn't right. Try again.")
        XCTAssertEqual(model.code, "")
    }

    func testResendStartsSixtySecondCooldownCountingEachSecond() async throws {
        StubURLProtocol.enqueue(status: 200, body: #"{"status":"sent"}"#)
        let model = makeModel()
        let messages = StreamCollector(model.messages())

        await model.resend()
        await model.cooldownTask?.value

        let message = try await messages.next()
        XCTAssertEqual(message, "A new code is on its way.")
        XCTAssertEqual(sleeper.durations, Array(repeating: .seconds(1), count: 60))
        XCTAssertEqual(model.cooldownSeconds, 0)
    }

    func testServerRateLimitSeedsCooldownFromResponse() async throws {
        StubURLProtocol.enqueue(status: 429, body: """
        {"detail":{"error":"resend_rate_limited","cooldown_seconds_remaining":5}}
        """)
        let model = makeModel()
        let messages = StreamCollector(model.messages())

        await model.resend()
        await model.cooldownTask?.value

        let message = try await messages.next()
        XCTAssertEqual(message, "Please wait 5s before requesting another code.")
        XCTAssertEqual(sleeper.durations, Array(repeating: .seconds(1), count: 5))
        XCTAssertEqual(model.cooldownSeconds, 0)
    }

    func testCooldownCatchesUpAfterTheAppWasSuspended() async {
        StubURLProtocol.enqueue(status: 200, body: #"{"status":"sent"}"#)
        let sleeper = ManualSleeper()
        var now = ContinuousClock.now
        let model = VerifyEmailModel(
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
        model.code = "123456"

        await model.submit()
        XCTAssertEqual(model.error, "Verification failed: The Internet connection appears to be offline.")

        await model.resend()
        XCTAssertEqual(model.error, "Couldn't request a new code: The Internet connection appears to be offline.")
    }

    func testResendIsGatedWhileCoolingDown() async {
        StubURLProtocol.enqueue(status: 200, body: #"{"status":"sent"}"#)
        // Real sleeper: the 60s countdown is still at ~60 when the second
        // resend fires, so the guard must swallow it.
        let model = VerifyEmailModel(email: "user@example.com", authRepository: harness.repository)

        await model.resend()
        XCTAssertGreaterThan(model.cooldownSeconds, 0)
        await model.resend()

        XCTAssertEqual(StubURLProtocol.requests.count, 1)
        model.cooldownTask?.cancel()
    }
}
