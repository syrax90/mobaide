import SwiftUI

/// What a rich answer looks like: a pie chart, bars and text in one picture.
/// The same drawing, on the same 24-unit grid, is on Android and the web
/// (`RichAnswersIcon`). Decorative: the toggle has its own label.
struct RichAnswersIcon: View {
    @Environment(\.mobaideColors) private var colors
    @ScaledMetric(relativeTo: .body) private var side: CGFloat = 28

    var body: some View {
        Canvas { context, size in
            context.scaleBy(x: size.width / 24, y: size.height / 24)
            context.fill(Self.sector(center: CGPoint(x: 8, y: 9), from: 0, to: 270), with: .color(colors.accent))
            context.fill(Self.sector(center: CGPoint(x: 9.5, y: 7.5), from: 270, to: 360), with: .color(colors.warning))
            context.fill(Self.bars, with: .color(colors.ok))
            context.fill(Self.textLines, with: .color(colors.gray))
        }
        .frame(width: side, height: side)
        .accessibilityHidden(true)
    }

    private static func sector(center: CGPoint, from start: Double, to end: Double) -> Path {
        Path { path in
            path.move(to: center)
            path.addArc(
                center: center, radius: 7,
                startAngle: .degrees(start), endAngle: .degrees(end), clockwise: false
            )
            path.closeSubpath()
        }
    }

    private static let bars = Path { path in
        path.addRect(CGRect(x: 13, y: 18, width: 3, height: 5))
        path.addRect(CGRect(x: 17, y: 14, width: 3, height: 9))
        path.addRect(CGRect(x: 21, y: 10, width: 3, height: 13))
    }

    private static let textLines = Path { path in
        path.addRect(CGRect(x: 1, y: 18, width: 10, height: 2))
        path.addRect(CGRect(x: 1, y: 21, width: 7, height: 2))
    }
}

#Preview {
    RichAnswersIcon()
}
