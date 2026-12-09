import Observation
import SwiftUI

/// The texts of custom agent types that a computer keeps itself. Android and
/// the web show the same import, editor and delete texts.
enum CustomAgentTypesCopy {
    static let importTitle = "Import custom agent types"
    static let importAction = "Import custom agent types…"
    static let importActionHint = "Copy your custom agent types to this computer"
    static let importIntroDetail = "This computer now keeps its own list. Choose the types to copy to it."
    static let importWarning = "The Mobaide server stored these commands. Check each command before you import it."
    static let importButton = "Import"
    static let importing = "Importing…"
    static let skipButton = "Skip"
    static let done = "Done"
    static let doneTitle = "Import done"
    static let noneImported = "No type was imported."
    static let addHintAccount = "Name + launch command, synced to your account"
    static let addHintLocal = "Name + launch command, saved on this computer"

    static func importIntro(_ computer: String) -> String {
        "Import your custom agent types to \(computer)"
    }

    static func imported(_ count: Int) -> String {
        count == 1 ? "Imported 1 type." : "Imported \(count) types."
    }

    static func skipped(_ name: String, reason: String) -> String {
        "\(name): not imported. \(skipReason(reason))"
    }

    static func skipReason(_ reason: String) -> String {
        switch reason {
        case "exists": "This computer has this type already."
        case "name_taken": "This computer has a type with this name."
        case "limit": "This computer has 20 types already."
        case "invalid": "The name or the command is not valid."
        default: "The computer did not say why."
        }
    }

    static func importFailed(_ reason: String) -> String { "Could not import: \(reason)" }

    static func savedOn(_ computer: String) -> String {
        "Saved on \(computer). Other computers have their own list."
    }

    static func deleteLocal(_ name: String, computer: String) -> String {
        "Delete \"\(name)\" from \(computer)? Saved shortcuts stay. Running sessions are not affected."
    }
}

/// The one-time copy of the account list to a computer that keeps its own
/// list. Import and Skip both call the import route: a skip sends an empty
/// list, and the computer then does not ask again.
@MainActor
@Observable
final class CustomAgentTypeImportModel {
    enum Phase: Equatable {
        case choosing
        case sending
        case done(CustomAgentTypeImportResponse)
    }

    let candidates: [CustomAgentTypeDto]
    var selected: Set<String>
    private(set) var phase: Phase = .choosing
    private(set) var error: String?

    @ObservationIgnored private let send: @MainActor ([CustomAgentTypeDto]) async throws -> CustomAgentTypeImportResponse

    init(
        candidates: [CustomAgentTypeDto],
        send: @escaping @MainActor ([CustomAgentTypeDto]) async throws -> CustomAgentTypeImportResponse
    ) {
        self.candidates = candidates
        self.selected = Set(candidates.map(\.id))
        self.send = send
    }

    var isSending: Bool { phase == .sending }

    func toggle(_ id: String) {
        if selected.contains(id) {
            selected.remove(id)
        } else {
            selected.insert(id)
        }
    }

    func importSelected() async {
        await run(candidates.filter { selected.contains($0.id) })
    }

    /// True when the skip reached the computer: the sheet closes.
    func skip() async -> Bool {
        await run([])
        if case .done = phase { return true }
        return false
    }

    private func run(_ types: [CustomAgentTypeDto]) async {
        guard phase == .choosing else { return }
        phase = .sending
        error = nil
        do {
            phase = .done(try await send(types))
        } catch {
            phase = .choosing
            self.error = CustomAgentTypesCopy.importFailed(ErrorText.message(for: error))
        }
    }

    /// One line for each type that the computer did not take, by name.
    func skippedLines(_ result: CustomAgentTypeImportResponse) -> [String] {
        result.skipped.map { skip in
            let name = candidates.first { $0.id == skip.id }?.name ?? skip.id
            return CustomAgentTypesCopy.skipped(name, reason: skip.reason)
        }
    }
}

