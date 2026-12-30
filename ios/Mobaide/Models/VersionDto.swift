import Foundation

/// `capabilities` is deliberately loose-typed heterogeneous JSON; the helper
/// walks below never throw — any missing key or shape mismatch returns nil so
/// old or malformed capability payloads degrade to "unknown" (treated as
/// optimistically available by callers).
struct VersionInfoResponse: Codable, Equatable, Sendable {
    let name: String
    let server_version: String
    let protocol_versions: [Int]
    let min_client_version: Int
    let capabilities: JSONValue
    let latest_agent_version: String?

    init(
        name: String,
        server_version: String,
        protocol_versions: [Int],
        min_client_version: Int,
        capabilities: JSONValue = .object([:]),
        latest_agent_version: String? = nil
    ) {
        self.name = name
        self.server_version = server_version
        self.protocol_versions = protocol_versions
        self.min_client_version = min_client_version
        self.capabilities = capabilities
        self.latest_agent_version = latest_agent_version
    }
}

extension VersionInfoResponse {
    init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        name = try container.decode(String.self, forKey: .name)
        server_version = try container.decode(String.self, forKey: .server_version)
        protocol_versions = try container.decode([Int].self, forKey: .protocol_versions)
        min_client_version = try container.decode(Int.self, forKey: .min_client_version)
        capabilities = try container.decodeIfPresent(JSONValue.self, forKey: .capabilities) ?? .object([:])
        latest_agent_version = try container.decodeIfPresent(String.self, forKey: .latest_agent_version)
    }

    func cliAvailable(_ cliId: String) -> Bool? {
        guard let value = capabilities["cli"]?[cliId]?["available"] else { return nil }
        switch value {
        case .bool(let flag): return flag
        case .string(let raw): return Bool(raw)
        default: return nil
        }
    }

    /// False only when `capabilities.cli` lists other CLIs but not this one:
    /// an agent that predates it. An absent or empty map reads as true, the
    /// same "unknown" as `cliAvailable`'s nil.
    func cliKnown(_ cliId: String) -> Bool {
        guard let cli = capabilities["cli"]?.objectValue, !cli.isEmpty else { return true }
        return cli[cliId] != nil
    }

    func cliModels(_ cliId: String) -> [String]? {
        guard let models = capabilities["cli"]?[cliId]?["models"]?.arrayValue else { return nil }
        return models.compactMap { element in
            switch element {
            case .string(let value): return value
            case .int(let value): return String(value)
            case .double(let value): return String(value)
            case .bool(let value): return String(value)
            default: return nil
            }
        }
    }

    /// Whether the agent advertises the launch option `key` for a CLI
    /// (`capabilities.cli.<id>.<key>`, such as Codex `auto_review`). Only an
    /// explicit JSON `true` counts: an older agent drops an option field it
    /// does not know, so the client must not offer it there.
    func cliFeature(_ cliId: String, _ key: String) -> Bool {
        guard case .bool(let flag)? = capabilities["cli"]?[cliId]?[key] else { return false }
        return flag
    }

    /// Whether the agent's startup model enumeration was still running when
    /// this response was built (`capabilities.cli.<id>.models_pending`): the
    /// absence of `models`/`model_details` is then provisional, not
    /// authoritative — callers keep persisted catalog selections instead of
    /// reconciling them away, and may re-probe. Absent key or any unreadable
    /// shape reads as `false`.
    func cliModelsPending(_ cliId: String) -> Bool {
        guard case .bool(let flag)? = capabilities["cli"]?[cliId]?["models_pending"] else {
            return false
        }
        return flag
    }

    /// Per-model reasoning-effort sets from `capabilities.cli.<id>.model_details`
    /// (today only Codex populates it, from `codex debug models`). Entries with
    /// a blank id or no usable efforts are dropped; nil when nothing usable
    /// remains — an older agent or a failed probe — so callers fall back to
    /// their static effort list. Never throws, like the walks above.
    func cliModelDetails(_ cliId: String) -> [CliModelDetail]? {
        guard let entries = capabilities["cli"]?[cliId]?["model_details"]?.arrayValue else {
            return nil
        }
        let parsed = entries.compactMap { entry -> CliModelDetail? in
            guard case .string(let id)? = entry["id"], !id.isEmpty else { return nil }
            guard let effortValues = entry["efforts"]?.arrayValue else { return nil }
            let efforts = effortValues.compactMap { value -> String? in
                guard case .string(let effort) = value, !effort.isEmpty else { return nil }
                return effort
            }
            guard !efforts.isEmpty else { return nil }
            var defaultEffort: String?
            if case .string(let value)? = entry["default_effort"], !value.isEmpty {
                defaultEffort = value
            }
            return CliModelDetail(id: id, efforts: efforts, defaultEffort: defaultEffort)
        }
        return parsed.isEmpty ? nil : parsed
    }
}

