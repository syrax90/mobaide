import SwiftUI

/// A row never leaves its list. `onMove` gets the list's whole new order on
/// each drop. `error` says why the last drop did not save; the rows are back
/// in the saved order by then.
struct TreeReorderList: View {
    let sections: [SessionsPanelModel.ReorderSection]
    var error: String?
    let onMove: (_ sectionId: String, _ ids: [String]) -> Void

    @Environment(\.mobaideColors) private var colors
    /// Moved at the drop, so the row does not jump back until the owner's
    /// list catches up; replaced by the owner's lists on every change.
    @State private var display: [SessionsPanelModel.ReorderSection] = []

    static let hint = "Drag ≡ to reorder. The order syncs to all your devices."

    var body: some View {
        List {
            Section {
                EmptyView()
            } footer: {
                VStack(alignment: .leading, spacing: 6) {
                    PixelSectionFooter(Self.hint)
                    if let error {
                        PixelSectionFooter(error, tone: .danger)
                    }
                }
            }
            ForEach(display) { section in
                Section {
                    ForEach(section.entries) { entry in
                        row(entry)
                    }
                    .onMove { source, destination in
                        move(section, fromOffsets: source, toOffset: destination)
                    }
                } header: {
                    PixelSectionHeader(section.title)
                }
            }
            .pixelFormSection()
        }
        .pixelForm()
        .environment(\.editMode, .constant(.active))
        .onChange(of: sections, initial: true) { _, next in display = next }
        .accessibilityIdentifier("tree-reorder")
    }

    private func move(_ section: SessionsPanelModel.ReorderSection, fromOffsets source: IndexSet, toOffset destination: Int) {
        guard let index = display.firstIndex(where: { $0.id == section.id }) else { return }
        var entries = display[index].entries
        entries.move(fromOffsets: source, toOffset: destination)
        display[index] = SessionsPanelModel.ReorderSection(id: section.id, title: section.title, entries: entries)
        onMove(section.id, entries.map(\.id))
    }

    private func row(_ entry: SessionsPanelModel.ReorderEntry) -> some View {
        HStack(spacing: 8) {
            if let online = entry.online {
                PixelStatusSquare(tone: online ? .ok : .muted)
            }
            Text(entry.label)
                .foregroundStyle(colors.text)
                .lineLimit(1)
        }
        .accessibilityIdentifier("tree-reorder-row-\(entry.id)")
    }
}
