import SwiftUI

// Per-agent option rows shared by a normal session's config step and the Auto
// Scan step, which drive them from separate option buckets through bindings.
// Each body is a flat list of rows, so a `Section` lays them out one per row.

/// Codex's sandbox × approval shortcuts.
struct CodexAutonomyRows: View {
    let preset: CodexAutonomyPreset?
    /// `capabilities.cli.codex.auto_review`: offer the Auto review row.
    let autoReviewSupported: Bool
    let onSelect: (CodexAutonomyPreset) -> Void

    var body: some View {
        ForEach(CodexAutonomyPreset.offered(autoReviewSupported: autoReviewSupported), id: \.self) { candidate in
            SelectableRow(title: candidate.title, subtitle: candidate.subtitle, selected: preset == candidate) {
                onSelect(candidate)
            }
        }
    }
}

struct CodexModelEffortRows: View {
    let model: Binding<String?>
    /// nil is "Agent default": no reasoning-effort override.
    let effort: Binding<String?>
    /// With the keep-selected repair already applied (`codexModelOptions(selected:)`).
    let modelOptions: [String]
    let advertisedEfforts: [String]
    /// Offers "Agent default" (a nil effort) first.
    let offersAgentDefault: Bool

    init(
        model: Binding<String?>,
        effort: Binding<String>,
        modelOptions: [String],
        advertisedEfforts: [String]
    ) {
        self.model = model
        self.effort = Binding(
            get: { effort.wrappedValue },
            set: { if let value = $0 { effort.wrappedValue = value } }
        )
        self.modelOptions = modelOptions
        self.advertisedEfforts = advertisedEfforts
        self.offersAgentDefault = false
    }

    /// Auto Scan's rows: the effort may be "Agent default".
    init(
        model: Binding<String?>,
        optionalEffort: Binding<String?>,
        modelOptions: [String],
        advertisedEfforts: [String]
    ) {
        self.model = model
        self.effort = optionalEffort
        self.modelOptions = modelOptions
        self.advertisedEfforts = advertisedEfforts
        self.offersAgentDefault = true
    }

    var body: some View {
        Picker("Model", selection: model) {
            Text("Default").tag(String?.none)
            ForEach(modelOptions, id: \.self) { Text($0).tag(String?.some($0)) }
        }
        // Keep-selected repair: a restored or late-probe effort outside the
        // advertised set must stay in the options, or the Picker renders blank
        // while the request still sends the value.
        let selected = effort.wrappedValue
        let options = selected.map { advertisedEfforts.contains($0) ? advertisedEfforts : advertisedEfforts + [$0] }
            ?? advertisedEfforts
        Picker("Reasoning effort", selection: effort) {
            if offersAgentDefault {
                Text("Agent default").tag(String?.none)
            }
            ForEach(options, id: \.self) { Text($0).tag(String?.some($0)) }
        }
    }
}

struct CodexSandboxApprovalRows: View {
    let sandbox: Binding<String>
    let approval: Binding<String>
    let fullAuto: Bool
    /// Auto review is on: `--approve-for-me` sets both itself.
    var autoReview = false

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        Picker("Sandbox", selection: sandbox) {
            ForEach(CreateSessionModel.codexSandboxes, id: \.self) { Text($0).tag($0) }
        }
        .disabled(fullAuto || autoReview)
        Picker("Approval", selection: approval) {
            ForEach(CreateSessionModel.codexApprovals, id: \.self) { Text($0).tag($0) }
        }
        .disabled(fullAuto || autoReview)
        if fullAuto {
            Text("Sandbox and approval are ignored in Full-access (--yolo).")
                .font(.footnote)
                .foregroundStyle(colors.textMuted)
        } else if autoReview {
            Text("Auto review sets the workspace-write sandbox and on-request approval.")
                .font(.footnote)
                .foregroundStyle(colors.textMuted)
        }
    }
}

