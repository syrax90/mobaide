import Foundation
import Observation

/// The workspace orders the sessions tree is saving, for the sessions panel and
/// the Sessions screen alike (Android `WorkspaceOrderSaves`). Saves run one at
/// a time, in drop order. While one runs, its agent's tree shows its order, so
/// neither the old list nor its echo snaps the rows back.
@MainActor
@Observable
final class WorkspaceOrderSaves {
    /// The order each agent's tree shows while its save runs, by agent id.
    private(set) var overrides: [String: [String]] = [:]

    @ObservationIgnored private let workspacesRepository: WorkspacesRepository
    @ObservationIgnored private let otherAgentChannels: OtherAgentChannels
    @ObservationIgnored private let connectedAgentId: @MainActor () -> String?
    @ObservationIgnored private var latest: [String: Int] = [:]
    @ObservationIgnored private var lastTicket = 0
    @ObservationIgnored private var queue: Task<Error?, Never>?

    init(
        workspacesRepository: WorkspacesRepository,
        otherAgentChannels: OtherAgentChannels,
        connectedAgentId: @escaping @MainActor () -> String?
    ) {
        self.workspacesRepository = workspacesRepository
        self.otherAgentChannels = otherAgentChannels
        self.connectedAgentId = connectedAgentId
    }

    /// Shows `names` in `agentId`'s tree at once, then saves them as that
    /// agent's whole workspace order after the saves before it. The task's
    /// value is the save's failure; it is nil when the save worked, or when a
    /// later drop on the same agent replaced it.
    @discardableResult
    func save(agentId: String, names: [String]) -> Task<Error?, Never> {
        lastTicket += 1
        let ticket = lastTicket
        latest[agentId] = ticket
        overrides[agentId] = names
        let previous = queue
        let run = Task { () async -> Error? in
            _ = await previous?.value
            guard self.latest[agentId] == ticket else { return nil }
            var failure: Error?
            do {
                try await self.write(agentId: agentId, names: names)
            } catch {
                failure = error
            }
            guard self.latest[agentId] == ticket else { return nil }
            self.latest[agentId] = nil
            self.overrides[agentId] = nil
            return failure
        }
        queue = run
        return run
    }

    /// The connected agent is read when the save runs, not when it was
    /// dropped: after a switch while it waited, the connected agent's API
    /// reaches another computer. Both calls put the answer into the agent's list.
    private func write(agentId: String, names: [String]) async throws {
        if agentId == connectedAgentId() {
            try await workspacesRepository.reorderWorkspaces(names)
        } else {
            try await otherAgentChannels.reorderWorkspaces(agentId: agentId, names: names)
        }
    }
}
