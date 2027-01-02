import SwiftUI

/// A left drawer over the host's content: a scrim plus a panel that slides in
/// from the leading edge. The host owns `isOpen`; `dragTranslation` is the
/// live finger offset of an edge pan the host runs (nil when idle), so the
/// panel follows the finger before the open decision is made. Dragging the
/// open panel leftwards closes it, unless `swipeToClose` is off (a panel whose
/// rows drag, such as the sessions panel's reorder view): then the scrim tap
/// and the panel's own buttons close it.
struct SideDrawer<Panel: View>: View {
    @Binding var isOpen: Bool
    let dragTranslation: CGFloat?
    var width: CGFloat = SideDrawer.defaultWidth
    var swipeToClose = true
    @ViewBuilder let panel: () -> Panel

    static var defaultWidth: CGFloat { 300 }

    @Environment(\.mobaideColors) private var colors
    /// The drag on the open panel. Its first move decides `closing`, so a
    /// scroll of the panel's list never moves the panel.
    @GestureState private var closeDrag: (closing: Bool, width: CGFloat)?
    /// The same decision for `onEnded`, which runs after `closeDrag` is reset.
    /// Keyed by the drag's start: a cancelled drag never reaches `onEnded`.
    @State private var firstMove: (start: CGPoint, leftward: Bool)?

    /// Horizontal offset of the panel: 0 fully open, `-width` fully hidden.
    private var offset: CGFloat {
        if let dragTranslation {
            return min(0, -width + max(0, dragTranslation))
        }
        return isOpen ? closeDrag?.width ?? 0 : -width
    }

    private var progress: CGFloat { (width + offset) / width }

    var body: some View {
        ZStack(alignment: .leading) {
            if progress > 0 {
                colors.scrim
                    .opacity(Double(progress))
                    .ignoresSafeArea()
                    .onTapGesture { isOpen = false }
                    .accessibilityHidden(true)
            }
            panel()
                // Cancels the row under the finger: it would fire on release.
                .disabled(closeDrag?.closing == true)
                .frame(width: width)
                .frame(maxHeight: .infinity)
                .background(colors.bg)
                .overlay(alignment: .trailing) {
                    Rectangle().fill(colors.surface2).frame(width: PixelMetrics.ring)
                }
                .offset(x: offset)
                // Simultaneous: a plain gesture loses to the rows' buttons, and
                // a high-priority one stops the list from scrolling.
                .simultaneousGesture(closeGesture, isEnabled: swipeToClose)
                .accessibilityHidden(progress == 0)
                // The hidden panel stays built: its rows must not animate.
                .environment(\.pixelMotionPaused, progress == 0)
        }
        // Fill the host and pin to its leading edge: a parent that centres
        // its children would otherwise place the hidden panel half on screen.
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .leading)
        .allowsHitTesting(isOpen || dragTranslation != nil)
        .animation(.easeOut(duration: 0.2), value: isOpen)
        .animation(.easeOut(duration: 0.2), value: dragTranslation == nil)
    }

    private var closeGesture: some Gesture {
        DragGesture(minimumDistance: 10)
            .updating($closeDrag) { value, drag, _ in
                let closing = drag?.closing ?? Self.isLeftward(value.translation)
                drag = (closing, closing ? min(0, value.translation.width) : 0)
            }
            .onChanged { value in
                guard firstMove?.start != value.startLocation else { return }
                firstMove = (value.startLocation, Self.isLeftward(value.translation))
            }
            .onEnded { value in
                let closing = firstMove?.start == value.startLocation && firstMove?.leftward == true
                firstMove = nil
                guard isOpen, closing else { return }
                let shouldClose = value.translation.width < -width / 3
                    || value.predictedEndTranslation.width < -width / 2
                if shouldClose { isOpen = false }
            }
    }

    private static func isLeftward(_ translation: CGSize) -> Bool {
        -translation.width > abs(translation.height)
    }

    /// Whether an edge pan that ended at `translation` with `velocity` opens
    /// the drawer: a third of the way, or a flick.
    static func shouldOpen(translation: CGFloat, velocity: CGFloat, width: CGFloat = defaultWidth) -> Bool {
        translation > width / 3 || (translation > 20 && velocity > 300)
    }
}
