import SwiftUI

/// Android `AntigravityKeyCopy` and web `AgentSettingsDialog.tsx` hold the same text.
enum AntigravityKeyCopy {
    static let title = "Antigravity API key"
    static let description = "Use a Gemini API key instead of your Google login. "
        + "Every token is billed to the key's Google Cloud project."
    static let noKey = "No key saved"
    static let keySaved = "Key saved"
    static let addKey = "Add key"
    static let replaceKey = "Replace key"
    static let removeKey = "Remove key"
    static let fieldLabel = "Gemini API key"
    static let fieldPlaceholder = "Paste your key"
    static let saveKey = "Save key"
    static let cancel = "Cancel"
    static let fieldHint = "Use a key restricted to the Gemini API, with a spend cap. "
        + "With a free-tier key, Google may use your prompts and code to improve its products."
    static let checking = "Checking the key…"
    static let removeTitle = "Remove the Gemini API key?"
    static let removeText = "Antigravity uses your Google login everywhere again."
    static let remove = "Remove"
    static let useForHeader = "Use the key for"
    static let useForNone = "Choose at least one. Until then, Antigravity uses your Google login."
    static let terminalHint = "Commands in terminal sessions can read the key."
    static let autoScanHint = "In the terminal view, the commands Auto Scan runs can read the key."

    static func useForLabel(_ useFor: String) -> String {
        switch useFor {
        case AntigravityKeyStatus.useForChat: return "Chats"
        case AntigravityKeyStatus.useForTerminal: return "Terminal sessions"
        case AntigravityKeyStatus.useForAutoScan: return "Auto Scan"
        case AntigravityKeyStatus.useForVoiceCleanup: return "Voice cleanup"
        default: return useFor
        }
    }

    static func saveFailed(_ agent: String) -> String { "Couldn’t save this setting on \(agent). Try again." }
}

/// The Gemini API key for Antigravity (Android `AntigravityKeySection`):
/// add, replace or remove the key, and with a saved key the four switches that
/// say where the agent uses it. Shown only while the agent offers it.
struct AntigravityKeySection: View {
    let model: AntigravityKeyModel

    @Environment(\.mobaideColors) private var colors
    @State private var editing = false
    @State private var draft = ""
    @State private var revealed = false
    @State private var confirmRemove = false
    @FocusState private var fieldFocused: Bool

    var body: some View {
        if let status = model.status {
            Section {
                keyRows(status)
                if status.key_saved {
                    useForRows
                }
            } header: {
                PixelSectionHeader(AntigravityKeyCopy.title)
            }
            .pixelFormSection()
            .confirmationDialog(AntigravityKeyCopy.removeTitle, isPresented: $confirmRemove, titleVisibility: .visible) {
                Button(AntigravityKeyCopy.remove, role: .destructive) { model.removeKey() }
                Button(AntigravityKeyCopy.cancel, role: .cancel) {}
            } message: {
                Text(AntigravityKeyCopy.removeText)
            }
            .onChange(of: model.error) { _, text in
                if let text { AccessibilityNotification.Announcement(text).post() }
            }
            .onChange(of: model.note) { _, text in
                if let text { AccessibilityNotification.Announcement(text).post() }
            }
            .onDisappear { draft = "" }
        }
    }

    @ViewBuilder
    private func keyRows(_ status: AntigravityKeyStatus) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            caption(AntigravityKeyCopy.description)
            Text(status.key_saved ? AntigravityKeyCopy.keySaved : AntigravityKeyCopy.noKey)
                .accessibilityIdentifier("antigravity_key_status")
            if editing {
                form
            } else {
                HStack(spacing: 8) {
                    Button(status.key_saved ? AntigravityKeyCopy.replaceKey : AntigravityKeyCopy.addKey) {
                        model.clearMessages()
                        editing = true
                    }
                    .buttonStyle(.pixelSmall)
                    .accessibilityIdentifier("antigravity_key_add")
                    if status.key_saved {
                        Button(AntigravityKeyCopy.removeKey) { confirmRemove = true }
                            .buttonStyle(.pixelSmallDanger)
                            .accessibilityIdentifier("antigravity_key_remove")
                    }
                }
                .disabled(model.busy)
            }
            if !editing, let error = model.error {
                caption(error, tone: .danger).accessibilityIdentifier("antigravity_key_error")
            } else if let note = model.note {
                caption(note).accessibilityIdentifier("antigravity_key_note")
            }
        }
        .padding(.vertical, 4)
    }

    private var form: some View {
        VStack(alignment: .leading, spacing: 8) {
            PixelLabeledField(label: AntigravityKeyCopy.fieldLabel, hint: AntigravityKeyCopy.fieldHint, error: fieldError) {
                SecretTextField(
                    text: $draft,
                    label: AntigravityKeyCopy.fieldLabel,
                    revealed: $revealed,
                    placeholder: AntigravityKeyCopy.fieldPlaceholder,
                    enabled: !model.savingKey,
                    isInvalid: fieldError != nil,
                    isFocused: fieldFocused
                )
                .focused($fieldFocused)
                .submitLabel(.done)
                .onSubmit(save)
            }
            if model.savingKey {
                HStack(spacing: 8) {
                    ProgressView()
                    caption(AntigravityKeyCopy.checking)
                }
            }
            HStack(spacing: 8) {
                Button(AntigravityKeyCopy.saveKey, action: save)
                    .buttonStyle(.pixelSmallPrimary)
                    .disabled(model.savingKey || draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    .accessibilityIdentifier("antigravity_key_save")
                Button(AntigravityKeyCopy.cancel) {
                    draft = ""
                    revealed = false
                    editing = false
                    model.clearMessages()
                }
                .buttonStyle(.pixelSmall)
                .disabled(model.savingKey)
            }
        }
        .task { fieldFocused = true }
    }

    /// While the form is open the save error shows under the field only.
    private var fieldError: String? {
        model.savingKey ? nil : model.error
    }

    private var useForRows: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(AntigravityKeyCopy.useForHeader)
                .sectionHeading()
                .accessibilityAddTraits(.isHeader)
            if !AntigravityKeyModel.useForOrder.contains(where: model.isOn) {
                caption(AntigravityKeyCopy.useForNone)
            }
            ForEach(AntigravityKeyModel.useForOrder, id: \.self) { useFor in
                Toggle(isOn: binding(useFor)) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(AntigravityKeyCopy.useForLabel(useFor))
                        if useFor == AntigravityKeyStatus.useForTerminal {
                            caption(AntigravityKeyCopy.terminalHint)
                        } else if useFor == AntigravityKeyStatus.useForAutoScan {
                            caption(AntigravityKeyCopy.autoScanHint)
                        }
                    }
                }
                .disabled(model.busy)
                .accessibilityIdentifier("antigravity_use_for_\(useFor)")
            }
        }
        .padding(.vertical, 4)
    }

    private func save() {
        let key = draft
        guard !key.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty, !model.savingKey else { return }
        Task {
            if await model.saveKey(key) {
                draft = ""
                revealed = false
                editing = false
            }
        }
    }

    private func caption(_ text: String, tone: PixelTone? = nil) -> some View {
        Text(text)
            .font(.caption)
            .foregroundStyle(tone.map(colors.color) ?? colors.textMuted)
    }

    private func binding(_ useFor: String) -> Binding<Bool> {
        Binding(
            get: { model.isOn(useFor) },
            set: { model.setUseFor(useFor, on: $0) }
        )
    }
}