/// `skipPermissions` and `sandbox` must reach setters that keep the pair
/// mutually exclusive.
struct AntigravityOptionRows: View {
    let model: Binding<String?>
    let models: [String]
    let skipPermissions: Binding<Bool>
    let sandbox: Binding<Bool>
    let addDirs: Binding<String>
    /// Shown right under the Skip permissions toggle (Auto Scan's ask hint).
    var skipPermissionsHint: String?

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        // Keep-selected repair: a model from a template or the workspace that
        // the PC does not advertise must stay selectable, or the Picker shows
        // nothing while the request still sends it.
        let options = model.wrappedValue.map { models.contains($0) ? models : models + [$0] } ?? models
        Picker("Model", selection: model) {
            Text("Auto").tag(String?.none)
            ForEach(options, id: \.self) { Text($0).tag(String?.some($0)) }
        }
        Toggle("Skip permissions (dangerous)", isOn: skipPermissions)
        if let skipPermissionsHint {
            Text(skipPermissionsHint)
                .font(.footnote)
                .foregroundStyle(colors.warning)
        }
        Toggle("Sandbox", isOn: sandbox)
        let error = CreateSessionModel.addDirsError(addDirs.wrappedValue)
        TextField("Additional directories", text: addDirs, axis: .vertical)
            .lineLimit(1...4)
            .autocorrectionDisabled()
            .textInputAutocapitalization(.never)
            .pixelField(isInvalid: error != nil)
        Text(error ?? "One per line, or comma-separated.")
            .font(.footnote)
            .foregroundStyle(error != nil ? colors.danger : colors.textMuted)
    }
}

struct OpenCodeOptionRows: View {
    let autoApprove: Binding<Bool>

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        Toggle("Auto-approve permissions (dangerous)", isOn: autoApprove)
        Text("OpenCode accepts every request that your rules do not deny.")
            .font(.footnote)
            .foregroundStyle(colors.textMuted)
    }
}

struct CopilotOptionRows: View {
    let allowAll: Binding<Bool>

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        Toggle("Allow all tools, paths and URLs (dangerous)", isOn: allowAll)
        Text("When on, Copilot does not ask before it runs commands, edits files or opens URLs.")
            .font(.footnote)
            .foregroundStyle(colors.textMuted)
    }
}

/// Copilot's `--sandbox` switch (Copilot step only, not Auto Scan).
struct CopilotSandboxRows: View {
    let sandbox: Binding<Bool>

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        Toggle("Sandbox shell commands", isOn: sandbox)
        Text(
            "Copilot runs shell commands in an OS sandbox. A command that needs to leave the "
                + "sandbox asks first, even with Allow all. Uses your Copilot sandbox settings. "
                + "Needs Copilot 1.0.103+; on Linux, bwrap and slirp4netns."
        )
        .font(.footnote)
        .foregroundStyle(colors.textMuted)
    }
}

/// The Copilot Fusion tier (Copilot step only, not Auto Scan); nil is Off.
struct CopilotFusionRows: View {
    let tier: Binding<String?>

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        Picker("Copilot Fusion", selection: tier) {
            Text("Off").tag(String?.none)
            ForEach(CreateSessionModel.copilotFusionTiers, id: \.self) {
                Text($0.capitalized).tag(String?.some($0))
            }
        }
        Text(
            "Copilot picks the model for each task. High and Max can use more than one model and "
                + "more AI credits, and need a Copilot plan that includes them. Off uses the model "
                + "set in Copilot. Needs Copilot 1.0.124+."
        )
        .font(.footnote)
        .foregroundStyle(colors.textMuted)
    }
}

struct CursorOptionRows: View {
    let force: Binding<Bool>

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        Toggle("Run everything without asking (dangerous)", isOn: force)
        Text("When on, Cursor runs commands without asking, except commands that its settings deny.")
            .font(.footnote)
            .foregroundStyle(colors.textMuted)
    }
}

struct JunieOptionRows: View {
    let planMode: Binding<Bool>
    let brave: Binding<Bool>

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        Toggle("Start in Plan mode", isOn: planMode)
        Text("Junie prepares a plan and asks you to approve it before it changes your files.")
            .font(.footnote)
            .foregroundStyle(colors.textMuted)
        Toggle("Brave mode (dangerous)", isOn: brave)
        Text(
            brave.wrappedValue
                ? "Junie runs all commands without asking, in this session only."
                : "Junie uses its own Brave setting. By default it asks before commands that are not safe."
        )
        .font(.footnote)
        .foregroundStyle(colors.textMuted)
    }
}