/// The agent's `capabilities.git` mutation keys. Every mutating control hangs
/// off an explicit `true`, so an older agent keeps a read-only Changes viewer.
struct GitCapabilities: Equatable, Sendable {
    var stage = false
    var discard = false
    var commit = false
    var fetch = false
    var pull = false
    var push = false
    /// The workspace Git screen's remote rows, New branch and Check out.
    var branches = false
    /// *Rebase…* and the Changes screen's Continue / Skip / Abort.
    var rebase = false
    /// `stage` refuses a conflicted file that still holds markers, so *Mark resolved* is safe.
    var resolve = false
    /// The workspace Git screen may delete remote-tracking rows (on the remote).
    var deleteRemote = false
    /// Workspace deletes run as background jobs the client polls (`POST /delete-jobs`).
    var deleteJobs = false
    /// The conflict resolver's routes and `resolved_paths` on status.
    var conflicts = false
    /// `GET …/git/worktree-bases` and `base_branch` on session create.
    var worktreeBase = false

    /// The *Fetch / Pull / Push…* entry and the Sync button exist on any of the three.
    var hasSync: Bool { fetch || pull || push }

    static let none = GitCapabilities()
}

extension VersionInfoResponse {
    /// Whether the agent advertises `capabilities.git.<key>` as `true`. The
    /// opposite default from `cliAvailable`: absent or unreadable reads as
    /// `false`, so no Stage is offered that would 404.
    func gitCapability(_ key: String) -> Bool {
        if case .bool(true)? = capabilities["git"]?[key] { return true }
        return false
    }

    /// `capabilities.fs.<key>`, with `gitCapability`'s explicit-`true` rule.
    func fsCapability(_ key: String) -> Bool {
        if case .bool(true)? = capabilities["fs"]?[key] { return true }
        return false
    }

    /// `capabilities.agent_settings.keep_awake`: the agent can keep its
    /// computer awake (`/api/agent/settings`). Explicit JSON `true` only.
    var keepAwakeCapability: Bool {
        if case .bool(true)? = capabilities["agent_settings"]?["keep_awake"] { return true }
        return false
    }

    /// `capabilities.agent_settings.antigravity_key` (explicit JSON `true`)
    /// and the agent lists the `antigravity` CLI as available: the agent keeps
    /// a Gemini API key for Antigravity and can use it.
    var antigravityKeyCapability: Bool {
        guard case .bool(true)? = capabilities["agent_settings"]?["antigravity_key"] else { return false }
        return cliAvailable("antigravity") == true
    }

    /// `capabilities.agent_settings.previews`: the agent has the "Allow
    /// previews" switch. Explicit JSON `true` only.
    var previewsSettingCapability: Bool {
        if case .bool(true)? = capabilities["agent_settings"]?["previews"] { return true }
        return false
    }

    /// `capabilities.agent_settings.continue_interrupted_chats`: the agent has
    /// the "Continue interrupted chats after a restart" switch. Explicit JSON
    /// `true` only.
    var continueInterruptedChatsCapability: Bool {
        if case .bool(true)? = capabilities["agent_settings"]?["continue_interrupted_chats"] { return true }
        return false
    }

    /// `capabilities.agent_settings.previews_strict`: the user can allow
    /// previews in strict mode. Explicit JSON `true` only.
    var previewsStrictCapability: Bool {
        if case .bool(true)? = capabilities["agent_settings"]?["previews_strict"] { return true }
        return false
    }

    /// `capabilities.preview`: on an agent, `/api/previews` exists; on the
    /// relay, the launch route and the preview hosts are on. Explicit JSON
    /// `true` only.
    var previewCapability: Bool {
        if case .bool(true)? = capabilities["preview"] { return true }
        return false
    }

    /// `capabilities.custom_agent_types.local`: the agent keeps its own custom
    /// agent types and finds their launch command itself. Explicit JSON `true`
    /// only; any other agent uses the account list of the relay.
    var customAgentTypesLocal: Bool {
        if case .bool(true)? = capabilities["custom_agent_types"]?["local"] { return true }
        return false
    }

    var gitCapabilities: GitCapabilities {
        GitCapabilities(
            stage: gitCapability("stage"),
            discard: gitCapability("discard"),
            commit: gitCapability("commit"),
            fetch: gitCapability("fetch"),
            pull: gitCapability("pull"),
            push: gitCapability("push"),
            branches: gitCapability("branches"),
            rebase: gitCapability("rebase"),
            resolve: gitCapability("resolve"),
            deleteRemote: gitCapability("delete_remote"),
            deleteJobs: gitCapability("delete_jobs"),
            conflicts: gitCapability("conflicts"),
            worktreeBase: gitCapability("worktree_base")
        )
    }
}

