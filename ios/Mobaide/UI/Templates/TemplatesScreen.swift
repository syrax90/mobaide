import SwiftUI

/// Prompt templates (Android `TemplatesScreen`): Favorites / All grouping,
/// favorite toggle, create/edit sheet, and delete confirmation. Live-synced
/// via `TemplatesRepository` + the user-events bus.
struct TemplatesScreen: View {
    @Environment(\.appContainer) private var container

    var body: some View {
        if let container {
            TemplatesContent(container: container)
        }
    }
}

private struct TemplatesContent: View {
    @State private var model: TemplatesModel
    @State private var toast: ToastMessage?

    init(container: AppContainer) {
        _model = State(initialValue: TemplatesModel(repository: container.templatesRepository))
    }

    var body: some View {
        content
            .navigationTitle("Prompt templates")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button { model.startCreate() } label: { Image(systemName: "plus") }
                }
            }
            .refreshable { await model.refresh() }
            .task { await model.observeTemplates() }
            .task { await model.refresh() }
            .sheet(item: $model.editorTarget) { target in
                CreateOrEditTemplateSheet(model: model, target: target.template, message: $toast)
            }
            .alert(
                "Delete template?",
                isPresented: Binding(
                    get: { model.deleteTarget != nil },
                    set: { if !$0 { model.deleteTarget = nil } }
                ),
                presenting: model.deleteTarget
            ) { template in
                Button("Delete", role: .destructive) { model.confirmDelete(template) }
                Button("Cancel", role: .cancel) { model.deleteTarget = nil }
            } message: { template in
                Text("Delete “\(template.name)”? This cannot be undone.")
            }
            .toast($toast)
            .onChange(of: model.message) { _, newValue in
                if let newValue {
                    toast = ToastMessage(text: newValue)
                    model.clearMessage()
                }
            }
    }

    @ViewBuilder
    private var content: some View {
        if model.isEmpty {
            if model.isLoading {
                LoadingIndicator()
                    .pixelScreenBackground()
            } else {
                ScrollView {
                    PixelEmptyState("No templates yet", systemImage: "doc.plaintext", description: "Tap + to create one.")
                        .padding(16)
                }
                .pixelScreenBackground()
            }
        } else {
            List {
                if !model.favorites.isEmpty {
                    Section(header: PixelSectionHeader("Favorites")) {
                        ForEach(model.favorites, id: \.template_id) { row($0) }
                    }
                }
                if !model.others.isEmpty {
                    Section(header: PixelSectionHeader("All")) {
                        ForEach(model.others, id: \.template_id) { row($0) }
                    }
                }
            }
            .pixelList()
        }
    }

    private func row(_ template: TemplateDto) -> some View {
        TemplateRow(
            template: template,
            onToggleFavorite: { model.toggleFavorite(template) },
            onEdit: { model.startEdit(template) },
            onDelete: { model.deleteTarget = template }
        )
        .pixelCard()
        .pixelListRow()
    }
}

private struct TemplateRow: View {
    let template: TemplateDto
    let onToggleFavorite: () -> Void
    let onEdit: () -> Void
    let onDelete: () -> Void

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        HStack(spacing: 8) {
            VStack(alignment: .leading, spacing: 4) {
                Text(template.name)
                    .font(.body.weight(.semibold))
                    .foregroundStyle(colors.text)
                    .lineLimit(1)
                Text(template.body)
                    .font(MobaideTypography.code)
                    .foregroundStyle(colors.textMuted)
                    .lineLimit(2)
            }
            Spacer(minLength: 0)
            Button(action: onToggleFavorite) {
                Image(systemName: template.is_favorite ? "star.fill" : "star")
                    .foregroundStyle(template.is_favorite ? colors.warning : colors.textMuted)
                    .frame(width: 44, height: 44)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel(template.is_favorite ? "Unfavorite" : "Favorite")
            Menu {
                Button { onEdit() } label: { Label("Edit", systemImage: "pencil") }
                Button(role: .destructive) { onDelete() } label: { Label("Delete", systemImage: "trash") }
            } label: {
                Image(systemName: "ellipsis")
                    .foregroundStyle(colors.accent)
                    .frame(width: 44, height: 44)
                    .contentShape(Rectangle())
            }
        }
    }
}
