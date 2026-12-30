import Foundation

/// Mirror of Android `CodexLaunchPrefs` — last-used Codex launch options,
/// persisted as a JSON blob in `PreferencesStore`.
struct CodexLaunchPrefs: Codable, Equatable, Sendable {
    let model: String?
    let sandbox: String
    let approval: String
    let fullAuto: Bool
    /// Codex Auto review; an older blob reads as off.
    let autoReview: Bool
    let reasoningEffort: String
    /// The classic terminal instead of the chat view.
    let terminalUI: Bool
    /// Rich answers (beta) for a chat session; an older blob reads as off.
    let richAnswers: Bool

    init(
        model: String? = nil,
        sandbox: String = "workspace-write",
        approval: String = "on-request",
        fullAuto: Bool = false,
        autoReview: Bool = false,
        reasoningEffort: String = "high",
        terminalUI: Bool = false,
        richAnswers: Bool = false
    ) {
        self.model = model
        self.sandbox = sandbox
        self.approval = approval
        self.fullAuto = fullAuto
        self.autoReview = autoReview
        self.reasoningEffort = reasoningEffort
        self.terminalUI = terminalUI
        self.richAnswers = richAnswers
    }
}

extension CodexLaunchPrefs {
    init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        model = try container.decodeIfPresent(String.self, forKey: .model)
        sandbox = try container.decodeIfPresent(String.self, forKey: .sandbox) ?? "workspace-write"
        approval = currentCodexApproval(
            try container.decodeIfPresent(String.self, forKey: .approval) ?? "on-request"
        )
        fullAuto = try container.decodeIfPresent(Bool.self, forKey: .fullAuto) ?? false
        autoReview = try container.decodeIfPresent(Bool.self, forKey: .autoReview) ?? false
        reasoningEffort = try container.decodeIfPresent(String.self, forKey: .reasoningEffort) ?? "high"
        terminalUI = try container.decodeIfPresent(Bool.self, forKey: .terminalUI) ?? false
        richAnswers = try container.decodeIfPresent(Bool.self, forKey: .richAnswers) ?? false
    }
}

/// `approval` with the `untrusted` policy, which Codex 0.149 retired and now
/// rejects at launch, read as `on-request`, the nearest policy that still asks.
func currentCodexApproval(_ approval: String) -> String {
    approval == "untrusted" ? "on-request" : approval
}
