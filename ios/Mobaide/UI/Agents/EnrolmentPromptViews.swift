import SwiftUI

/// Shows the enrolment prompt on a home screen. `ready`: the screen is on top
/// and shows no flow, sheet or question of its own. `onFlow` runs before a
/// choice that opens a flow, for example to return to the agents list.
struct EnrolmentPromptHost: ViewModifier {
    let prompt: EnrolmentPrompt
    let host: EnrolmentPrompt.Host
    let ready: Bool
    var onFlow: () -> Void = {}

    /// SwiftUI ignores changes to an open alert, and shows no alert while
    /// another one closes. So a change of the computers or their modes closes
    /// the alert and opens it again with the new text after a short wait.
    @State private var regrouping = false

    private var canOpen: Bool {
        ready && prompt.shown == nil && !prompt.candidates.isEmpty
    }

    func body(content: Content) -> some View {
        let named = prompt.shownCandidates
        return content
            .onChange(of: canOpen, initial: true) { _, canOpen in
                if canOpen {
                    prompt.open(on: host)
                }
            }
            .onChange(of: ready) { _, ready in
                if !ready {
                    prompt.withdraw(from: host)
                }
            }
            .onDisappear { prompt.withdraw(from: host) }
            .onChange(of: named) { old, new in
                if new.isEmpty {
                    prompt.withdraw(from: host)
                } else if !old.isEmpty {
                    regrouping = true
                }
            }
            .task(id: regrouping) {
                guard regrouping else { return }
                try? await Task.sleep(for: .milliseconds(600))
                regrouping = false
            }
            .alert(
                EnrolmentPromptCopy.title,
                isPresented: Binding(
                    get: { ready && !regrouping && prompt.shown?.host == host },
                    // Only the buttons close the prompt. A dismissal by the
                    // system, under a pushed screen or for a regroup, is no choice.
                    set: { _ in }
                ),
                presenting: prompt.shown
            ) { _ in
                Button(EnrolmentPromptCopy.approve) { choose(.approveFromPhone) }
                Button(EnrolmentPromptCopy.code) {
                    choose(.code(agentId: named.count == 1 ? named.first?.agentId : nil))
                }
                Button(EnrolmentPromptCopy.notNow, role: .cancel) { prompt.close() }
            } message: { _ in
                Text(EnrolmentPromptCopy.message(
                    notEncrypted: named.filter { !$0.strict }.map(\.name),
                    strict: named.filter(\.strict).map(\.name)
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
