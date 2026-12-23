import SwiftUI
import UIKit

/// The text inputs of a card. They are UIKit views so that the timeline's tap,
/// which hides the keyboard, can tell a tap in a field from a tap elsewhere.
@MainActor
enum ChatCardTouch {
    /// System uptime of the last touch that landed in a card field.
    private static var touchedAt: TimeInterval = 0
    /// The card field that got the focus last.
    static weak var editor: UIView?

    static var isEditing: Bool { editor?.isFirstResponder == true }

    static func mark() {
        touchedAt = ProcessInfo.processInfo.systemUptime
    }

    /// True once for a tap that began in a card field: the timeline then
    /// keeps the keyboard, or the field would lose it as it gets it.
    static func take() -> Bool {
        let touched = ProcessInfo.processInfo.systemUptime - touchedAt < 1
        touchedAt = 0
        return touched
    }

    /// A scroll that began in a card field was no tap.
    static func clear() {
        touchedAt = 0
    }
}

/// What both text inputs share.
struct ChatCardFieldConfig {
    let label: String
    let hint: String?
    var placeholder: String?
    /// Characters the user can type.
    let limit: Int
    let enabled: Bool
    let textColor: UIColor
    let placeholderColor: UIColor
}

private extension UITextInput {
    /// False when an edit does not fit in the limit: this then puts in the part that fits.
    func takes(_ inserted: String, in range: NSRange, of text: String, limit: Int) -> Bool {
        // The word that an input method composes can get shorter; fitted cuts it.
        if markedTextRange != nil { return true }
        let fitting = ChatCardText.room(for: inserted, replacing: range, in: text, limit: limit)
        if fitting == inserted { return true }
        if !fitting.isEmpty,
           let start = position(from: beginningOfDocument, offset: range.location),
           let end = position(from: start, offset: range.length),
           let target = textRange(from: start, to: end) {
            replace(target, withText: fitting)
        }
        return false
    }

    /// The value of a field that now shows typed: an edit of old, cut to the
    /// limit. The field itself is cut only once no input method composes in
    /// it, because a cut would break the composition.
    func fitted(_ typed: String, after old: String, limit: Int) -> String {
        guard let excess = ChatCardText.excess(in: typed, after: old, limit: limit),
              let cut = Range(excess, in: typed) else { return typed }
        if markedTextRange == nil,
           let start = position(from: beginningOfDocument, offset: excess.location),
           let end = position(from: start, offset: excess.length),
           let target = textRange(from: start, to: end) {
            let caret = selectedTextRange.map { offset(from: beginningOfDocument, to: $0.end) }
            replace(target, withText: "")
            // The user can end a composition with a tap elsewhere in the field.
            if let caret,
               let kept = position(
                   from: beginningOfDocument,
                   offset: caret - min(max(caret - excess.location, 0), excess.length)
               ) {
                selectedTextRange = textRange(from: kept, to: kept)
            }
        }
        return typed.replacingCharacters(in: cut, with: "")
    }
}

/// A one-line field.
struct ChatCardTextField: UIViewRepresentable {
    @Binding var text: String
    @Binding var focused: Bool
    let config: ChatCardFieldConfig
    var keyboard: UIKeyboardType = .default
    /// Off for text that is not prose.
    var corrects = true

    func makeUIView(context: Context) -> ChatCardUITextField {
        let field = ChatCardUITextField()
        field.font = .preferredFont(forTextStyle: .body)
        field.adjustsFontForContentSizeCategory = true
        field.returnKeyType = .done
        field.keyboardType = keyboard
        if !corrects {
            field.autocorrectionType = .no
            field.autocapitalizationType = .none
        }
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
        context.coordinator.limit = config.limit
        if field.markedTextRange == nil, field.text != text { field.text = text }
        field.attributedPlaceholder = config.placeholder.map {
            NSAttributedString(string: $0, attributes: [.foregroundColor: config.placeholderColor])
        }
        field.isEnabled = config.enabled
        field.textColor = config.textColor
        field.accessibilityLabel = config.label
        field.accessibilityHint = config.hint
    }

    func sizeThatFits(_ proposal: ProposedViewSize, uiView: ChatCardUITextField, context: Context) -> CGSize? {
        CGSize(width: proposal.width ?? 240, height: uiView.intrinsicContentSize.height)
    }

    func makeCoordinator() -> Coordinator {
        Coordinator(text: $text, focused: $focused, limit: config.limit)
    }

    final class Coordinator: NSObject, UITextFieldDelegate {
        var text: Binding<String>
        var focused: Binding<Bool>
        var limit: Int

        init(text: Binding<String>, focused: Binding<Bool>, limit: Int) {
            self.text = text
            self.focused = focused
            self.limit = limit
        }

        @objc func changed(_ field: UITextField) {
            text.wrappedValue = field.fitted(field.text ?? "", after: text.wrappedValue, limit: limit)
        }

        func textField(
            _ field: UITextField, shouldChangeCharactersIn range: NSRange, replacementString string: String
        ) -> Bool {
            if field.takes(string, in: range, of: field.text ?? "", limit: limit) { return true }
            changed(field)
            return false
        }

        func textFieldDidBeginEditing(_ field: UITextField) {
            ChatCardTouch.editor = field
            focused.wrappedValue = true
        }

