import XCTest
@testable import Mobaide

private struct FakeGoogleProvider: GoogleSignInProviding {
    let result: SignInResult
    func signIn() async -> SignInResult { result }
}

@MainActor
final class LoginModelTests: XCTestCase {
    private var harness: RepositoryHarness!

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
        harness = RepositoryHarness()
    }

    private func makeModel(google: SignInResult = .cancelled) -> LoginModel {
        LoginModel(
            authRepository: harness.repository,
            sessionManager: harness.session.sessionManager,
            signInService: SignInService(
                google: FakeGoogleProvider(result: google),
                apple: AppleSignInClient(),
                authRepository: harness.repository
            )
        )
    }

    func testBlankFieldsAreRejectedWithoutARequest() async {
        let model = makeModel()
        model.email = "user@example.com"

        await model.loginWithPassword()

        XCTAssertEqual(model.error, "Email and password are required")
        XCTAssertTrue(StubURLProtocol.requests.isEmpty)
    }

    func testPasswordSuccessEmitsSuccessAndPersistsSession() async throws {
        StubURLProtocol.enqueue(status: 200, body: """
        {"access_token":"jwt-1","user_id":"u1","email":"user@example.com","role":"user"}
        """)
        let model = makeModel()
        let events = StreamCollector(model.navEvents())
        model.email = "user@example.com"
        model.password = "pw"

        await model.loginWithPassword()

        let event = try await events.next()
        XCTAssertEqual(event, .success)
        XCTAssertNil(model.error)
        XCTAssertEqual(harness.session.userIdentityStore.getUserEmail(), "user@example.com")
        let state = await harness.session.sessionManager.currentAuthState
        XCTAssertEqual(state, .userOnly)
    }

    func testNetworkFailureShowsTheSystemTextAfterThePrefix() async {
        StubURLProtocol.enqueueFailure(.offline)
        let model = makeModel()
        model.email = "user@example.com"
        model.password = "pw"

        await model.loginWithPassword()

        XCTAssertEqual(model.error, "Login failed: The Internet connection appears to be offline.")
    }

    func testVerificationRequired403RoutesToVerifyEmail() async throws {
        StubURLProtocol.enqueue(status: 403, body: """
        {"detail":{"error":"verification_required","email":"pending@example.com"}}
        """)
        let model = makeModel()
        let events = StreamCollector(model.navEvents())
        model.email = "asked@example.com"
        model.password = "pw"

        await model.loginWithPassword()

        let event = try await events.next()
        XCTAssertEqual(event, .verificationRequired(email: "pending@example.com"))
    }

    func testGoogleSuccessEmitsSuccessNavEvent() async throws {
        StubURLProtocol.enqueue(status: 200, body: """
        {"access_token":"jwt-g","user_id":"u1","email":"g@example.com","role":"user"}
        """)
        let model = makeModel(google: .success(idToken: "tok", nonce: "n"))
        let events = StreamCollector(model.navEvents())

        await model.signInWithGoogle()

        let event = try await events.next()
        XCTAssertEqual(event, .success)
    }

    func testSessionExpiryEmitsToastMessage() async throws {
        // Session must exist for invalidation to fire (idempotent guard).
        let session = SessionHarness(userLoggedIn: true)
        harness = RepositoryHarness(session: session)
        let model = makeModel()
        let messages = StreamCollector(model.messages())
        await session.sessionManager.invalidateUserSession(.tokenRejected)

        let observeTask = Task { await model.observeSessionEvents() }
        defer { observeTask.cancel() }

        let message = try await messages.next()
        XCTAssertEqual(message, "Your session has expired. Please sign in again.")
    }

    func testReturnToTheScreenDoesNotRepeatTheSessionExpiry() async throws {
        let session = SessionHarness(userLoggedIn: true)
        harness = RepositoryHarness(session: session)
        let model = makeModel()
        let messages = StreamCollector(model.messages())
        await session.sessionManager.invalidateUserSession(.tokenRejected)
        let firstVisit = Task { await model.observeSessionEvents() }
        _ = try await messages.next()
        firstVisit.cancel()
        await firstVisit.value

        let secondVisit = Task { await model.observeSessionEvents() }
        defer { secondVisit.cancel() }

        let silent = await messages.expectNoElement()
        XCTAssertTrue(silent, "the replayed expiry is announced once for each sign-in screen")
    }

    func testACancelledVisitDoesNotUseUpTheAnnouncement() async throws {
        let session = SessionHarness(userLoggedIn: true)
        harness = RepositoryHarness(session: session)
        let model = makeModel()
        let messages = StreamCollector(model.messages())
        await session.sessionManager.invalidateUserSession(.tokenRejected)
        // Cancelled before the main actor can start it; the stream still hands
        // out the buffered replay.
        let cancelledVisit = Task { await model.observeSessionEvents() }
        cancelledVisit.cancel()
        await cancelledVisit.value
        let silent = await messages.expectNoElement()
        XCTAssertTrue(silent, "nobody watches a cancelled visit")

        let nextVisit = Task { await model.observeSessionEvents() }
        defer { nextVisit.cancel() }

        let message = try await messages.next()
        XCTAssertEqual(message, "Your session has expired. Please sign in again.")
    }

    func testAccountRemovedEmitsAdminRemovalMessage() async throws {
        // Session must exist for invalidation to fire (idempotent guard).
        let session = SessionHarness(userLoggedIn: true)
        harness = RepositoryHarness(session: session)
        let model = makeModel()
        let messages = StreamCollector(model.messages())
        await session.sessionManager.invalidateUserSession(.accountRemoved)

        let observeTask = Task { await model.observeSessionEvents() }
        defer { observeTask.cancel() }

        let message = try await messages.next()
        XCTAssertEqual(
            message,
            "Your account was removed by an administrator. Sign up to start again or contact support."
        )
    }

    func testManualLogoutStaysSilent() async {
        let session = SessionHarness(userLoggedIn: true)
        harness = RepositoryHarness(session: session)
        let model = makeModel()
        let messages = StreamCollector(model.messages())
        await session.sessionManager.invalidateUserSession(.manual)

        let observeTask = Task { await model.observeSessionEvents() }
        defer { observeTask.cancel() }

        do {
            let unexpected = try await messages.next(timeout: .milliseconds(200))
            XCTFail("expected silence, got \(unexpected)")
        } catch {
            // Timeout — the manual logout produced no toast.
        }
    }
}
