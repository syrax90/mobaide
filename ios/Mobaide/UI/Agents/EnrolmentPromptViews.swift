import SwiftUI

/// Shows the enrolment prompt on a home screen. `ready`: the screen is on top
/// and shows no flow, sheet or question of its own. `onFlow` runs before a
/// choice that opens a flow, for example to return to the agents list.
struct EnrolmentPromptHost: ViewModifier {
    let prompt: EnrolmentPrompt
    let host: EnrolmentPrompt.Host
    let ready: Bool
    var onFlow: () -> Void = {}

    private var canOpen: Bool {
        ready && prompt.shown == nil && !prompt.candidates.isEmpty
    }

    func body(content: Content) -> some View {
        content
            .onChange(of: canOpen, initial: true) { _, canOpen in
                if canOpen {
                    prompt.open(on: host)
                }
            }
            .alert(
                EnrolmentPromptCopy.title,
                isPresented: Binding(
                    get: { prompt.shown?.host == host },
                    set: { if !$0 { prompt.close() } }
                ),
                presenting: prompt.shown
            ) { shown in
                Button(EnrolmentPromptCopy.approve) { choose(.approveFromPhone) }
                Button(EnrolmentPromptCopy.code) {
                    choose(.code(agentId: shown.candidates.count == 1 ? shown.candidates.first?.agentId : nil))
                }
                Button(EnrolmentPromptCopy.notNow, role: .cancel) { prompt.close() }
            } message: { shown in
                Text(EnrolmentPromptCopy.message(
                    notEncrypted: shown.candidates.filter { !$0.strict }.map(\.name),
                    strict: shown.candidates.filter(\.strict).map(\.name)
                ))
            }
    }

    private func choose(_ flow: EnrolmentPrompt.Flow) {
        onFlow()
        prompt.close(choosing: flow)
    }
}

extension View {
    func enrolmentPrompt(
        _ prompt: EnrolmentPrompt,
        on host: EnrolmentPrompt.Host,
        ready: Bool,
        onFlow: @escaping () -> Void = {}
    ) -> some View {
        modifier(EnrolmentPromptHost(prompt: prompt, host: host, ready: ready, onFlow: onFlow))
    }
}
