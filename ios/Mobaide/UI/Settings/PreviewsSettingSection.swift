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
    /// The computer accepts only encrypted devices, so it opens no preview
    /// whatever the switch says.
    private(set) var strictMode = false
    let agentName: String

    @ObservationIgnored private let repository: AgentSettingsRepository
    @ObservationIgnored private let agentRepository: AgentRepository
    @ObservationIgnored private let agentId: String?

    init(container: AppContainer, agentName: String) {
        repository = container.agentSettingsRepository
        agentRepository = container.agentRepository
        agentId = container.tokenStore.getAgentId()
        self.agentName = agentName
    }

    var visible: Bool { repository.offersPreviewsSetting }

    var allowed: Bool { repository.settings?.previews?.allowed == true }

    /// Follows the agent list for as long as the screen is visible.
    func observeStrictMode() async {
        for await agents in agentRepository.agents() {
            strictMode = agents.first { $0.agent_id == agentId }?.strict_mode == true
        }
    }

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
                    if let note {
                        Text(note.text)
                            .font(.caption)
                            .foregroundStyle(note.error ? colors.danger : colors.textMuted)
                            .accessibilityIdentifier("previews_setting_note")
                    }
                }
                .padding(.vertical, 4)
                .onChange(of: note?.text) { _, text in
                    if let text { AccessibilityNotification.Announcement(text).post() }
                }
            } header: {
                PixelSectionHeader(PreviewCopy.settingTitle)
            }
            .pixelFormSection()
            .task { await model.observeStrictMode() }
        }
    }

    private var note: (text: String, error: Bool)? {
        if model.saveFailed { return (PreviewCopy.allowSaveFailed(model.agentName), true) }
        return model.strictMode ? (PreviewCopy.strict, false) : nil
    }

    private var binding: Binding<Bool> {
        Binding(
            get: { model.saving ?? model.allowed },
            set: { model.setAllowed($0) }
        )
    }
}
