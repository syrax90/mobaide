import SwiftUI

/// The settings of the connected agent (Android `AgentSettingsScreen`, web
/// `AgentSettingsDialog` and `VoiceSettingsDialog`), opened from the agent's
/// Settings action in My Agents: voice input and keep awake.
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

    init(container: AppContainer) {
        _voice = State(initialValue: VoiceInputModel(container: container, sessionId: nil))
        _keepAwake = State(initialValue: KeepAwakeModel(container: container))
    }

    var body: some View {
        List {
            VoiceSettingsSection(voice: voice)
            KeepAwakeSection(model: keepAwake)
        }
        .pixelForm()
        .navigationTitle(title)
        .navigationBarTitleDisplayMode(.inline)
    }

    private var title: String {
        keepAwake.agentName == VoiceInputModel.defaultAgentName ? "Agent settings" : "Settings · \(keepAwake.agentName)"
    }
}
