import SwiftUI

/// Reports a user scroll: its start, and its end once any fling has stopped
/// (iOS 18 scroll phases). iOS 17 has no phases: a drag stands in, flagged as
/// a possible fling. Without `dragFallback` iOS 17 reports nothing, since that
/// drag would beat an ancestor's drag, such as a drawer's swipe to close.
struct UserScrollPhase: ViewModifier {
    let onStart: () -> Void
    let onEnd: (_ flung: Bool) -> Void
    var dragFallback = true

    func body(content: Content) -> some View {
        if #available(iOS 18.0, *) {
            content.onScrollPhaseChange { old, new in
                let wasUser = Self.isUser(old)
                let isUser = Self.isUser(new)
                if isUser, !wasUser {
                    onStart()
                } else if wasUser, !isUser {
                    onEnd(false)
                }
            }
        } else if dragFallback {
            content.simultaneousGesture(
                DragGesture(minimumDistance: 6)
                    .onChanged { _ in onStart() }
                    .onEnded { _ in onEnd(true) }
            )
        } else {
            content
        }
    }

    @available(iOS 18.0, *)
    private static func isUser(_ phase: ScrollPhase) -> Bool {
        switch phase {
        case .tracking, .interacting, .decelerating: return true
        default: return false
        }
    }
}
