import SwiftUI

/// The fold chevron of a tree node. nil: the node does not fold, and the
/// space keeps the names aligned.
struct TreeChevron: View {
    let expanded: Bool?

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        Image(systemName: expanded == true ? "chevron.down" : "chevron.right")
            .font(.caption.weight(.semibold))
            .foregroundStyle(colors.textMuted)
            .frame(width: 14)
            .opacity(expanded == nil ? 0 : 1)
            .accessibilityHidden(true)
    }
}

/// The "+" that starts a session on a tree node.
struct TreeAddButton: View {
    let label: String
    let identifier: String
    let action: () -> Void

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        Button(action: action) {
            Image(systemName: "plus")
                .font(.system(size: 15, weight: .semibold))
                .foregroundStyle(colors.accent)
                .frame(width: 44, height: 44)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(label)
        .accessibilityIdentifier(identifier)
    }
}

/// A workspace node's label: the chevron, the name and, when given, the
/// number of rows under it.
struct TreeGroupLabel: View {
    let title: String
    let count: Int?
    let expanded: Bool?
    var muted = false

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        HStack(spacing: 8) {
            TreeChevron(expanded: expanded)
            Text(title)
                .foregroundStyle(muted ? colors.textMuted : colors.text)
                .lineLimit(1)
            if let count {
                Text("(\(count))")
                    .foregroundStyle(colors.textMuted)
            }
            Spacer(minLength: 4)
        }
        .font(MobaideTypography.chromeBody)
        .frame(minHeight: 44)
        .padding(.horizontal, 4)
        .contentShape(Rectangle())
    }
}
