import SwiftUI

/// The paste box of the pairing screens (decision D10): a pairing code, an
/// enrolment code or a pairing link as text, or an approval code. The text
/// takes the same path as a scanned code. The field is cleared once the text
/// is used, because a code holds a secret.
struct CodePasteBox: View {
    let onSubmit: (String) -> Void
    var takesFocus = false

    @State private var text = ""
    @FocusState private var focused: Bool
    @Environment(\.mobaideColors) private var colors

    static let label = "Or paste a code"
    static let placeholder = "MOBA2|…, MOBAE|… or a pairing link"
    static let use = "Use code"

    private var trimmed: String { text.trimmingCharacters(in: .whitespacesAndNewlines) }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(Self.label)
                .sectionHeading()
            HStack(spacing: 8) {
                TextField(Self.placeholder, text: $text)
                    .font(MobaideTypography.code)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    .keyboardType(.asciiCapable)
                    .submitLabel(.go)
                    .focused($focused)
                    .onSubmit(submit)
                    .pixelField(isFocused: focused)
                    .accessibilityIdentifier("pairing_paste_field")
                Button(Self.use, action: submit)
                    .buttonStyle(.pixelSmallPrimary)
                    .disabled(trimmed.isEmpty)
                    .accessibilityIdentifier("pairing_paste_submit")
            }
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(colors.surface)
        .onAppear {
            if takesFocus { focused = true }
        }
    }

    private func submit() {
        let value = trimmed
        guard !value.isEmpty else { return }
        text = ""
        focused = false
        onSubmit(value)
    }
}