struct CustomAgentTypeImportSheet: View {
    @State private var model: CustomAgentTypeImportModel
    let computerName: String
    let onClose: () -> Void

    @Environment(\.mobaideColors) private var colors

    init(model: CustomAgentTypeImportModel, computerName: String, onClose: @escaping () -> Void) {
        _model = State(initialValue: model)
        self.computerName = computerName
        self.onClose = onClose
    }

    var body: some View {
        NavigationStack {
            List {
                if case .done(let result) = model.phase {
                    resultSection(result)
                } else {
                    chooseSections
                }
            }
            .pixelForm()
            .navigationTitle(CustomAgentTypesCopy.importTitle)
            .navigationBarTitleDisplayMode(.inline)
            .interactiveDismissDisabled(model.isSending)
            .toolbar {
                if case .done = model.phase {
                    ToolbarItem(placement: .confirmationAction) {
                        Button(CustomAgentTypesCopy.done, action: onClose)
                    }
                } else {
                    ToolbarItem(placement: .cancellationAction) {
                        Button(CustomAgentTypesCopy.skipButton) {
                            Task { if await model.skip() { onClose() } }
                        }
                        .disabled(model.isSending)
                        .accessibilityIdentifier("custom_types_import_skip")
                    }
                    ToolbarItem(placement: .confirmationAction) {
                        Button(model.isSending ? CustomAgentTypesCopy.importing : CustomAgentTypesCopy.importButton) {
                            Task { await model.importSelected() }
                        }
                        .disabled(model.isSending || model.selected.isEmpty)
                        .accessibilityIdentifier("custom_types_import_confirm")
                    }
                }
            }
        }
        .pixelSheet()
    }

    @ViewBuilder
    private var chooseSections: some View {
        if let error = model.error {
            Section {
                PixelErrorBanner(error)
            }
            .listRowBackground(Color.clear)
        }
        Section {
            VStack(alignment: .leading, spacing: 8) {
                Text(CustomAgentTypesCopy.importIntro(computerName))
                    .font(.body.weight(.semibold))
                    .foregroundStyle(colors.text)
                Text(CustomAgentTypesCopy.importIntroDetail)
                    .font(.footnote)
                    .foregroundStyle(colors.textMuted)
                Label {
                    Text(CustomAgentTypesCopy.importWarning)
                } icon: {
                    Image(systemName: "exclamationmark.triangle.fill")
                }
                .font(.footnote)
                .foregroundStyle(colors.warning)
            }
            .padding(.vertical, 4)
        }
        .pixelFormSection()
        Section {
            ForEach(model.candidates) { type in
                Toggle(isOn: Binding(
                    get: { model.selected.contains(type.id) },
                    set: { _ in model.toggle(type.id) }
                )) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(type.name)
                            .foregroundStyle(colors.text)
                        Text(type.command)
                            .font(MobaideTypography.code)
                            .foregroundStyle(colors.textMuted)
                            .fixedSize(horizontal: false, vertical: true)
                            .textSelection(.enabled)
                    }
                }
                .disabled(model.isSending)
                .padding(.vertical, 4)
            }
        }
        .pixelFormSection()
    }

    private func resultSection(_ result: CustomAgentTypeImportResponse) -> some View {
        Section {
            VStack(alignment: .leading, spacing: 8) {
                Text(result.imported.isEmpty
                    ? CustomAgentTypesCopy.noneImported
                    : CustomAgentTypesCopy.imported(result.imported.count))
                    .foregroundStyle(colors.text)
                ForEach(model.skippedLines(result), id: \.self) { line in
                    Text(line)
                        .font(.footnote)
                        .foregroundStyle(colors.warning)
                }
            }
            .padding(.vertical, 4)
        } header: {
            PixelSectionHeader(CustomAgentTypesCopy.doneTitle)
        }
        .pixelFormSection()
    }
}
