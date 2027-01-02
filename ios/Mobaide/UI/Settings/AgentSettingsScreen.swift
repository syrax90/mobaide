import SwiftUI

/// The settings of the connected agent (Android `AgentSettingsScreen`, web
/// `AgentSettingsDialog` and `VoiceSettingsDialog`), opened from the agent's
/// Settings action in My Agents: encryption, devices, previews, keep awake,
/// interrupted chats, voice input and the Antigravity Gemini API key.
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
    @State private var continueChats: ContinueChatsModel
    private let container: AppContainer

    init(container: AppContainer) {
        self.container = container
        _voice = State(initialValue: VoiceInputModel(container: container, sessionId: nil))
        let keepAwake = KeepAwakeModel(container: container)
        _keepAwake = State(initialValue: keepAwake)
        _antigravity = State(initialValue: AntigravityKeyModel(container: container, agentName: keepAwake.agentName))
        _previews = State(initialValue: PreviewsSettingModel(container: container, agentName: keepAwake.agentName))
        _continueChats = State(initialValue: ContinueChatsModel(container: container, agentName: keepAwake.agentName))
    }

    var body: some View {
        List {
            SecureChannelSection(container: container)
            // No setting of a computer can be read while this device has no access to it.
            if container.connectedAgentSecureBlock == nil {
                SecureDevicesSection(container: container)
                PreviewsSettingSection(model: previews)
                KeepAwakeSection(model: keepAwake)
                ContinueChatsSection(model: continueChats)
                VoiceSettingsSection(voice: voice)
                AntigravityKeySection(model: antigravity)
            }
        }
        .pixelForm()
        .navigationTitle(title)
        .navigationBarTitleDisplayMode(.inline)
        .task(id: previews.visible) { await previews.observe() }
    }

    private var title: String {
        keepAwake.agentName == VoiceInputModel.defaultAgentName ? "Agent settings" : "Settings · \(keepAwake.agentName)"
    }
}
