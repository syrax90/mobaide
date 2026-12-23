import SwiftUI

/// Runs the flows that give this device access to a computer over the screen
/// that asked for them, so that screen is still open when the access comes.
struct SecureAccessHost: ViewModifier {
    @State private var model: AgentListModel

    private let container: AppContainer

    init(container: AppContainer) {
        self.container = container
        _model = State(initialValue: AgentListModel(container: container))
    }

    func body(content: Content) -> some View {
        content
            .onChange(of: container.secureChannelStatus.accessRequest) { _, request in
                switch request {
                case .approval:
                    model.startApprovalFromPhone()
                case .secure(let agentId):
                    model.startSecure(container.agentRepository.agent(id: agentId))
                case nil:
                    model.dismissPairing()
                }
            }
            .sheet(isPresented: $model.pairingSheetPresented, onDismiss: {
                model.resetPairing()
                container.secureChannelStatus.accessFlowEnded()
            }) {
                PairingSheet(model: model)
            }
    }
}