        func textFieldDidEndEditing(_ field: UITextField) {
            // A composition can still be open here, and no edit follows.
            field.unmarkText()
            changed(field)
            focused.wrappedValue = false
        }

        func textFieldShouldReturn(_ field: UITextField) -> Bool {
            field.resignFirstResponder()
            return true
        }
    }
}

final class ChatCardUITextField: UITextField {
    override func hitTest(_ point: CGPoint, with event: UIEvent?) -> UIView? {
        let hit = super.hitTest(point, with: event)
        if hit != nil, isEnabled, event?.type == .touches { ChatCardTouch.mark() }
        return hit
    }
}

/// A field of several lines. It grows with its text up to maxLines and then
/// scrolls inside.
struct ChatCardTextArea: UIViewRepresentable {
    @Binding var text: String
    @Binding var focused: Bool
    let config: ChatCardFieldConfig

    private static let minLines: CGFloat = 3
    private static let maxLines: CGFloat = 8

    func makeUIView(context: Context) -> ChatCardUITextView {
        let view = ChatCardUITextView()
        view.font = .preferredFont(forTextStyle: .body)
        view.adjustsFontForContentSizeCategory = true
        view.backgroundColor = .clear
        view.textContainerInset = .zero
        view.textContainer.lineFragmentPadding = 0
        view.delegate = context.coordinator
        NotificationCenter.default.addObserver(
            view,
            selector: #selector(ChatCardUITextView.revealCaret),
            name: UIResponder.keyboardDidShowNotification,
            object: nil
        )
        view.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        view.accessibilityIdentifier = "chat-card-text-area"
        return view
    }

    func updateUIView(_ view: ChatCardUITextView, context: Context) {
        context.coordinator.text = $text
        context.coordinator.focused = $focused
        context.coordinator.limit = config.limit
        if view.markedTextRange == nil, view.text != text { view.text = text }
        view.isEditable = config.enabled
        view.textColor = config.textColor
        view.accessibilityLabel = config.label
        // A text view has no placeholder of its own to read.
        let hints = [config.hint, text.isEmpty ? config.placeholder : nil].compactMap { $0 }
        view.accessibilityHint = hints.isEmpty ? nil : hints.joined(separator: ". ")
    }

    func sizeThatFits(_ proposal: ProposedViewSize, uiView: ChatCardUITextView, context: Context) -> CGSize? {
        let width = proposal.width ?? 240
        let line = uiView.font?.lineHeight ?? 20
        let content = uiView.sizeThatFits(CGSize(width: width, height: .greatestFiniteMagnitude)).height
        return CGSize(width: width, height: ceil(min(max(content, line * Self.minLines), line * Self.maxLines)))
    }

    func makeCoordinator() -> Coordinator {
        Coordinator(text: $text, focused: $focused, limit: config.limit)
    }

    final class Coordinator: NSObject, UITextViewDelegate {
        var text: Binding<String>
        var focused: Binding<Bool>
        var limit: Int

        init(text: Binding<String>, focused: Binding<Bool>, limit: Int) {
            self.text = text
            self.focused = focused
            self.limit = limit
        }

        func textViewDidChange(_ view: UITextView) {
            text.wrappedValue = view.fitted(view.text, after: text.wrappedValue, limit: limit)
            (view as? ChatCardUITextView)?.revealCaretAfterLayout()
        }

        func textView(_ view: UITextView, shouldChangeTextIn range: NSRange, replacementText string: String) -> Bool {
            if view.takes(string, in: range, of: view.text, limit: limit) { return true }
            textViewDidChange(view)
            return false
        }

        func textViewDidBeginEditing(_ view: UITextView) {
            ChatCardTouch.editor = view
            focused.wrappedValue = true
            (view as? ChatCardUITextView)?.revealCaretAfterLayout()
        }

        func textViewDidEndEditing(_ view: UITextView) {
            // A composition can still be open here, and no edit follows.
            view.unmarkText()
            textViewDidChange(view)
            focused.wrappedValue = false
        }
    }
}

final class ChatCardUITextView: UITextView {
    /// The field grows with its text only in the layout after a change.
    func revealCaretAfterLayout() {
        DispatchQueue.main.async { [weak self] in self?.revealCaret() }
    }

    /// Keeps the caret above the keyboard. The system scrolls the timeline to
    /// a one-line field, but a text view is a scroll view itself and gets no such help.
    @objc func revealCaret() {
        guard isFirstResponder, let end = selectedTextRange?.end else { return }
        var ancestor = superview
        while let view = ancestor, !(view is UIScrollView) { ancestor = view.superview }
        guard let list = ancestor as? UIScrollView else { return }
        let caret = caretRect(for: end).intersection(bounds.insetBy(dx: 0, dy: -40))
        guard !caret.isNull, !caret.isInfinite else { return }
        list.scrollRectToVisible(convert(caret.insetBy(dx: 0, dy: -16), to: list), animated: true)
    }

    override func hitTest(_ point: CGPoint, with event: UIEvent?) -> UIView? {
        let hit = super.hitTest(point, with: event)
        if hit != nil, isEditable, event?.type == .touches { ChatCardTouch.mark() }
        return hit
    }
}
