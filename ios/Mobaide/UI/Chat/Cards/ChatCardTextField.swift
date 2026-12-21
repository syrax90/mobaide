import SwiftUI
import UIKit

/// The text field of a card. It is a UIKit field so that the timeline's tap,
/// which hides the keyboard, can tell a tap in the field from a tap elsewhere.
struct ChatCardTextField: UIViewRepresentable {
    @Binding var text: String
    @Binding var focused: Bool
    let label: String
    let hint: String?
    let enabled: Bool
    let textColor: UIColor

    func makeUIView(context: Context) -> ChatCardUITextField {
        let field = ChatCardUITextField()
        field.font = .preferredFont(forTextStyle: .body)
        field.adjustsFontForContentSizeCategory = true
        field.returnKeyType = .done
        field.delegate = context.coordinator
        field.addTarget(context.coordinator, action: #selector(Coordinator.changed(_:)), for: .editingChanged)
        field.setContentHuggingPriority(.defaultLow, for: .horizontal)
        field.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        field.accessibilityIdentifier = "chat-card-field"
        return field
    }

    func updateUIView(_ field: ChatCardUITextField, context: Context) {
        context.coordinator.text = $text
        context.coordinator.focused = $focused
        if field.text != text { field.text = text }
        field.isEnabled = enabled
        field.textColor = textColor
        field.accessibilityLabel = label
        field.accessibilityHint = hint
    }

    func sizeThatFits(_ proposal: ProposedViewSize, uiView: ChatCardUITextField, context: Context) -> CGSize? {
        CGSize(width: proposal.width ?? 240, height: uiView.intrinsicContentSize.height)
    }

    func makeCoordinator() -> Coordinator {
        Coordinator(text: $text, focused: $focused)
    }

    final class Coordinator: NSObject, UITextFieldDelegate {
        var text: Binding<String>
        var focused: Binding<Bool>

        init(text: Binding<String>, focused: Binding<Bool>) {
            self.text = text
            self.focused = focused
        }

        @objc func changed(_ field: UITextField) {
            text.wrappedValue = field.text ?? ""
        }

        func textFieldDidBeginEditing(_ field: UITextField) {
            focused.wrappedValue = true
        }

        func textFieldDidEndEditing(_ field: UITextField) {
            focused.wrappedValue = false
        }

        func textFieldShouldReturn(_ field: UITextField) -> Bool {
            field.resignFirstResponder()
            return true
        }
    }
}

final class ChatCardUITextField: UITextField {
    /// System uptime of the last touch that landed in a card field.
    private static var touchedAt: TimeInterval = 0

    /// True once for a tap that began in a card field: the timeline then
    /// keeps the keyboard, or the field would lose it as it gets it.
    static func takeTouch() -> Bool {
        let touched = ProcessInfo.processInfo.systemUptime - touchedAt < 1
        touchedAt = 0
        return touched
    }

    /// A scroll that began in a card field was no tap.
    static func clearTouch() {
        touchedAt = 0
    }

    override func hitTest(_ point: CGPoint, with event: UIEvent?) -> UIView? {
        let hit = super.hitTest(point, with: event)
        if hit != nil, isEnabled, event?.type == .touches {
            Self.touchedAt = ProcessInfo.processInfo.systemUptime
        }
        return hit
    }
}
