import XCTest
@testable import Mobaide

/// The prompt of a device without a key (PROTOCOL.md "Prompt for a device
/// without a key"): while it is open, a computer whose mode changes moves to
/// the other group, and a new computer waits for the next prompt. Only a
/// choice marks the named computers as asked: a prompt that the app withdraws
/// opens again on the next home screen.
@MainActor
final class EnrolmentPromptTests: XCTestCase {
    private func agent(_ agentId: String, strict: Bool) -> AgentSummaryResponse {
        AgentSummaryResponse(
            agent_id: agentId, name: agentId, online: true, created_at: "t", last_seen_at: nil,
            agent_protocol_version: 8, strict_mode: strict
        )
    }

    /// A prompt for user "u1", who has a device key and no asked computers.
    private func makePrompt() -> (keyring: SecureChannelKeyring, prompt: EnrolmentPrompt) {
        StubURLProtocol.reset()
        let harness = AgentHarness()
        let keyring = SecureChannelKeyring(
            keychain: InMemoryKeychainStore(accessibility: .afterFirstUnlockThisDeviceOnly),
            userIdentityStore: harness.session.userIdentityStore
        )
        XCTAssertTrue(keyring.ensureDeviceKey(userId: "u1"))
        let status = SecureChannelStatus(keyring: keyring, isAgentOnline: { _ in true })
        status.refresh()
        return (keyring, EnrolmentPrompt(keyring: keyring, status: status))
    }

    func testAWithdrawnPromptMarksNothingAndOpensAgainAndAWithdrawFromTheOtherHostDoesNothing() throws {
        let (keyring, prompt) = makePrompt()
        prompt.update(agents: [agent("desk", strict: false)])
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
            EnrolmentPrompt.Shown(host: .agents, candidates: [.init(agentId: "desk", name: "desk", strict: false)])
        )
        XCTAssertEqual(try keyring.enrolmentAskedAgents(userId: "u1"), [])
    }

    func testACloseAfterAWithdrawMarksNothingAndAChoiceMarksTheNamedComputers() throws {
        let (keyring, prompt) = makePrompt()
        prompt.update(agents: [agent("desk", strict: false)])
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

    func testAnOpenPromptMovesAComputerWhoseModeChangedDropsOneThatLeftAndNamesNoNewOne() {
        StubURLProtocol.reset()
        let harness = AgentHarness()
        let keyring = SecureChannelKeyring(
            keychain: InMemoryKeychainStore(accessibility: .afterFirstUnlockThisDeviceOnly),
            userIdentityStore: harness.session.userIdentityStore
        )
        XCTAssertTrue(keyring.ensureDeviceKey(userId: "u1"))
        let status = SecureChannelStatus(keyring: keyring, isAgentOnline: { _ in true })
        status.refresh()
        let prompt = EnrolmentPrompt(keyring: keyring, status: status)
        prompt.update(agents: [agent("desk", strict: false), agent("laptop", strict: true), agent("old", strict: false)])
        prompt.open(on: .agents)
        let atOpen = prompt.shownCandidates.map { "\($0.agentId):\($0.strict)" }

        // The next agent list, while the prompt is open: "old" is gone and "new" came.
        let next = [agent("desk", strict: true), agent("laptop", strict: false), agent("new", strict: true)]
        status.setStrictHints(Set(next.filter(\.strict_mode).map(\.agent_id)))
        prompt.update(agents: next)

        XCTAssertEqual(atOpen, ["desk:false", "laptop:true", "old:false"])
        XCTAssertEqual(
            prompt.shownCandidates.map { "\($0.agentId):\($0.strict)" },
            ["desk:true", "laptop:false"]
        )
    }

    /// PROTOCOL.md "The list hint": a computer that refused this device and
    /// whose hint goes left strict mode, so it no longer reads as refusing. A
    /// refusal with no change of the hint stays.
    func testAHintThatGoesEndsTheRefusalThatTheStatusShows() async {
        StubURLProtocol.reset()
        let harness = AgentHarness()
        let keyring = SecureChannelKeyring(
            keychain: InMemoryKeychainStore(accessibility: .afterFirstUnlockThisDeviceOnly),
            userIdentityStore: harness.session.userIdentityStore
        )
        XCTAssertTrue(keyring.ensureDeviceKey(userId: "u1"))
        let status = SecureChannelStatus(keyring: keyring, isAgentOnline: { _ in true })
        let reporter = SecureChannelReporter()
        status.start(reports: reporter.reports, authStates: AsyncStream.makeStream(of: AuthState.self).stream)
        status.refresh()
        status.setStrictHints(["desk"])
        reporter.report(.secureChannelRequired(agentId: "desk"))
        reporter.report(.secureChannelRequired(agentId: "laptop"))
        await waitUntil { status.encryptedOnlyAgents == ["desk", "laptop"] }
        let prompt = EnrolmentPrompt(keyring: keyring, status: status)
        prompt.update(agents: [agent("desk", strict: true), agent("laptop", strict: false)])
        prompt.open(on: .agents)
        let atOpen = prompt.shownCandidates.map { "\($0.agentId):\($0.strict)" }

        // The next agent list: the relay says that "desk" left strict mode.
        status.setStrictHints([])
        prompt.update(agents: [agent("desk", strict: false), agent("laptop", strict: false)])

        XCTAssertEqual(atOpen, ["desk:true", "laptop:true"])
        XCTAssertEqual(status.state(agentId: "desk", protocolVersion: 8), .notEncrypted)
        XCTAssertEqual(status.state(agentId: "laptop", protocolVersion: 8), .encryptedOnly)
        XCTAssertEqual(prompt.shownCandidates.map { "\($0.agentId):\($0.strict)" }, ["desk:false", "laptop:true"])
    }
}
