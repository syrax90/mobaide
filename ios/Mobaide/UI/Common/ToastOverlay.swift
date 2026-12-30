import SwiftUI

/// One transient bottom message (Android Snackbar stand-in). The fresh `id`
/// makes consecutive identical texts distinct, so re-emitting the same error
/// still re-triggers the toast (SharedFlow-channel parity).
struct ToastMessage: Equatable {
    let id: UUID
    let text: String
    /// Web `.toast-success` / `.toast-error`: recolours text and ring. `nil`
    /// is the informational default.
    let tone: PixelTone?
    /// Shows a close button and no timeout, for a text the user must act on.
    let staysUntilDismissed: Bool

    init(text: String, tone: PixelTone? = nil, staysUntilDismissed: Bool = false) {
        self.id = UUID()
        self.text = text
        self.tone = tone
        self.staysUntilDismissed = staysUntilDismissed
    }
}

extension View {
    func toast(_ message: Binding<ToastMessage?>) -> some View {
        modifier(ToastModifier(message: message))
    }
}

/// Web `.toast`: a `surface` plate on a hard black shadow that pops in with no
/// easing (the web's `steps(2)` entry is two frames long).
private struct ToastModifier: ViewModifier {
    @Binding var message: ToastMessage?

    @Environment(\.mobaideColors) private var colors

    func body(content: Content) -> some View {
        content
            .overlay(alignment: .bottom) {
                if let message {
                    HStack(spacing: 12) {
                        Text(message.text)
                            .font(.footnote)
                            .frame(maxWidth: .infinity, alignment: .leading)
                        if message.staysUntilDismissed {
                            Button {
                                self.message = nil
                            } label: {
                                Image(systemName: "xmark")
                                    .frame(width: 44, height: 44)
                                    .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                            .accessibilityLabel("Dismiss")
                        }
                    }
                    .foregroundStyle(message.tone.map(colors.color) ?? colors.text)
                    .padding(EdgeInsets(top: 10, leading: 14, bottom: 10, trailing: 14))
                    .background(colors.surface)
                    .pixelRing(message.tone.map(colors.ring) ?? colors.rule)
                    .pixelShadow(MobaideColorScheme.modalShadow)
                    .padding(.horizontal, 24)
                    .padding(.bottom, 16)
                    .accessibilityAddTraits(.updatesFrequently)
                    // Scoped to the toast: on `content` it would silence
                    // every animation in the screen underneath.
                    .transition(.identity)
                    .transaction { $0.animation = nil }
                }
            }
            .task(id: message?.id) {
                guard let message, !message.staysUntilDismissed else { return }
                try? await Task.sleep(for: .seconds(3))
                if !Task.isCancelled {
                    self.message = nil
                }
            }
    }
}
