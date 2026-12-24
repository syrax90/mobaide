import SwiftUI

/// The settings of the connected agent (Android `AgentSettingsScreen`, web
/// `AgentSettingsDialog` and `VoiceSettingsDialog`), opened from the agent's
/// Settings action in My Agents: encryption, voice input, keep awake, previews
/// and the Antigravity Gemini API key.
struct AgentSettingsScreen: View {
    @Environment(\.appContainer) private var container

    var body: some View {
        if let container {
            AgentSettingsContent(container: container)
        }
    }
}

private struct AgentSettingsContent: View {
    @State private var voice: VoiceInputModel
    @State private var keepAwake: KeepAwakeModel
    @State private var antigravity: AntigravityKeyModel
    @State private var previews: PreviewsSettingModel
    private let container: AppContainer

    init(container: AppContainer) {
        self.container = container
        _voice = State(initialValue: VoiceInputModel(container: container, sessionId: nil))
        let keepAwake = KeepAwakeModel(container: container)
        _keepAwake = State(initialValue: keepAwake)
        _antigravity = State(initialValue: AntigravityKeyModel(container: container, agentName: keepAwake.agentName))
        _previews = State(initialValue: PreviewsSettingModel(container: container, agentName: keepAwake.agentName))
    }

    var body: some View {
        List {
            SecureChannelSection(container: container)
            // No setting of a computer can be read while this device has no access to it.
            if container.connectedAgentSecureBlock == nil {
                SecureDevicesSection(container: container)
                VoiceSettingsSection(voice: voice)
                KeepAwakeSection(model: keepAwake)
                PreviewsSettingSection(model: previews)
                AntigravityKeySection(model: antigravity)
            }
        }
        .pixelForm()
        .navigationTitle(title)
        .navigationBarTitleDisplayMode(.inline)
    }

    private var title: String {
        keepAwake.agentName == VoiceInputModel.defaultAgentName ? "Agent settings" : "Settings · \(keepAwake.agentName)"
    }
}
