import XCTest
@testable import Mobaide

/// The prompt of a device without a key (PROTOCOL.md "Prompt for a device
/// without a key"): while it is open, a computer that this device can use or
/// that left the account goes from it, and a new computer waits for the next
/// prompt. Only a
/// choice marks the named computers as asked: a prompt that the app withdraws
/// opens again on the next home screen.
@MainActor
final class EnrolmentPromptTests: XCTestCase {
    private func agent(
        _ agentId: String, online: Bool = true, version: Int? = 8
    ) -> AgentSummaryResponse {
        AgentSummaryResponse(
            agent_id: agentId, name: agentId, online: online, created_at: "t", last_seen_at: nil,
            agent_protocol_version: version
        )
    }

    /// A prompt for user "u1", who has a device key and no asked computers.
    private func makePrompt() -> (keyring: SecureChannelKeyring, status: SecureChannelStatus, prompt: EnrolmentPrompt) {
        StubURLProtocol.reset()
        let harness = AgentHarness()
        let keyring = SecureChannelKeyring(
            keychain: InMemoryKeychainStore(accessibility: .afterFirstUnlockThisDeviceOnly),
            userIdentityStore: harness.session.userIdentityStore
        )
        XCTAssertTrue(keyring.ensureDeviceKey(userId: "u1"))
        let status = SecureChannelStatus(keyring: keyring, isAgentOnline: { _ in true })
        status.refresh()
        return (keyring, status, EnrolmentPrompt(keyring: keyring, status: status))
    }

    func testAWithdrawnPromptMarksNothingAndOpensAgainAndAWithdrawFromTheOtherHostDoesNothing() throws {
        let (keyring, _, prompt) = makePrompt()
        prompt.update(agents: [agent("desk")])
        prompt.open(on: .sessions)

        prompt.withdraw(from: .agents)
        let afterTheOtherHost = prompt.shown?.host
        // A notification opened a session over the sessions list.
        prompt.withdraw(from: .sessions)
        let afterTheWithdraw = prompt.shown
        prompt.open(on: .agents)

        XCTAssertEqual(afterTheOtherHost, .sessions)
        XCTAssertNil(afterTheWithdraw)
        XCTAssertEqual(
            prompt.shown,
            EnrolmentPrompt.Shown(host: .agents, candidates: [.init(agentId: "desk", name: "desk")])
        )
        XCTAssertEqual(try keyring.enrolmentAskedAgents(userId: "u1"), [])
    }

    func testACloseAfterAWithdrawMarksNothingAndAChoiceMarksTheNamedComputers() throws {
        let (keyring, _, prompt) = makePrompt()
        prompt.update(agents: [agent("desk")])
        prompt.open(on: .agents)
        prompt.withdraw(from: .agents)

        prompt.close()
        let askedAfterTheWithdraw = try keyring.enrolmentAskedAgents(userId: "u1")
        prompt.open(on: .agents)
        let reopened = prompt.shown?.candidates.map(\.agentId)
        // "Not now".
        prompt.close()
        prompt.open(on: .agents)

        XCTAssertEqual(askedAfterTheWithdraw, [])
        XCTAssertEqual(reopened, ["desk"])
        XCTAssertEqual(try keyring.enrolmentAskedAgents(userId: "u1"), ["desk"])
        XCTAssertNil(prompt.shown, "a computer that was asked about gets no second prompt")
    }

    /// The way in is the same for a computer that is offline now. A computer
    /// that must update first, or never told its version, is not named.
    func testThePromptNamesOnlineAndOfflineComputersThatCanTakeADevice() {
        let (_, _, prompt) = makePrompt()
        prompt.update(agents: [
            agent("online"), agent("offline", online: false, version: 9),
            agent("old", version: 7), agent("unknown", version: nil),
        ])

        prompt.open(on: .agents)

        XCTAssertEqual(prompt.shownCandidates.map(\.agentId), ["online", "offline"])
    }

    func testAnOpenPromptDropsAComputerThatLeftOrGotItsPinAndNamesNoNewOne() throws {
        let (keyring, status, prompt) = makePrompt()
        prompt.update(agents: [agent("desk"), agent("laptop"), agent("old")])
        prompt.open(on: .agents)
        let atOpen = prompt.shownCandidates.map(\.agentId)

        // The next agent list, while the prompt is open: "old" is gone and "new" came.
        prompt.update(agents: [agent("desk"), agent("laptop"), agent("new")])
        let afterTheList = prompt.shownCandidates.map(\.agentId)
        try keyring.pinAgentKey(X25519KeyPair().publicKey, userId: "u1", agentId: "desk", replacing: false)
        status.pinChanged(agentId: "desk")

        XCTAssertEqual(atOpen, ["desk", "laptop", "old"])
        XCTAssertEqual(afterTheList, ["desk", "laptop"])
        XCTAssertEqual(prompt.shownCandidates.map(\.agentId), ["laptop"])
    }
}
