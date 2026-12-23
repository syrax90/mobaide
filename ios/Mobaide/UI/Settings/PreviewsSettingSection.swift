import Observation
import SwiftUI

/// "Allow previews" for the connected agent (Android `PreviewsSettingViewModel`).
/// The value lives in `AgentSettingsRepository`, which `agent_settings.changed`
/// keeps fresh; `KeepAwakeModel.load()` probes the capability for the screen.
@MainActor
@Observable
final class PreviewsSettingModel {
    /// The value being saved: the switch shows it until the agent answers.
    private(set) var saving: Bool?
    private(set) var saveFailed = false
    let agentName: String

    @ObservationIgnored private let repository: AgentSettingsRepository

    init(repository: AgentSettingsRepository, agentName: String) {
        self.repository = repository
        self.agentName = agentName
    }

    convenience init(container: AppContainer, agentName: String) {
        self.init(repository: container.agentSettingsRepository, agentName: agentName)
    }

    /// The agent has the switch and has sent its value.
    var visible: Bool { repository.previewsSettingOffered && repository.settings?.previews != nil }

    var allowed: Bool { repository.settings?.previews?.allowed == true }

    func setAllowed(_ on: Bool) {
        guard saving == nil else { return }
        saving = on
        saveFailed = false
        Task {
            do {
                try await repository.setPreviewsAllowed(on)
            } catch {
                saveFailed = true
            }
            saving = nil
        }
    }
}

/// "Allow previews" (Android `PreviewsSettingSection`, web `AgentSettingsDialog`).
struct PreviewsSettingSection: View {
    let model: PreviewsSettingModel

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        if model.visible {
            Section {
                VStack(alignment: .leading, spacing: 6) {
                    Toggle(isOn: binding) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(PreviewCopy.allowLabel)
                            Text(PreviewCopy.allowHint(model.agentName))
                                .font(.caption)
                                .foregroundStyle(colors.textMuted)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                    .disabled(model.saving != nil)
                    .accessibilityIdentifier("previews_setting_checkbox")
                    if let error = errorText {
                        Text(error)
                            .font(.caption)
                            .foregroundStyle(colors.danger)
                            .accessibilityIdentifier("previews_setting_error")
                    }
                }
                .padding(.vertical, 4)
                .onChange(of: errorText) { _, text in
                    if let text { AccessibilityNotification.Announcement(text).post() }
                }
            } header: {
                PixelSectionHeader(PreviewCopy.settingTitle)
            }
            .pixelFormSection()
        }
    }

    private var errorText: String? {
        model.saveFailed ? PreviewCopy.allowSaveFailed(model.agentName) : nil
    }

    private var binding: Binding<Bool> {
        Binding(
            get: { model.saving ?? model.allowed },
            set: { model.setAllowed($0) }
        )
    }
}
