import SwiftUI

/// "Rich answers (beta)": the agent can add cards to its answers in this chat
/// session. Its own section, because it is not one of the "Open sessions in" choices.
struct RichAnswersSection: View {
    @Binding var isOn: Bool

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        Section {
            Toggle(isOn: $isOn) {
                HStack(spacing: 10) {
                    RichAnswersIcon()
                    Text("Rich answers (beta)")
                }
            }
            .accessibilityIdentifier("rich_answers_toggle")
            Text("The agent can add cards with figures, choices and buttons to its answers.")
                .font(.footnote)
                .foregroundStyle(colors.textMuted)
        }
    }
}
