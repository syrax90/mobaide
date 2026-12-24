import SwiftUI

/// Runs the flows that give this device access to a computer over the screen
/// that asked for them, so that screen is still open when the access comes.
/// The root has one, and so has each full-screen cover that shows the notice.
struct SecureAccessHost: ViewModifier {
    @State private var model: AgentListModel

    private let container: AppContainer
    private let inCover: Bool

    init(container: AppContainer, inCover: Bool = false) {
        self.container = container
        self.inCover = inCover
        _model = State(initialValue: AgentListModel(container: container))
    }

    func body(content: Content) -> some View {
        content
            .onAppear {
                if inCover { container.secureChannelStatus.coverHostsAccess = true }
            }
            .onDisappear {
                guard inCover else { return }
                container.secureChannelStatus.coverHostsAccess = false
                container.secureChannelStatus.accessFlowEnded()
            }
            .onChange(of: container.secureChannelStatus.accessRequest) { _, request in
                guard container.secureChannelStatus.coverHostsAccess == inCover else { return }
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