/// `capabilities.voice`: what dictation needs to know before it starts.
struct VoiceCapability: Equatable, Sendable {
    let sampleRate: Int
    let maxSeconds: Int
    let maxChunkBytes: Int
    /// `cleanup`: `POST /api/voice/cleanup` exists (explicit `true` only).
    var cleanup = false
    /// `cleanup_kinds`: the session kinds the agent cleans up for. An agent
    /// that predates the key cleans up for `claude` only.
    var cleanupKinds: [String] = []

    /// Whether a session of `kind` is offered transcript cleanup.
    func cleansUp(for kind: SessionKind?) -> Bool {
        guard cleanup, let kind else { return false }
        return cleanupKinds.contains(kind.wireName)
    }
}

extension VersionInfoResponse {
    /// The agent's voice input limits, or nil when it does not offer voice.
    /// Present whatever the install state (`GET /api/voice/status` tells
    /// that), so nil means an agent too old for voice: the mic stays hidden.
    var voiceCapability: VoiceCapability? {
        guard case .bool(true)? = capabilities["voice"]?["dictation"] else { return nil }
        func positive(_ key: String) -> Int? {
            guard case .int(let value)? = capabilities["voice"]?[key], value > 0 else { return nil }
            return value
        }
        guard
            let sampleRate = positive("sample_rate"),
            let maxSeconds = positive("max_seconds"),
            let maxChunkBytes = positive("max_chunk_bytes")
        else {
            return nil
        }
        var cleanup = false
        var cleanupKinds: [String] = []
        if case .bool(true)? = capabilities["voice"]?["cleanup"] {
            cleanup = true
            cleanupKinds = capabilities["voice"]?["cleanup_kinds"]?.arrayValue?.compactMap(\.stringValue) ?? ["claude"]
        }
        return VoiceCapability(
            sampleRate: sampleRate,
            maxSeconds: maxSeconds,
            maxChunkBytes: maxChunkBytes,
            cleanup: cleanup,
            cleanupKinds: cleanupKinds
        )
    }
}

/// `capabilities.chat.<kind>`: whether the agent can run that kind in the chat UI.
enum ChatCapability: Equatable, Sendable {
    /// No `capabilities.chat` at all: an agent older than the chat UI.
    case unsupportedAgent
    /// `capabilities.chat` without this kind: the PC cannot run it (no Node.js).
    case unavailable
    /// `resume`: it can list and continue stored sessions; `live`: those
    /// sessions stay in sync with the agent's own apps on the PC; `codeMode`:
    /// its chat honours the `code_mode` launch option.
    case available(resume: Bool, live: Bool, codeMode: Bool = false)

    var isAvailable: Bool {
        if case .available = self { return true }
        return false
    }

    var canResume: Bool {
        if case .available(true, _, _) = self { return true }
        return false
    }

    var isLive: Bool {
        if case .available(_, true, _) = self { return true }
        return false
    }

    var codeMode: Bool {
        if case .available(_, _, true) = self { return true }
        return false
    }
}

extension VersionInfoResponse {
    /// Whether the agent's chat sessions of `kind` can add cards to answers
    /// (`capabilities.chat.<kind>.rich_answers`). Only an explicit `true` counts.
    func chatRichAnswers(_ kind: String) -> Bool {
        capabilities["chat"]?[kind]?["rich_answers"] == .bool(true)
    }

    /// The central server's switch for rich answers (`capabilities.rich_answers`
    /// of its `/api/version`): off, no client offers them.
    var richAnswersAllowed: Bool {
        capabilities["rich_answers"] == .bool(true)
    }

    func chatCapability(_ kind: String) -> ChatCapability {
        guard let chat = capabilities["chat"]?.objectValue else { return .unsupportedAgent }
        guard let entry = chat[kind] else { return .unavailable }
        return .available(
            resume: entry["resume"]?.boolValue == true,
            live: entry["live"]?.boolValue == true,
            codeMode: entry["code_mode"]?.boolValue == true
        )
    }
}

/// `capabilities.autoscan`: the issue sources and agent kinds Auto Scan
/// supports. An agent without it scans Linear only, runs Claude Code only and
/// has no GitHub routes.
struct AutoScanCapability: Equatable, Sendable {
    let sources: [String]
    let clis: [String]
    let githubSetup: Bool
}

extension VersionInfoResponse {
    var autoScanCapability: AutoScanCapability? {
        guard let entry = capabilities["autoscan"], entry.objectValue != nil else { return nil }
        return AutoScanCapability(
            sources: entry["sources"]?.arrayValue?.compactMap(\.stringValue) ?? [],
            clis: entry["clis"]?.arrayValue?.compactMap(\.stringValue) ?? [],
            githubSetup: entry["github_setup"]?.boolValue == true
        )
    }
}

/// One entry of `capabilities.cli.<id>.model_details`: the reasoning efforts a
/// model supports and (when the catalog names one) its default effort. Built
/// only by the loose walk in `cliModelDetails` — never decoded directly.
struct CliModelDetail: Equatable, Sendable {
    let id: String
    let efforts: [String]
    let defaultEffort: String?
}
