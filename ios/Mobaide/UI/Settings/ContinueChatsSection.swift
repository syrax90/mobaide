import Observation
import SwiftUI

/// Android `ContinueChatsCopy` and web `AgentSettingsDialog.tsx` hold the same text.
enum ContinueChatsCopy {
    static let title = "Interrupted chats"

    static let label = "Continue interrupted chats after a restart"

    static let hint = "If your computer or the Mobaide agent restarts during a turn and is back within an hour, "
        + "the chat goes on by itself. Uses tokens. A command that was cut may run again."

    static func saveFailed(_ agent: String) -> String { "Couldn’t save this setting on \(agent). Try again." }
}

/// Whether chats whose turn a restart of the agent cut continue by themselves.
/// `agent_settings.changed` keeps the value fresh in `AgentSettingsRepository`,
/// and `KeepAwakeModel.load()` probes the capability for the screen.
@MainActor
@Observable
final class ContinueChatsModel {
    /// The value being saved: the switch shows it until the agent answers.
    private(set) var saving: Bool?
    /// The agent refused or missed the last change; the switch shows its old value.
    private(set) var saveFailed = false
    let agentName: String

    @ObservationIgnored private let repository: AgentSettingsRepository

    init(container: AppContainer, agentName: String) {
        repository = container.agentSettingsRepository
        self.agentName = agentName
    }

    /// Nil hides the section: the agent has no such switch, or has not sent its value.
    var enabled: Bool? {
        guard repository.continueChatsOffered else { return nil }
        return repository.settings?.continue_interrupted_chats?.enabled
    }

    func setEnabled(_ on: Bool) {
        guard saving == nil else { return }
        saving = on
        saveFailed = false
        Task {
            do {
                try await repository.setContinueInterruptedChats(on)
            } catch {
                saveFailed = true
            }
            saving = nil
        }
    }
}

struct ContinueChatsSection: View {
    let model: ContinueChatsModel

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        if let enabled = model.enabled {
            Section {
                row(enabled)
            } header: {
                PixelSectionHeader(ContinueChatsCopy.title)
            }
            .pixelFormSection()
        }
    }

    private func row(_ enabled: Bool) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Toggle(isOn: Binding(get: { model.saving ?? enabled }, set: { model.setEnabled($0) })) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(ContinueChatsCopy.label)
                    Text(ContinueChatsCopy.hint)
                        .font(.caption)
                        .foregroundStyle(colors.textMuted)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .disabled(model.saving != nil)
            .accessibilityIdentifier("continue_chats_checkbox")
            if model.saveFailed {
                Text(ContinueChatsCopy.saveFailed(model.agentName))
                    .font(.caption)
                    .foregroundStyle(colors.danger)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityIdentifier("continue_chats_error")
            }
        }
        .padding(.vertical, 4)
        .onChange(of: model.saveFailed) { _, failed in
            if failed {
                AccessibilityNotification.Announcement(ContinueChatsCopy.saveFailed(model.agentName)).post()
            }
        }
    }
}
