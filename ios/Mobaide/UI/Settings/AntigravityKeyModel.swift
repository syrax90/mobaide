import Foundation
import Observation

/// The Gemini API key for Antigravity on the connected agent. The status lives
/// in `AgentSettingsRepository` (kept fresh by `agent_settings.changed`);
/// `KeepAwakeModel.load()` probes the capability for both sections. The key
/// is passed straight to the request and never stored here.
@MainActor
@Observable
final class AntigravityKeyModel {
    /// The switches the section shows, in order.
    static let useForOrder = [
        AntigravityKeyStatus.useForChat,
        AntigravityKeyStatus.useForTerminal,
        AntigravityKeyStatus.useForAutoScan,
        AntigravityKeyStatus.useForVoiceCleanup,
    ]

    private(set) var savingKey = false
    private(set) var removingKey = false
    /// The set being saved: the switches show it until the agent answers.
    private(set) var pendingUseFor: [String]?
    private(set) var error: String?
    /// The agent's note after a key save (saved without a check).
    private(set) var note: String?
    let agentName: String

    @ObservationIgnored private let repository: AgentSettingsRepository

    init(container: AppContainer, agentName: String) {
        repository = container.agentSettingsRepository
        self.agentName = agentName
    }

    /// Nil hides the section: no capability, no `antigravity` CLI, or an
    /// agent without the key store.
    var status: AntigravityKeyStatus? {
        guard repository.antigravityKeyOffered else { return nil }
        return repository.settings?.antigravity
    }

    var busy: Bool { savingKey || removingKey || pendingUseFor != nil }

    func isOn(_ useFor: String) -> Bool {
        (pendingUseFor ?? status?.use_for ?? []).contains(useFor)
    }

    /// True when the agent saved the key; the caller then clears its field.
    func saveKey(_ apiKey: String) async -> Bool {
        let trimmed = apiKey.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !busy, !trimmed.isEmpty else { return false }
        savingKey = true
        error = nil
        note = nil
        defer { savingKey = false }
        do {
            let answer = try await repository.saveAntigravityKey(trimmed)
            note = answer.note
            return true
        } catch {
            self.error = message(for: error)
            return false
        }
    }

    func removeKey() {
        guard !busy else { return }
        removingKey = true
        error = nil
        note = nil
        Task {
            do {
                try await repository.removeAntigravityKey()
            } catch {
                self.error = message(for: error)
            }
            removingKey = false
        }
    }

    /// Sends the full set; a value this client does not know stays as it is.
    func setUseFor(_ useFor: String, on: Bool) {
        guard !busy, let current = status?.use_for else { return }
        var next = current.filter { $0 != useFor }
        if on { next.append(useFor) }
        pendingUseFor = next
        error = nil
        Task {
            do {
                try await repository.setAntigravityUseFor(next)
            } catch {
                self.error = message(for: error)
            }
            pendingUseFor = nil
        }
    }

    func clearMessages() {
        error = nil
        note = nil
    }

    private func message(for error: any Error) -> String {
        if let apiError = error as? APIError,
           let message = SessionGitDetail.parse(apiError.errorBody)?.message,
           !message.isEmpty {
            return message
        }
        return AntigravityKeyCopy.saveFailed(agentName)
    }
}
