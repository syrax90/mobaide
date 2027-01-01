import XCTest
@testable import Mobaide

final class AuthRepositoryTests: XCTestCase {
    private var harness: SessionHarness!
    private var connectionStore: ConnectionStore!
    private var repository: AuthRepository!

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
        let repositoryHarness = RepositoryHarness()
        harness = repositoryHarness.session
        connectionStore = repositoryHarness.connectionStore
        repository = repositoryHarness.repository
    }

    func testLoginSuccessPersistsIdentityBeforeStateFlip() async throws {
        StubURLProtocol.enqueue(status: 200, body: """
        {"access_token":"jwt-1","user_id":"u1","email":"user@example.com","role":"user",\
        "status":"ok","scheduled_deletion_at":"2026-07-20T00:00:00Z"}
        """)

        let result = try await repository.loginWithPassword(email: "user@example.com", password: "pw")

        XCTAssertEqual(result, .success(email: "user@example.com", scheduledDeletionAt: "2026-07-20T00:00:00Z"))
        XCTAssertEqual(harness.userIdentityStore.getUserAccessToken(), "jwt-1")
        XCTAssertEqual(harness.userIdentityStore.getUserEmail(), "user@example.com")
        XCTAssertEqual(harness.userIdentityStore.getScheduledDeletionAt(), "2026-07-20T00:00:00Z")
        let state = await harness.sessionManager.currentAuthState
        XCTAssertEqual(state, .userOnly)
    }

    func testSignInSendsThisInstallsDeviceId() async throws {
        let deviceIdentityStore = DeviceIdentityStore(keychain: InMemoryKeychainStore())
        var boundRepository = repository!
        boundRepository.deviceIdentityStore = deviceIdentityStore
        StubURLProtocol.enqueue(status: 200, body: """
        {"access_token":"jwt-1","user_id":"u1","email":"user@example.com","role":"user"}
        """)

        _ = try await boundRepository.loginWithPassword(email: "user@example.com", password: "pw")

        let body = try XCTUnwrap(StubURLProtocol.bodies.first)
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: body) as? [String: Any])
        XCTAssertEqual(json["device_id"] as? String, deviceIdentityStore.getOrCreateDeviceId())
    }

    func testLoginVerificationRequiredStatusFallsBackToRequestedEmail() async throws {
        StubURLProtocol.enqueue(status: 200, body: """
        {"user_id":"u1","email":"","role":"user","status":"verification_required"}
        """)

        let result = try await repository.loginWithPassword(email: "asked@example.com", password: "pw")

        XCTAssertEqual(result, .verificationRequired(email: "asked@example.com"))
        XCTAssertFalse(harness.userIdentityStore.isUserLoggedIn())
    }

    func testLogin403VerificationRequiredBodyMapsToVerificationRequired() async throws {
        StubURLProtocol.enqueue(status: 403, body: """
        {"detail":{"error":"verification_required","email":"pending@example.com"}}
        """)

        let result = try await repository.loginWithPassword(email: "asked@example.com", password: "pw")

        XCTAssertEqual(result, .verificationRequired(email: "pending@example.com"))
    }

    func testLogin429ThrowsLoginRateLimitedWithServerWait() async {
        StubURLProtocol.enqueue(status: 429, body: """
        {"detail":{"error":"login_rate_limited","retry_after_seconds":420}}
        """)

        do {
            _ = try await repository.loginWithPassword(email: "a@example.com", password: "wrong")
            XCTFail("expected LoginRateLimited")
        } catch let limited as LoginRateLimited {
            XCTAssertEqual(limited.retryAfterSeconds, 420)
            XCTAssertFalse(harness.userIdentityStore.isUserLoggedIn())
        } catch {
            XCTFail("unexpected error \(error)")
        }
    }

    func testLogin429WithoutBodyFallsBackToRelayWindow() async {
        StubURLProtocol.enqueue(status: 429, body: "garbage")

        do {
            _ = try await repository.loginWithPassword(email: "a@example.com", password: "wrong")
            XCTFail("expected LoginRateLimited")
        } catch let limited as LoginRateLimited {
            XCTAssertEqual(limited.retryAfterSeconds, 900)
        } catch {
            XCTFail("unexpected error \(error)")
        }
    }

    func testAdminRoleIsRejected() async {
        StubURLProtocol.enqueue(status: 200, body: """
        {"access_token":"jwt-1","user_id":"u1","email":"admin@example.com","role":"admin"}
        """)

        do {
            _ = try await repository.loginWithPassword(email: "admin@example.com", password: "pw")
            XCTFail("expected AdminLoginNotSupported")
        } catch is AdminLoginNotSupported {
            XCTAssertFalse(harness.userIdentityStore.isUserLoggedIn())
        } catch {
            XCTFail("unexpected error \(error)")
        }
    }

    func testLoginWithApplePersistsIdentityAndFlipsState() async throws {
        StubURLProtocol.enqueue(status: 200, body: """
        {"access_token":"jwt-apple","user_id":"u3","email":"apple@example.com","role":"user"}
        """)

        let result = try await repository.loginWithApple(idToken: "apple-token", nonce: "nonce-1")

        XCTAssertEqual(result, .success(email: "apple@example.com", scheduledDeletionAt: nil))
        XCTAssertEqual(harness.userIdentityStore.getUserAccessToken(), "jwt-apple")
        let state = await harness.sessionManager.currentAuthState
        XCTAssertEqual(state, .userOnly)
    }

    func testVerifyEmailSavesSessionAndMarksUserLoggedIn() async throws {
        StubURLProtocol.enqueue(status: 200, body: """
        {"access_token":"jwt-2","user_id":"u1","email":"user@example.com","role":"user"}
        """)

        let result = try await repository.verifyEmail(email: "user@example.com", code: "123456")

        XCTAssertEqual(result, .success(email: "user@example.com", scheduledDeletionAt: nil))
        XCTAssertEqual(harness.userIdentityStore.getUserAccessToken(), "jwt-2")
        let state = await harness.sessionManager.currentAuthState
        XCTAssertEqual(state, .userOnly)
    }

    // MARK: - verify-email carries the password typed on the way there

    private static let pendingBody = """
    {"user_id":"u1","email":"user@example.com","role":"user","status":"verification_required"}
    """
    private static let verifiedBody = """
    {"access_token":"jwt-2","user_id":"u1","email":"user@example.com","role":"user"}
    """

    private func verifyBodies() throws -> [JSONValue] {
        try zip(StubURLProtocol.requests, StubURLProtocol.bodies)
            .filter { $0.0.url?.path == "/api/auth/verify-email" }
            .map { try WireJSON.decoder().decode(JSONValue.self, from: $0.1) }
    }

    func testVerifyEmailSendsThePasswordTypedAtRegistration() async throws {
        StubURLProtocol.enqueue(status: 200, body: Self.pendingBody)
        StubURLProtocol.enqueue(status: 200, body: Self.verifiedBody)

        _ = try await repository.register(email: "user@example.com", password: "pw-1")
        _ = try await repository.verifyEmail(email: "user@example.com", code: "123456")

        XCTAssertEqual(
            try verifyBodies(),
            [["email": "user@example.com", "code": "123456", "password": "pw-1"]]
        )
    }

    func testVerifyEmailMatchesTheLogin403AddressIgnoringCaseAndSpaces() async throws {
        StubURLProtocol.enqueue(status: 403, body: """
        {"detail":{"error":"verification_required","email":"pending@example.com"}}
        """)
        StubURLProtocol.enqueue(status: 200, body: Self.verifiedBody)

        _ = try await repository.loginWithPassword(email: "Pending@Example.com", password: "pw-2")
        _ = try await repository.verifyEmail(email: " PENDING@example.com ", code: "123456")

        XCTAssertEqual(
            try verifyBodies(),
            [["email": " PENDING@example.com ", "code": "123456", "password": "pw-2"]]
        )
    }

    func testVerifyEmailForAnotherAddressOmitsThePassword() async throws {
        StubURLProtocol.enqueue(status: 200, body: Self.pendingBody)
        StubURLProtocol.enqueue(status: 200, body: Self.verifiedBody)

        _ = try await repository.register(email: "user@example.com", password: "pw-1")
        _ = try await repository.verifyEmail(email: "other@example.com", code: "123456")

        XCTAssertEqual(try verifyBodies(), [["email": "other@example.com", "code": "123456"]])
    }

    func testVerifyEmailSuccessForgetsThePassword() async throws {
        StubURLProtocol.enqueue(status: 200, body: Self.pendingBody)
        StubURLProtocol.enqueue(status: 200, body: Self.verifiedBody)
        StubURLProtocol.enqueue(status: 200, body: Self.verifiedBody)

        _ = try await repository.register(email: "user@example.com", password: "pw-1")
        _ = try await repository.verifyEmail(email: "user@example.com", code: "123456")
        _ = try await repository.verifyEmail(email: "user@example.com", code: "654321")

        XCTAssertEqual(try verifyBodies(), [
            ["email": "user@example.com", "code": "123456", "password": "pw-1"],
            ["email": "user@example.com", "code": "654321"],
        ])
    }

    func testVerifyEmailFailureKeepsThePasswordForTheRetry() async throws {
        StubURLProtocol.enqueue(status: 200, body: Self.pendingBody)
        StubURLProtocol.enqueue(status: 400, body: #"{"detail":{"error":"verification_code_invalid"}}"#)
        StubURLProtocol.enqueue(status: 200, body: Self.verifiedBody)

        _ = try await repository.register(email: "user@example.com", password: "pw-1")
        do {
            _ = try await repository.verifyEmail(email: "user@example.com", code: "000000")
            XCTFail("expected APIError")
        } catch let error as APIError {
            XCTAssertEqual(error.code, 400)
        }
        _ = try await repository.verifyEmail(email: "user@example.com", code: "123456")

        XCTAssertEqual(try verifyBodies(), [
            ["email": "user@example.com", "code": "000000", "password": "pw-1"],
            ["email": "user@example.com", "code": "123456", "password": "pw-1"],
        ])
    }

    func testVerifyEmailAfterALaterSignInSendsNoStalePassword() async throws {
        StubURLProtocol.enqueue(status: 200, body: Self.pendingBody)
        StubURLProtocol.enqueue(status: 200, body: Self.verifiedBody)
        StubURLProtocol.enqueue(status: 200, body: Self.verifiedBody)

        _ = try await repository.register(email: "user@example.com", password: "pw-1")
        _ = try await repository.loginWithPassword(email: "user@example.com", password: "pw-3")
        _ = try await repository.verifyEmail(email: "user@example.com", code: "123456")

        XCTAssertEqual(try verifyBodies(), [["email": "user@example.com", "code": "123456"]])
    }

    // MARK: - Account switch

    private func seedSessionProfile(_ session: SessionHarness) {
        session.connectionStore.saveProfile(ConnectionStore.ConnectionProfile(
            id: "p-a",
            label: "Agent: a1",
            mode: "relay",
            relayServerUrl: "https://relay.example.com",
            agentId: "a1",
            pairingId: "pair-1",
            deviceId: "device-1",
            accessToken: "relay-access",
            refreshToken: "relay-refresh"
        ))
    }

    func testLoginAsDifferentAccountWipesPreviousAccountAgentAccess() async throws {
        // The identity is saved inside `markUserLoggedIn`'s persist step: saved
        // before it, the user-id check would see the new account and skip the
        // teardown.
        let switchHarness = RepositoryHarness(session: SessionHarness(userLoggedIn: true, agentConnected: true))
        let session = switchHarness.session
        seedSessionProfile(session)
        StubURLProtocol.enqueue(status: 200, body: """
        {"access_token":"jwt-b","user_id":"u2","email":"b@example.com","role":"user","status":"ok"}
        """)

        _ = try await switchHarness.repository.loginWithPassword(email: "b@example.com", password: "pw")

        XCTAssertEqual(session.userIdentityStore.getUserId(), "u2")
        XCTAssertEqual(session.userIdentityStore.getUserAccessToken(), "jwt-b")
        XCTAssertNil(session.tokenStore.getAccessToken(), "the previous account's agent tokens are gone")
        XCTAssertNil(session.tokenStore.getRelayServerUrl())
        XCTAssertTrue(session.connectionStore.listProfiles().isEmpty, "the previous account's saved profiles are gone")
        let state = await session.sessionManager.currentAuthState
        XCTAssertEqual(state, .userOnly)
    }

    func testVerifyEmailAsDifferentAccountWipesPreviousAccountAgentAccess() async throws {
        let switchHarness = RepositoryHarness(session: SessionHarness(userLoggedIn: true, agentConnected: true))
        let session = switchHarness.session
        seedSessionProfile(session)
        StubURLProtocol.enqueue(status: 200, body: """
        {"access_token":"jwt-b","user_id":"u2","email":"b@example.com","role":"user"}
        """)

        _ = try await switchHarness.repository.verifyEmail(email: "b@example.com", code: "123456")

        XCTAssertEqual(session.userIdentityStore.getUserId(), "u2")
        XCTAssertEqual(session.userIdentityStore.getUserAccessToken(), "jwt-b")
        XCTAssertNil(session.tokenStore.getAccessToken())
        XCTAssertTrue(session.connectionStore.listProfiles().isEmpty)
    }

    func testLoginAsSameAccountKeepsAgentAccess() async throws {
        let sameHarness = RepositoryHarness(session: SessionHarness(userLoggedIn: true, agentConnected: true))
        let session = sameHarness.session
        seedSessionProfile(session)
        let agentToken = session.tokenStore.getAccessToken()
        StubURLProtocol.enqueue(status: 200, body: """
        {"access_token":"jwt-rotated","user_id":"u1","email":"user@example.com","role":"user","status":"ok"}
        """)

        _ = try await sameHarness.repository.loginWithPassword(email: "user@example.com", password: "pw")

        XCTAssertEqual(session.userIdentityStore.getUserAccessToken(), "jwt-rotated")
        XCTAssertNotNil(agentToken)
        XCTAssertEqual(session.tokenStore.getAccessToken(), agentToken)
        XCTAssertEqual(session.connectionStore.listProfiles().map(\.id), ["p-a"])
    }

    func testCancelAccountDeletionClearsLocalMarker() async throws {
        harness.userIdentityStore.saveUserSession(
            accessToken: "jwt", email: "a@example.com", userId: "u1", role: "user",
            scheduledDeletionAt: "2026-07-20T00:00:00Z"
        )

        StubURLProtocol.enqueue(status: 200, body: """
        {"status":"cancelled","scheduled_deletion_at":"2026-07-20T00:00:00Z"}
        """)
        let result = try await repository.cancelAccountDeletion()
        XCTAssertEqual(result, .cancelled)
        XCTAssertNil(harness.userIdentityStore.getScheduledDeletionAt())

        StubURLProtocol.enqueue(status: 200, body: #"{"status":"noop","scheduled_deletion_at":null}"#)
        let idempotent = try await repository.cancelAccountDeletion()
        XCTAssertEqual(idempotent, .notScheduled)
    }

    // MARK: - The 4010 close of the user's own account deletion

    func testOwnDeletionStaysSilentWhenTheCloseCodeComesBeforeTheAnswer() async throws {
        let harness = RepositoryHarness(session: SessionHarness(userLoggedIn: true, agentConnected: true))
        let sessionManager = harness.session.sessionManager
        StubURLProtocol.enqueue(status: 204, body: "")
        duringRequest { await sessionManager.invalidateUserSession(.accountRemoved) }

        let result = try await harness.repository.deleteAccountWithPassword(password: "pw", mode: .immediate)

        XCTAssertEqual(result, .submitted(.immediate))
        let state = await sessionManager.currentAuthState
        XCTAssertEqual(state, .unauthenticated)
        XCTAssertFalse(harness.session.userIdentityStore.isUserLoggedIn())
        XCTAssertNil(harness.session.tokenStore.getAccessToken())
        // The sign-in screen subscribes only now and would get the replay.
        let events = StreamCollector(sessionManager.sessionEvents())
        let silent = await events.expectNoElement()
        XCTAssertTrue(silent, "the user deleted the account, not an administrator")
    }

    func testARemovalAfterAFailedOwnDeletionIsAnnounced() async throws {
        let answers: [(name: String, enqueue: () -> Void)] = [
            ("400", { StubURLProtocol.enqueue(status: 400, body: "") }),
            ("403", { StubURLProtocol.enqueue(status: 403, body: "") }),
            ("500", { StubURLProtocol.enqueue(status: 500, body: "") }),
            ("offline", { StubURLProtocol.enqueueFailure(.offline) }),
        ]
        for answer in answers {
            let harness = RepositoryHarness(session: SessionHarness(userLoggedIn: true))
            let sessionManager = harness.session.sessionManager
            let events = StreamCollector(sessionManager.sessionEvents())
            answer.enqueue()

            let result = try? await harness.repository.deleteAccountWithPassword(password: "pw", mode: .scheduled)
            XCTAssertNotEqual(result, .submitted(.scheduled), answer.name)
            await sessionManager.invalidateUserSession(.accountRemoved)

            let event = try? await events.next()
            XCTAssertEqual(event, .accountRemoved, answer.name)
        }
    }

    func testARemovalAfterOwnDeletionAndANewSignInIsAnnounced() async throws {
        let harness = RepositoryHarness(session: SessionHarness(userLoggedIn: true))
        let sessionManager = harness.session.sessionManager
        StubURLProtocol.enqueue(status: 204, body: "")
        _ = try await harness.repository.deleteAccountWithPassword(password: "pw", mode: .immediate)
        await harness.repository.logoutDeletedAccount(userId: "u1")
        StubURLProtocol.enqueue(status: 200, body: """
        {"access_token":"jwt-2","user_id":"u2","email":"b@example.com","role":"user"}
        """)
        _ = try await harness.repository.loginWithPassword(email: "b@example.com", password: "pw")

        await sessionManager.invalidateUserSession(.accountRemoved)

        let events = StreamCollector(sessionManager.sessionEvents())
        let event = try await events.next()
        XCTAssertEqual(event, .accountRemoved)
    }

    func testConnectAgentViaRelayUpdatesExistingProfileInPlace() async throws {
        let harness = RepositoryHarness(session: SessionHarness(userLoggedIn: true))
        let existing = ConnectionStore.ConnectionProfile(
            id: "profile-a1",
            label: "Agent: Old Name",
            mode: "relay",
            relayServerUrl: "https://central.example.com",
            agentId: "a1",
            pairingId: "a1",
            deviceId: "dev-1",
            accessToken: "stale-at",
            refreshToken: "stale-rt"
        )
        harness.connectionStore.saveProfile(existing)

        StubURLProtocol.enqueue(status: 200, body: """
        {"access_token":"fresh-at","refresh_token":"fresh-rt","token_type":"bearer"}
        """)
        try await harness.repository.connectAgentViaRelay(
            agentId: "a1", friendlyName: "New Name", deviceId: "dev-1", deviceName: "iPhone"
        )

        XCTAssertEqual(harness.session.tokenStore.getAgentId(), "a1")
        XCTAssertEqual(harness.session.tokenStore.getAccessToken(), "fresh-at")
        let state = await harness.session.sessionManager.currentAuthState
        XCTAssertEqual(state, .fullyConnected)

        let profiles = harness.connectionStore.listProfiles()
        XCTAssertEqual(profiles.count, 1, "existing relay profile is updated in place, not duplicated")
        XCTAssertEqual(profiles.first?.id, "profile-a1")
        XCTAssertEqual(profiles.first?.accessToken, "fresh-at")
        XCTAssertEqual(profiles.first?.refreshToken, "fresh-rt")
        XCTAssertEqual(profiles.first?.label, "Agent: Old Name", "label preserved on update")
        XCTAssertEqual(harness.connectionStore.getActiveProfileId(), "profile-a1")
    }

    func testConnectAgentViaRelayWithoutUserTokenThrows() async {
        let harness = RepositoryHarness(session: SessionHarness(userLoggedIn: false))
        do {
            try await harness.repository.connectAgentViaRelay(
                agentId: "a1", friendlyName: "A", deviceId: "d", deviceName: nil
            )
            XCTFail("expected APIError")
        } catch let error as APIError {
            XCTAssertEqual(error.code, -1)
            XCTAssertTrue(StubURLProtocol.requests.isEmpty, "no network call without a user token")
        } catch {
            XCTFail("unexpected error \(error)")
        }
    }

    /// Runs `transition` against the session while the next request is in
    /// flight: the request is issued, its response not yet applied.
    private func duringRequest(_ transition: @escaping @Sendable () async -> Void) {
        let released = DispatchSemaphore(value: 0)
        StubURLProtocol.onRequest = { _ in
            StubURLProtocol.onRequest = nil
            Task {
                await transition()
                released.signal()
            }
            XCTAssertEqual(released.wait(timeout: .now() + 2), .success, "the mid-request transition never landed")
        }
    }

    private func assertConnectRefused(_ harness: RepositoryHarness) async {
        do {
            try await harness.repository.connectAgentViaRelay(
                agentId: "a1", friendlyName: "A", deviceId: "dev-1", deviceName: "iPhone"
            )
            XCTFail("expected APIError")
        } catch let error as APIError {
            XCTAssertEqual(error.code, -1)
        } catch {
            XCTFail("unexpected error \(error)")
        }
    }

    func testConnectAgentViaRelaySignOutDuringMintPersistsNothing() async {
        let harness = RepositoryHarness(session: SessionHarness(userLoggedIn: true))
        let sessionManager = harness.session.sessionManager
        StubURLProtocol.enqueue(status: 200, body: """
        {"access_token":"fresh-at","refresh_token":"fresh-rt","token_type":"bearer"}
        """)
        duringRequest { await sessionManager.invalidateUserSession(.manual) }

        await assertConnectRefused(harness)

        XCTAssertNil(harness.session.tokenStore.getAccessToken())
        XCTAssertNil(harness.session.tokenStore.getAgentId())
        XCTAssertTrue(harness.connectionStore.listProfiles().isEmpty, "no profile is written after the sign-out purge")
        XCTAssertNil(harness.connectionStore.getActiveProfileId())
        let state = await sessionManager.currentAuthState
        XCTAssertEqual(state, .unauthenticated)
    }

    func testConnectAgentViaRelayAccountSwitchDuringMintKeepsAgentFromNextAccount() async {
        // The mint ran on account u1's token: its credentials open u1's agent,
        // so account u2 signing in meanwhile must not end up connected to it.
        let harness = RepositoryHarness(session: SessionHarness(userLoggedIn: true))
        let sessionManager = harness.session.sessionManager
        let identity = harness.session.userIdentityStore
        StubURLProtocol.enqueue(status: 200, body: """
        {"access_token":"fresh-at","refresh_token":"fresh-rt","token_type":"bearer"}
        """)
        duringRequest {
            await sessionManager.markUserLoggedIn(userId: "u2") {
                identity.saveUserSession(
                    accessToken: "jwt-b", email: "b@example.com", userId: "u2", role: "user"
                )
            }
        }

        await assertConnectRefused(harness)

        XCTAssertEqual(identity.getUserId(), "u2")
        XCTAssertNil(harness.session.tokenStore.getAccessToken(), "u1's relay token must not reach u2")
        XCTAssertNil(harness.session.tokenStore.getAgentId())
        XCTAssertNil(harness.session.tokenStore.getRelayServerUrl())
        XCTAssertTrue(harness.connectionStore.listProfiles().isEmpty)
        let state = await sessionManager.currentAuthState
        XCTAssertEqual(state, .userOnly)
    }

    func testRemoveRelayProfileDropsOnlyTheMatchingProfile() {
        let harness = RepositoryHarness(session: SessionHarness(userLoggedIn: true))
        harness.session.tokenStore.saveRelayCredentials(
            serverUrl: "https://central.example.com",
            agentId: "a1",
            pairingId: "a1",
            deviceId: "d",
            accessToken: "at",
            refreshToken: "rt"
        )
        harness.connectionStore.captureActiveProfile(tokenStore: harness.session.tokenStore, label: "Agent: a1")
        XCTAssertEqual(harness.connectionStore.listProfiles().count, 1)

        harness.repository.removeRelayProfile(agentId: "other")  // no match → unchanged
        XCTAssertEqual(harness.connectionStore.listProfiles().count, 1)

        harness.repository.removeRelayProfile(agentId: "a1")  // match → removed + active cleared
        XCTAssertTrue(harness.connectionStore.listProfiles().isEmpty)
        XCTAssertNil(harness.connectionStore.getActiveProfileId())
    }
}
