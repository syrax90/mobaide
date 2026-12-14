import Foundation
@testable import Mobaide

/// Records `AttentionPresenting` calls for coordinator/reconcile assertions
/// (NSLock-guarded, mirroring `RecordingAgentStatusApplier`).
final class FakeAttentionPresenter: AttentionPresenting, @unchecked Sendable {
    private let lock = NSLock()
    private var postedStorage: [SessionResponse] = []
    private var postedAgentIdsStorage: [String?] = []
    private var postedOtherStorage: [SessionAttentionUserEvent] = []
    private var removedStorage: [String] = []
    private var removedOtherStorage: [OtherAlert] = []
    private var removedAgentsStorage: [String?] = []
    private var authRequestStorage = 0
    private var removeAllStorage = 0
    private var deliveredStorage: [DeliveredAlert]
    private var postSucceedsFlag: Bool
    private var otherPostGate: AsyncGate?

    /// `delivered` ids name no agent: alerts of the connected agent.
    init(delivered: Set<String> = [], postSucceeds: Bool = true) {
        deliveredStorage = Self.unclaimed(delivered)
        postSucceedsFlag = postSucceeds
    }

    var posted: [SessionResponse] { lock.withLock { postedStorage } }
    var postedIds: [String] { lock.withLock { postedStorage.map(\.session_id) } }
    /// The `agentId` each connected-agent `post` named, in call order.
    var postedAgentIds: [String?] { lock.withLock { postedAgentIdsStorage } }
    /// Other computers' attention, in call order.
    var postedOther: [SessionAttentionUserEvent] { lock.withLock { postedOtherStorage } }
    var removed: [String] { lock.withLock { removedStorage } }
    /// Each `removeAlert(sessionId:ofAgent:)`, in call order.
    var removedOther: [OtherAlert] { lock.withLock { removedOtherStorage } }
    /// The agent of each `removeAlerts(ofAgent:)`, in call order.
    var removedAgents: [String?] { lock.withLock { removedAgentsStorage } }
    var authRequestCount: Int { lock.withLock { authRequestStorage } }
    var removeAllCount: Int { lock.withLock { removeAllStorage } }

    /// Overwrite the reported delivered set (used to simulate a live post
    /// interleaving during `reconcile()`'s snapshot await).
    func setDelivered(_ ids: Set<String>) {
        lock.withLock { deliveredStorage = Self.unclaimed(ids) }
    }

    /// Overwrite the reported delivered alerts, with their agent and reason.
    func setDeliveredAlerts(_ alerts: [DeliveredAlert]) {
        lock.withLock { deliveredStorage = alerts }
    }

    /// Report every subsequent `post` as dropped, mirroring the live
    /// presenter's unmapped-content / undecided-authorization / teardown
    /// returns — the attempt is still recorded in `posted`.
    func setPostSucceeds(_ succeeds: Bool) {
        lock.withLock { postSucceedsFlag = succeeds }
    }

    /// Hold every later other-computer `post` until `gate` opens, so a
    /// test can change the auth state while the caller is suspended there.
    /// The attempt is recorded in `postedOther` before the wait.
    func setOtherPostGate(_ gate: AsyncGate?) {
        lock.withLock { otherPostGate = gate }
    }

    func post(_ session: SessionResponse, agentId: String?) async -> Bool {
        lock.withLock {
            postedStorage.append(session)
            postedAgentIdsStorage.append(agentId)
            return postSucceedsFlag
        }
    }

    func post(_ event: SessionAttentionUserEvent) async -> Bool {
        let gate = lock.withLock { () -> AsyncGate? in
            postedOtherStorage.append(event)
            return otherPostGate
        }
        await gate?.wait()
        return lock.withLock { postSucceedsFlag }
    }

    func remove(sessionId: String) {
        lock.withLock { removedStorage.append(sessionId) }
    }

    func removeAlert(sessionId: String, ofAgent agentId: String) async {
        lock.withLock { removedOtherStorage.append(OtherAlert(agentId: agentId, sessionId: sessionId)) }
    }

    func deliveredAlerts() async -> [DeliveredAlert] {
        lock.withLock { deliveredStorage }
    }

    func requestAuthorization() {
        lock.withLock { authRequestStorage += 1 }
    }

    func removeAlerts(ofAgent agentId: String?) {
        lock.withLock { removedAgentsStorage.append(agentId) }
    }

    func removeAll() {
        lock.withLock { removeAllStorage += 1 }
    }

    private static func unclaimed(_ ids: Set<String>) -> [DeliveredAlert] {
        ids.sorted().map {
            DeliveredAlert(sessionId: $0, agentId: nil, reason: nil, exitReason: nil, requestId: nil)
        }
    }
}

/// One alert of another computer, as `removeAlert(sessionId:ofAgent:)` names it.
struct OtherAlert: Equatable {
    let agentId: String
    let sessionId: String
}

/// Builds a `SessionResponse` for notification/display tests (the wire
/// model's memberwise init defaults only `kind_label` — every other field
/// is required).
func makeSessionResponse(
    id: String = "s1",
    attention: String? = nil,
    title: String? = nil,
    workspaceName: String? = nil,
    exitReason: String? = nil,
    state: String = "running",
    kind: SessionKind = .claude,
    kindLabel: String? = nil,
    activity: String? = nil,
    attentionRequest: AttentionRequest? = nil,
    cwd: String? = nil,
    worktreeWorkspace: String? = nil
) -> SessionResponse {
    SessionResponse(
        session_id: id,
        state: state,
        created_at: "2026-01-01T00:00:00Z",
        pid: nil,
        command: [],
        cwd: cwd,
        title: title,
        workspace_name: workspaceName,
        kind: kind,
        kind_label: kindLabel,
        attention: attention,
        exit_reason: exitReason,
        activity: activity,
        worktree_workspace: worktreeWorkspace,
        attention_request: attentionRequest
    )
}

/// Builds a `session.attention` user event of another computer.
func makeOtherAttention(
    agentId: String = "agent-2",
    sessionId: String = "s9",
    reason: String = "turn_finished",
    exitReason: String? = nil,
    requestId: String? = nil
) -> SessionAttentionUserEvent {
    SessionAttentionUserEvent(
        session_id: sessionId,
        reason: reason,
        agent_id: agentId,
        exit_reason: exitReason,
        request_id: requestId
    )
}
