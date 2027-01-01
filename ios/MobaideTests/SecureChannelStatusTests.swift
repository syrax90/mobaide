import XCTest
@testable import Mobaide

/// What the app shows for a computer that this device has no pin for, and the
/// count that makes an open screen load again after the device got access.
@MainActor
final class SecureChannelStatusTests: XCTestCase {
    private var keyring: SecureChannelKeyring!

    override func setUp() async throws {
        try await super.setUp()
        keyring = SecureChannelKeyring(
            keychain: InMemoryKeychainStore(accessibility: .afterFirstUnlockThisDeviceOnly),
            userIdentityStore: SessionHarness(userLoggedIn: true).userIdentityStore
        )
        XCTAssertTrue(keyring.ensureDeviceKey(userId: "u1"))
    }

    private func pin(_ agentId: String, for userId: String = "u1") throws {
        try keyring.pinAgentKey(X25519KeyPair().publicKey, userId: userId, agentId: agentId, replacing: false)
    }

    private func makeStatus(online: Bool = true) -> SecureChannelStatus {
        SecureChannelStatus(keyring: keyring, isAgentOnline: { _ in online })
    }

    func testAComputerWithoutAPinOffersTheSameTwoWaysInOnlineAndOffline() {
        for online in [true, false] {
            let status = makeStatus(online: online)
            status.refresh()
            for version in [nil, 8, 9, 10] {
                let state = status.state(agentId: "A1", protocolVersion: version)
                XCTAssertEqual(state, .notEnrolled, "online \(online), version \(String(describing: version))")
                XCTAssertTrue(state.isBlocking)
                XCTAssertTrue(state.hasSessionNotice)
                XCTAssertTrue(state.offersEnrolment)
            }
        }
        XCTAssertEqual(SecureChannelCopy.line(.notEnrolled), "This computer accepts only encrypted devices.")
        XCTAssertEqual(
            SecureChannelCopy.detail(.notEnrolled),
            "Approve this device from a phone that this computer already accepts. "
                + "Or run mobaide-agent devices add on the computer (on Windows, as administrator) and scan the code."
        )
        XCTAssertEqual(SecureChannelCopy.approveFromDevice, "Approve from another device")
        XCTAssertEqual(SecureChannelCopy.secureAction, "Secure this computer")
    }

    /// Only a version that the computer told is "too old".
    func testOnlyAKnownVersionFromBeforeTheSecureChannelAsksForAnUpdate() throws {
        let status = makeStatus()
        status.refresh()

        XCTAssertEqual(status.state(agentId: "A1", protocolVersion: 7), .updateComputer)
        XCTAssertFalse(SecureChannelState.updateComputer.offersEnrolment)
        XCTAssertTrue(SecureChannelState.updateComputer.hasSessionNotice)

        try pin("A1")
        status.pinChanged(agentId: "A1")
        guard case .encrypted = status.state(agentId: "A1", protocolVersion: 7) else {
            return XCTFail("a pin wins over the version of the agent list")
        }
    }

    /// An open session once showed only a line for a removed device, with no
    /// way back in. Only an approval that connects by itself is just a wait.
    func testAnOpenSessionExplainsEveryBlockThatWaitsForTheUser() {
        let blocks: [SecureChannelState] = [
            .notEnrolled, .updateComputer, .securedByOtherAccount, .keysUnreadable,
            .deviceRemoved(fingerprint: "f"), .keyChanged(fingerprint: "f"), .browsersRefused(fingerprint: "f"),
            .approvalPending(fingerprint: "f", approvedBy: "Pixel"),
            .approvalUnread(fingerprint: "f", approvedBy: "Pixel"),
            .approvalRefused(fingerprint: "f", reason: .orderOutOfDate),
        ]
        for state in blocks {
            XCTAssertTrue(state.hasSessionNotice, "\(state)")
        }
        XCTAssertFalse(SecureChannelState.approvalCarried(fingerprint: "f", approvedBy: "Pixel", online: true).hasSessionNotice)
        XCTAssertFalse(SecureChannelState.encrypted(fingerprint: "f").hasSessionNotice)
    }

    func testAPinOfAnotherAccountIsItsOwnState() throws {
        try pin("A1", for: "user-2")
        let status = makeStatus()
        status.refresh()

        XCTAssertEqual(status.state(agentId: "A1", protocolVersion: 9), .securedByOtherAccount)
        XCTAssertTrue(SecureChannelState.securedByOtherAccount.offersEnrolment)
    }

    /// Before the key store was read, no pin says nothing: no screen shows
    /// the notice for a moment at app start.
    func testTheStatusIsReadyAfterTheFirstReadOfTheKeyStore() {
        let status = makeStatus()
        XCTAssertFalse(status.isReady)

        status.refresh()

        XCTAssertTrue(status.isReady)
    }

    /// An open screen loads again on each new value, so only a change from
    /// "no access" to "access" may count.
    func testTheAccessCountRisesOnlyWhenAPinGivesAccess() throws {
        let status = makeStatus()
        status.refresh()

        status.pinChanged(agentId: "A1")
        XCTAssertEqual(status.accessEpoch, 0, "no pin was written")

        try pin("A1")
        status.pinChanged(agentId: "A1")
        XCTAssertEqual(status.accessEpoch, 1)

        status.pinChanged(agentId: "A1")
        status.refresh()
        XCTAssertEqual(status.accessEpoch, 1, "the device had access already")
    }

    /// A removed device keeps its pin. When the computer takes it again, for
    /// example after an approval on another phone, the open screen loads again.
    func testTheAccessCountRisesWhenTheComputerTakesARemovedDeviceAgain() async throws {
        try pin("A1")
        let status = makeStatus()
        let reporter = SecureChannelReporter()
        status.start(reports: reporter.reports, authStates: AsyncStream.makeStream(of: AuthState.self).stream)
        status.refresh()

        reporter.report(.opened(agentId: "A1"))
        reporter.report(.refused(agentId: "A1", .deviceNotEnrolled))
        await waitUntil { status.state(agentId: "A1", protocolVersion: 9).isBlocking }
        XCTAssertEqual(status.accessEpoch, 0, "an open connection of a device with access is no change")
        guard case .deviceRemoved = status.state(agentId: "A1", protocolVersion: 9) else {
            return XCTFail("\(status.state(agentId: "A1", protocolVersion: 9))")
        }

        reporter.report(.opened(agentId: "A1"))
        await waitUntil { status.accessEpoch == 1 }

        XCTAssertEqual(status.accessEpoch, 1)
        XCTAssertFalse(status.state(agentId: "A1", protocolVersion: 9).isBlocking)
    }
}
