import Foundation

struct AgentURLNotConfiguredError: Error {}

/// The API of one agent (Android `RestApi`). Every call goes over the agent's
/// request channel: `{relay}/proxy/{agent_id}/api/…` is only the internal
/// address of a call and never reaches the network. A dead session gets a
/// local 401 `{"detail":"Session expired"}`; a token that the relay refuses gets
/// exactly one refresh and retry, unless it was just refreshed.
struct AgentAPI: Sendable {
    static let sessionExpiredBody = #"{"detail":"Session expired"}"#

    /// The agent of this client, read again for each call.
    let agent: @Sendable () async -> RelayRouting.AgentAddress?
    let tokens: any AgentTokenProviding
    let secure: any AgentRequestSecuring

    // MARK: - Routes

    func forceAgentUpdate() async throws -> ForceUpdateResponse {
        try await execute(method: "POST", url: "\(try await base())/api/agent/update/force_now", rawBody: Data())
    }

    func getAgentVersion() async throws -> VersionInfoResponse {
        try await execute(method: "GET", url: "\(try await base())/api/version")
    }

    func createSession(_ request: CreateSessionRequest) async throws -> SessionResponse {
        try await execute(method: "POST", url: "\(try await base())/api/sessions", body: request)
    }

    func listSessions() async throws -> [SessionResponse] {
        try await execute(method: "GET", url: "\(try await base())/api/sessions")
    }

    /// `GET /api/chat/{kind}/sessions?cwd=&cursor=` — the agent's stored
    /// conversations, including ones started outside Mobaide. The first call
    /// can take seconds while the agent process starts.
    func listChatSessions(kind: String, cwd: String?, cursor: String?) async throws -> ChatStoredSessionsResponse {
        var query: [String] = []
        if let cwd { query.append("cwd=\(Self.encodeQueryValue(cwd))") }
        if let cursor { query.append("cursor=\(Self.encodeQueryValue(cursor))") }
        let suffix = query.isEmpty ? "" : "?" + query.joined(separator: "&")
        return try await execute(
            method: "GET",
            url: "\(try await base())/api/chat/\(Self.encodePathSegment(kind))/sessions\(suffix)"
        )
    }

    /// `DELETE /api/chat/{kind}/sessions/{sessionId}` — the agent deletes (or,
    /// for Codex, archives) the stored conversation.
    func deleteChatSession(kind: String, sessionId: String) async throws {
        try await executeRaw(
            method: "DELETE",
            url: "\(try await base())/api/chat/\(Self.encodePathSegment(kind))/sessions/\(try WireID.sessionPathSegment(sessionId))"
        )
    }

    /// `POST /api/sessions/{id}/chat/respond` — answers the chat request a
    /// notification names with its Allow or Deny option.
    func respondToChatRequest(sessionId: String, request: ChatRespondRequest) async throws -> ChatRespondResponse {
        try await execute(
            method: "POST",
            url: "\(try await base())/api/sessions/\(try WireID.sessionPathSegment(sessionId))/chat/respond",
            body: request
        )
    }

    func codexLogin(apiKey: String) async throws -> CodexLoginResponse {
        try await execute(method: "POST", url: "\(try await base())/api/codex/login", body: CodexLoginRequest(api_key: apiKey))
    }

    func deleteSession(sessionId: String, force: Bool = false, removeWorktree: Bool = false) async throws {
        var params: [String] = []
        if force { params.append("force=true") }
        if removeWorktree { params.append("remove_worktree=true") }
        let query = params.isEmpty ? "" : "?" + params.joined(separator: "&")
        try await executeRaw(method: "DELETE", url: "\(try await base())/api/sessions/\(try WireID.sessionPathSegment(sessionId))\(query)")
    }

    func getScrollback(sessionId: String, lines: Int = 1000) async throws -> ScrollbackResponse {
        try await execute(method: "GET", url: "\(try await base())/api/sessions/\(try WireID.sessionPathSegment(sessionId))/scrollback?lines=\(lines)")
    }

    func getWorkspaces() async throws -> [WorkspaceInfo] {
        try await execute(method: "GET", url: "\(try await base())/api/projects")
    }

    func createWorkspace(_ workspace: WorkspaceWrite) async throws -> WorkspaceInfo {
        try await execute(method: "POST", url: "\(try await base())/api/projects", body: workspace)
    }

    func updateWorkspace(currentName: String, update: WorkspaceUpdate) async throws -> WorkspaceInfo {
        let name = Self.encodePathSegment(currentName)
        return try await execute(method: "PUT", url: "\(try await base())/api/projects/\(name)", body: update)
    }

    func deleteWorkspace(name: String) async throws {
        let encoded = Self.encodePathSegment(name)
        try await executeRaw(method: "DELETE", url: "\(try await base())/api/projects/\(encoded)")
    }

    func reorderWorkspaces(_ order: WorkspaceOrderRequest) async throws -> [WorkspaceInfo] {
        try await execute(method: "PATCH", url: "\(try await base())/api/projects/order", body: order)
    }

    func getLinearLabels(workspaceName: String) async throws -> [LinearLabelDto] {
        let name = Self.encodePathSegment(workspaceName)
        return try await execute(method: "GET", url: "\(try await base())/api/projects/\(name)/linear/labels")
    }

    func getLinearStates(workspaceName: String) async throws -> [LinearStateDto] {
        let name = Self.encodePathSegment(workspaceName)
        return try await execute(method: "GET", url: "\(try await base())/api/projects/\(name)/linear/states")
    }

    /// Always asks for the remote-tracking rows: the flag shields *older
    /// clients* from a kind they would offer for delete, and an older agent
    /// ignores it.
    func getGitItems(workspaceName: String) async throws -> GitItemsResponse {
        let name = Self.encodePathSegment(workspaceName)
        return try await execute(method: "GET", url: "\(try await base())/api/projects/\(name)/git/items?remote=true")
    }

    /// `refresh` makes the agent fetch the remotes even when it fetched moments ago.
    func getWorktreeBases(workspaceName: String, refresh: Bool = false) async throws -> WorktreeBasesResponse {
        let name = Self.encodePathSegment(workspaceName)
        let query = refresh ? "?refresh=true" : ""
        return try await execute(method: "GET", url: "\(try await base())/api/projects/\(name)/git/worktree-bases\(query)")
    }

    func createGitBranch(workspaceName: String, request: GitBranchCreateRequest) async throws -> GitBranchResponse {
        let name = Self.encodePathSegment(workspaceName)
        return try await execute(method: "POST", url: "\(try await base())/api/projects/\(name)/git/branches", body: request)
    }

    func checkoutGitRef(workspaceName: String, request: GitCheckoutRequest) async throws -> GitBranchResponse {
        let name = Self.encodePathSegment(workspaceName)
        return try await execute(method: "POST", url: "\(try await base())/api/projects/\(name)/git/checkout", body: request)
    }

    func deleteGitItems(workspaceName: String, request: GitDeleteRequest) async throws -> GitDeleteResponse {
        let name = Self.encodePathSegment(workspaceName)
        return try await execute(method: "POST", url: "\(try await base())/api/projects/\(name)/git/items:delete", body: request)
    }

    /// `POST /api/projects/{name}/git/delete-jobs` — the same batch as a
    /// background job (`capabilities.git.delete_jobs`); answers `202` at once.
    func startGitDeleteJob(workspaceName: String, request: GitDeleteRequest) async throws -> GitDeleteJobResponse {
        let name = Self.encodePathSegment(workspaceName)
        return try await execute(method: "POST", url: "\(try await base())/api/projects/\(name)/git/delete-jobs", body: request)
    }

    /// `GET /api/projects/{name}/git/delete-jobs/{job_id}`.
    func getGitDeleteJob(workspaceName: String, jobId: String) async throws -> GitDeleteJobResponse {
        let name = Self.encodePathSegment(workspaceName)
        let job = Self.encodePathSegment(jobId)
        return try await execute(method: "GET", url: "\(try await base())/api/projects/\(name)/git/delete-jobs/\(job)")
    }

    /// `GET /api/sessions/{id}/git/status?etag=` — the session-scoped Changes
    /// list. A matching `etag` answers `200 {unchanged: true}` (never 304, which
    /// `execute` would reject as an empty body), so the caller keeps its cached
    /// body.
    func getSessionGitStatus(sessionId: String, etag: String? = nil) async throws -> GitStatusResponse {
        let query = etag.map { "?etag=\(Self.encodeQueryValue($0))" } ?? ""
        return try await execute(method: "GET", url: "\(try await base())/api/sessions/\(try WireID.sessionPathSegment(sessionId))/git/status\(query)")
    }

    /// `GET /api/sessions/{id}/git/diff?path=&scope=&context=&orig_path=`.
    /// `origPath` is the status entry's rename source; without it a
    /// pathspec-limited `git diff -M` cannot see the rename.
    func getSessionGitDiff(
        sessionId: String,
        path: String,
        scope: String,
        context: Int = 3,
        origPath: String? = nil
    ) async throws -> GitDiffResponse {
        var query = "?path=\(Self.encodeQueryValue(path))&scope=\(Self.encodeQueryValue(scope))&context=\(context)"
        if let origPath {
            query += "&orig_path=\(Self.encodeQueryValue(origPath))"
        }
        return try await execute(method: "GET", url: "\(try await base())/api/sessions/\(try WireID.sessionPathSegment(sessionId))/git/diff\(query)")
    }

    /// `POST /api/sessions/{id}/git/stage` — `git add -A` limited to `paths`.
    func stageSessionGit(sessionId: String, paths: [String]) async throws {
        let _: GitMutationResponse = try await execute(
            method: "POST",
            url: "\(try await base())/api/sessions/\(try WireID.sessionPathSegment(sessionId))/git/stage",
            body: GitPathsRequest(paths: paths)
        )
    }

    /// `POST /api/sessions/{id}/git/unstage` — a staged rename needs both its paths.
    func unstageSessionGit(sessionId: String, paths: [String]) async throws {
        let _: GitMutationResponse = try await execute(
            method: "POST",
            url: "\(try await base())/api/sessions/\(try WireID.sessionPathSegment(sessionId))/git/unstage",
            body: GitPathsRequest(paths: paths)
        )
    }

    /// `POST /api/sessions/{id}/git/discard` — throws working-tree changes away;
    /// the caller confirms first.
    func discardSessionGit(sessionId: String, paths: [String], scope: String) async throws {
        let _: GitMutationResponse = try await execute(
            method: "POST",
            url: "\(try await base())/api/sessions/\(try WireID.sessionPathSegment(sessionId))/git/discard",
            body: GitDiscardRequest(paths: paths, scope: scope)
        )
    }

    /// `GET /api/sessions/{id}/git/commit/context` — author identity and the
    /// previous commit for the commit sheet.
    func getSessionGitCommitContext(sessionId: String) async throws -> GitCommitContextResponse {
        try await execute(method: "GET", url: "\(try await base())/api/sessions/\(try WireID.sessionPathSegment(sessionId))/git/commit/context")
    }

    /// `POST /api/sessions/{id}/git/commit` — commits the staged set only.
    func commitSessionGit(sessionId: String, request: GitCommitRequest) async throws -> GitCommitResponse {
        try await execute(method: "POST", url: "\(try await base())/api/sessions/\(try WireID.sessionPathSegment(sessionId))/git/commit", body: request)
    }

    /// `POST /api/sessions/{id}/git/fetch|pull|push` — starts a job; the answer
    /// is its first snapshot, not its result.
    func startSessionGitJob(
        sessionId: String,
        op: String,
        pullMode: String = GitPullRequest.modeFFOnly,
        force: Bool = false
    ) async throws -> GitJobResponse {
        let prefix = "\(try await base())/api/sessions/\(try WireID.sessionPathSegment(sessionId))/git"
        switch op {
        case GitJobResponse.opFetch:
            return try await execute(method: "POST", url: "\(prefix)/fetch", rawBody: Data())
        case GitJobResponse.opPull:
            return try await execute(method: "POST", url: "\(prefix)/pull", body: GitPullRequest(mode: pullMode))
        default:
            return try await execute(method: "POST", url: "\(prefix)/push", body: GitPushRequest(force: force))
        }
    }

    /// `POST /api/sessions/{id}/git/rebase` — runs the rebase to completion or its first stop.
    func rebaseSessionGit(sessionId: String, onto: String) async throws -> GitRebaseResponse {
        try await execute(
            method: "POST",
            url: "\(try await base())/api/sessions/\(try WireID.sessionPathSegment(sessionId))/git/rebase",
            body: GitRebaseRequest(onto: onto)
        )
    }

    /// `POST /api/sessions/{id}/git/rebase/continue|skip|abort`.
    func stepSessionGitRebase(sessionId: String, step: String) async throws -> GitRebaseResponse {
        try await execute(
            method: "POST",
            url: "\(try await base())/api/sessions/\(try WireID.sessionPathSegment(sessionId))/git/rebase/\(Self.encodePathSegment(step))",
            rawBody: Data()
        )
    }

    /// `GET /api/sessions/{id}/files?q=&limit=` — the agent's best matches for
    /// an `@` mention in a chat session's folder.
    func listSessionFiles(sessionId: String, q: String, limit: Int) async throws -> SessionFilesResponse {
        let query = "?q=\(Self.encodeQueryValue(q))&limit=\(limit)"
        let id = try WireID.sessionPathSegment(sessionId)
        return try await execute(method: "GET", url: "\(try await base())/api/sessions/\(id)/files\(query)")
    }

    /// `GET /api/fs/dirs?path=[&q=]` — subdirectory names for the path fields' suggestions.
    func listDirs(path: String, q: String?) async throws -> FsDirsResponse {
        var query = "?path=\(Self.encodeQueryValue(path))"
        if let q { query += "&q=\(Self.encodeQueryValue(q))" }
        return try await execute(method: "GET", url: "\(try await base())/api/fs/dirs\(query)")
    }

    /// `GET /api/sessions/{id}/git/conflict?path=` — one conflicted file for the resolver.
    func getSessionGitConflict(sessionId: String, path: String) async throws -> GitConflictResponse {
        let query = "?path=\(Self.encodeQueryValue(path))"
        return try await execute(
            method: "GET",
            url: "\(try await base())/api/sessions/\(try WireID.sessionPathSegment(sessionId))/git/conflict\(query)"
        )
    }

    /// `POST /api/sessions/{id}/git/conflict/resolve` — writes the file and,
    /// unless it is a draft, marks it resolved.
    func resolveSessionGitConflict(
        sessionId: String,
        path: String,
        token: String,
        content: String,
        markResolved: Bool
    ) async throws {
        let _: GitMutationResponse = try await execute(
            method: "POST",
            url: "\(try await base())/api/sessions/\(try WireID.sessionPathSegment(sessionId))/git/conflict/resolve",
            body: GitConflictResolveRequest(
                path: path, token: token, content: content, mark_resolved: markResolved
            )
        )
    }

    /// `POST /api/sessions/{id}/git/conflict/take` — `side` is `ours` or `theirs`.
    func takeSessionGitConflict(sessionId: String, path: String, side: String) async throws {
        let _: GitMutationResponse = try await execute(
            method: "POST",
            url: "\(try await base())/api/sessions/\(try WireID.sessionPathSegment(sessionId))/git/conflict/take",
            body: GitConflictTakeRequest(path: path, side: side)
        )
    }

    /// `POST /api/sessions/{id}/git/conflict/restore` — rebuilds the conflict; a
    /// `token` refuses it once the file moved on under an open editor.
    func restoreSessionGitConflict(
        sessionId: String,
        path: String,
        style: String = GitConflictRestoreRequest.styleMerge,
        token: String? = nil
    ) async throws {
        let _: GitMutationResponse = try await execute(
            method: "POST",
            url: "\(try await base())/api/sessions/\(try WireID.sessionPathSegment(sessionId))/git/conflict/restore",
            body: GitConflictRestoreRequest(path: path, style: style, token: token)
        )
    }

    /// `GET /api/sessions/{id}/git/jobs/{job_id}` — the reconcile poll's snapshot.
    func getSessionGitJob(sessionId: String, jobId: String) async throws -> GitJobResponse {
        try await execute(method: "GET", url: "\(try await base())/api/sessions/\(try WireID.sessionPathSegment(sessionId))/git/jobs/\(Self.encodePathSegment(jobId))")
    }

    /// `POST /api/sessions/{id}/git/jobs/{job_id}/cancel` — kills the job's git tree.
    func cancelSessionGitJob(sessionId: String, jobId: String) async throws -> GitJobResponse {
        try await execute(
            method: "POST",
            url: "\(try await base())/api/sessions/\(try WireID.sessionPathSegment(sessionId))/git/jobs/\(Self.encodePathSegment(jobId))/cancel",
            rawBody: Data()
        )
    }

    // MARK: - Voice input

    func getVoiceStatus() async throws -> VoiceStatusResponse {
        try await execute(method: "GET", url: "\(try await base())/api/voice/status")
    }

    func installVoice() async throws -> VoiceStatusResponse {
        try await execute(method: "POST", url: "\(try await base())/api/voice/install", body: VoiceInstallRequest())
    }

    func cancelVoiceInstall() async throws -> VoiceStatusResponse {
        try await execute(method: "POST", url: "\(try await base())/api/voice/install/cancel", rawBody: Data("{}".utf8))
    }

    func removeVoice() async throws -> VoiceStatusResponse {
        try await execute(method: "DELETE", url: "\(try await base())/api/voice/model")
    }

    func createVoiceDictation(sessionId: String?) async throws -> VoiceDictationResponse {
        try await execute(
            method: "POST",
            url: "\(try await base())/api/voice/dictations",
            body: VoiceDictationCreateRequest(session_id: sessionId)
        )
    }

    func appendVoiceAudio(dictationId: String, seq: Int, pcm16B64: String) async throws {
        try await executeRaw(
            method: "POST",
            url: "\(try await base())/api/voice/dictations/\(Self.encodePathSegment(dictationId))/audio",
            body: VoiceDictationAudioRequest(seq: seq, pcm16_b64: pcm16B64)
        )
    }

    func finishVoiceDictation(dictationId: String, lastSeq: Int) async throws -> VoiceDictationResultResponse {
        try await execute(
            method: "POST",
            url: "\(try await base())/api/voice/dictations/\(Self.encodePathSegment(dictationId))/finish",
            body: VoiceDictationFinishRequest(last_seq: lastSeq)
        )
    }

    /// 204 with no body, hence the raw path (`execute` refuses an empty body).
    func deleteVoiceDictation(dictationId: String) async throws {
        try await executeRaw(
            method: "DELETE",
            url: "\(try await base())/api/voice/dictations/\(Self.encodePathSegment(dictationId))"
        )
    }

    func cleanupVoiceTranscript(text: String, kind: String) async throws -> VoiceCleanupResponse {
        try await execute(
            method: "POST",
            url: "\(try await base())/api/voice/cleanup",
            body: VoiceCleanupRequest(text: text, kind: kind)
        )
    }

    func setVoiceCleanup(enabled: Bool) async throws -> VoiceStatusResponse {
        try await execute(
            method: "PUT",
            url: "\(try await base())/api/voice/cleanup/settings",
            body: VoiceCleanupSettingsRequest(enabled: enabled)
        )
    }

    func getAgentSettings() async throws -> AgentSettingsResponse {
        try await execute(method: "GET", url: "\(try await base())/api/agent/settings")
    }

    /// The agent applies it before it answers; a failure to apply is
    /// `keep_awake.state`, not an error.
    func setKeepAwake(enabled: Bool) async throws -> AgentSettingsResponse {
        try await execute(
            method: "PUT",
            url: "\(try await base())/api/agent/settings/keep_awake",
            body: KeepAwakeSettingsRequest(enabled: enabled)
        )
    }

    func setContinueInterruptedChats(enabled: Bool) async throws -> AgentSettingsResponse {
        try await execute(
            method: "PUT",
            url: "\(try await base())/api/agent/settings/continue_interrupted_chats",
            body: ContinueInterruptedChatsRequest(enabled: enabled)
        )
    }

    /// The agent checks the key with Google first (up to about 10 s).
    func saveAntigravityKey(_ apiKey: String) async throws -> AntigravityKeySaveResponse {
        try await execute(
            method: "PUT",
            url: "\(try await base())/api/agent/settings/antigravity_key",
            body: AntigravityKeySaveRequest(api_key: apiKey)
        )
    }

    func removeAntigravityKey() async throws -> AgentSettingsResponse {
        try await execute(method: "DELETE", url: "\(try await base())/api/agent/settings/antigravity_key")
    }

    func setAntigravityUseFor(_ useFor: [String]) async throws -> AgentSettingsResponse {
        try await execute(
            method: "PUT",
            url: "\(try await base())/api/agent/settings/antigravity_use_for",
            body: AntigravityUseForRequest(use_for: useFor)
        )
    }

    /// "Allow previews"; turning it off closes every preview of the agent.
    /// `409 unencrypted_consent_required` in strict mode without `acceptUnencrypted`.
    func setPreviewsAllowed(_ allowed: Bool, acceptUnencrypted: Bool = false) async throws -> AgentSettingsResponse {
        try await execute(
            method: "PUT",
            url: "\(try await base())/api/agent/settings/previews",
            body: PreviewsSettingsRequest(allowed: allowed, accept_unencrypted: acceptUnencrypted ? true : nil)
        )
    }

    // MARK: - Dev-server previews

    /// Every open grant of the agent, and the port hints of `sessionId` (none when nil).
    func getPreviews(sessionId: String?) async throws -> PreviewsResponse {
        let query = sessionId.map { "?session_id=\(Self.encodeQueryValue($0))" } ?? ""
        return try await execute(method: "GET", url: "\(try await base())/api/previews\(query)")
    }

    /// `201` with a new grant, or `200` with the one that is open for `port` already.
    func createPreview(port: Int, sessionId: String?) async throws -> PreviewGrant {
        try await execute(
            method: "POST",
            url: "\(try await base())/api/previews",
            body: CreatePreviewRequest(port: port, session_id: sessionId)
        )
    }

    /// `404 grant_not_found` when the grant is not open.
    func deletePreview(grantId: String) async throws {
        try await executeRaw(
            method: "DELETE",
            url: "\(try await base())/api/previews/\(Self.encodePathSegment(grantId))"
        )
    }

    func getAutoScanList() async throws -> AutoScanListResponse {
        try await execute(method: "GET", url: "\(try await base())/api/autoscan/list")
    }

    func startAutoScan(workspaceName: String, claudeOptions: ClaudeOptionsModel? = nil) async throws {
        try await startAutoScan(StartScanRequest(workspace_name: workspaceName, claude_options: claudeOptions))
    }

    func startAutoScan(_ request: StartScanRequest) async throws {
        try await executeRaw(method: "POST", url: "\(try await base())/api/autoscan/start", body: request)
    }

    func getGitHubScanStatus(workspaceName: String) async throws -> GitHubStatusResponse {
        let query = "?project_name=\(Self.encodeQueryValue(workspaceName))"
        return try await execute(method: "GET", url: "\(try await base())/api/autoscan/github/status\(query)")
    }

    func getGitHubScanLabels(workspaceName: String) async throws -> GitHubLabelsResponse {
        let query = "?project_name=\(Self.encodeQueryValue(workspaceName))"
        return try await execute(method: "GET", url: "\(try await base())/api/autoscan/github/labels\(query)")
    }

    func getAutoScanTemplates() async throws -> AutoScanTemplatesResponse {
        try await execute(method: "GET", url: "\(try await base())/api/autoscan/templates")
    }

    func saveAutoScanTemplate(_ request: SaveAutoScanTemplateRequest) async throws -> AutoScanTemplatesResponse {
        try await execute(method: "POST", url: "\(try await base())/api/autoscan/templates", body: request)
    }

    func deleteAutoScanTemplate(id: String) async throws -> AutoScanTemplatesResponse {
        let segment = Self.encodePathSegment(id)
        return try await execute(method: "DELETE", url: "\(try await base())/api/autoscan/templates/\(segment)")
    }

    /// `POST /api/autoscan/github/setup` — answers with the terminal session
    /// that runs the installer or `gh auth login`.
    func startGitHubSetup(_ request: GitHubSetupRequest) async throws -> SessionResponse {
        try await execute(method: "POST", url: "\(try await base())/api/autoscan/github/setup", body: request)
    }

    func stopAutoScan(workspaceName: String) async throws {
        try await executeRaw(method: "POST", url: "\(try await base())/api/autoscan/stop", body: StopScanRequest(workspace_name: workspaceName))
    }

    func runAutoScanNow(workspaceName: String) async throws -> RunNowResponse {
        try await execute(method: "POST", url: "\(try await base())/api/autoscan/run-now", body: RunNowRequest(workspace_name: workspaceName))
    }

    // MARK: - Custom agent types on the agent

    /// The types of this computer, on an agent with
    /// `capabilities.custom_agent_types.local`. Every other agent has none.
    func listCustomAgentTypes() async throws -> CustomAgentTypesResponse {
        try await execute(method: "GET", url: "\(try await base())/api/custom-agent-types")
    }

    func createCustomAgentType(_ request: CreateCustomAgentTypeRequest) async throws -> CustomAgentTypeDto {
        try await execute(method: "POST", url: "\(try await base())/api/custom-agent-types", body: request)
    }

    func updateCustomAgentType(typeId: String, update: UpdateCustomAgentTypeRequest) async throws -> CustomAgentTypeDto {
        let segment = try Self.customTypeSegment(typeId)
        return try await execute(method: "PATCH", url: "\(try await base())/api/custom-agent-types/\(segment)", body: update)
    }

    func deleteCustomAgentType(typeId: String) async throws {
        let segment = try Self.customTypeSegment(typeId)
        try await executeRaw(method: "DELETE", url: "\(try await base())/api/custom-agent-types/\(segment)")
    }

    /// A type ID is 12 lowercase hex digits. Another ID never goes into the
    /// path: it gets the answer for a type that the computer does not have.
    private static func customTypeSegment(_ typeId: String) throws -> String {
        let isTypeId = typeId.utf8.count == 12 && typeId.utf8.allSatisfy { byte in
            (UInt8(ascii: "0")...UInt8(ascii: "9")).contains(byte) || (UInt8(ascii: "a")...UInt8(ascii: "f")).contains(byte)
        }
        guard isTypeId else {
            throw APIError(code: 404, errorBody: #"{"detail":"Custom agent type not found"}"#)
        }
        return typeId
    }

    // MARK: - Plumbing

    /// Java `URLEncoder.encode(name, "UTF-8").replace("+", "%20")` parity:
    /// alphanumerics plus `.-*_` stay literal, everything else (including
    /// spaces and slashes) percent-encodes as UTF-8.
    static func encodePathSegment(_ name: String) -> String {
        var allowed = CharacterSet.alphanumerics
        allowed.insert(charactersIn: ".-*_")
        return name.addingPercentEncoding(withAllowedCharacters: allowed) ?? name
    }

    /// Query values take the same strict set: Starlette's `parse_qsl` reads a
    /// raw `+` as a space and `&`/`#` end the value, so all of them must
    /// percent-encode (OkHttp `addQueryParameter` parity on Android).
    static func encodeQueryValue(_ value: String) -> String {
        encodePathSegment(value)
    }

    private func base() async throws -> String {
        guard let address = await agent(), WireID.isValidAgentId(address.agentId) else {
            throw AgentURLNotConfiguredError()
        }
        return RelayRouting.agentRESTBaseURL(relayServerURL: address.relayServerURL, agentId: address.agentId)
    }

    private func execute<T: Decodable>(method: String, url: String, rawBody: Data? = nil) async throws -> T {
        let (data, response) = try await send(method: method, url: url, body: rawBody)
        guard !data.isEmpty else {
            throw APIError(code: response.statusCode, errorBody: "Empty response body")
        }
        return try WireJSON.decoder().decode(T.self, from: data)
    }

    private func execute<T: Decodable, Body: Encodable>(method: String, url: String, body: Body) async throws -> T {
        let encoded = try WireJSON.encoder().encode(body)
        return try await execute(method: method, url: url, rawBody: encoded)
    }

    private func executeRaw(method: String, url: String, rawBody: Data? = nil) async throws {
        _ = try await send(method: method, url: url, body: rawBody)
    }

    private func executeRaw<Body: Encodable>(method: String, url: String, body: Body) async throws {
        let encoded = try WireJSON.encoder().encode(body)
        try await executeRaw(method: method, url: url, rawBody: encoded)
    }

    private func send(method: String, url: String, body: Data?) async throws -> (Data, HTTPURLResponse) {
        guard let requestURL = URL(string: url) else {
            throw APIError(code: -1, errorBody: "Invalid URL: \(url)")
        }
        // A call that is not exactly an agent API call of a valid agent goes nowhere.
        guard let target = await agent().flatMap({ RelayRouting.proxyTarget(of: url, for: $0) }) else {
            throw APIError(code: 503, errorBody: SecureRequestChannel.unavailableBody)
        }
        if case .blocked(let block) = secure.route(agentId: target.agentId) {
            throw APIError(code: 503, errorBody: SecureRequestChannel.blockedBody(block))
        }
        return try await secureSend(method: method, url: requestURL, target: target, body: body)
    }

    /// The call on the agent's request channel, with the status codes and the
    /// error bodies of the agent's HTTP API. The access token travels in the URL
    /// of the channel's connection, so a refused token (close code 4001) gets the
    /// one reactive refresh that a 401 gets.
    private func secureSend(
        method: String,
        url: URL,
        target: RelayRouting.ProxyTarget,
        body: Data?
    ) async throws -> (Data, HTTPURLResponse) {
        guard let token = await tokens.validToken() else {
            throw APIError(code: 401, errorBody: Self.sessionExpiredBody)
        }
        let request = AgentChannelRequest(
            requestId: secure.newRequestId(),
            method: method,
            path: target.path,
            query: target.query,
            body: body
        )
        let response: AgentChannelResponse
        do {
            response = try await secure.send(
                request, agentId: target.agentId, relayServerURL: target.relayServerURL, token: token.value
            )
        } catch SecureRequestError.tokenRejected {
            // The connection never opened, so the call did not run: the same
            // request ID goes out again.
            guard !token.justRefreshed, let refreshed = await tokens.refreshedToken() else {
                throw APIError(code: 401, errorBody: Self.sessionExpiredBody)
            }
            do {
                response = try await secure.send(
                    request, agentId: target.agentId, relayServerURL: target.relayServerURL, token: refreshed
                )
            } catch SecureRequestError.tokenRejected {
                throw APIError(code: 401, errorBody: Self.sessionExpiredBody)
            }
        }
        guard (200...299).contains(response.status) else {
            throw APIError(code: response.status, errorBody: String(decoding: response.body, as: UTF8.self))
        }
        guard let http = HTTPURLResponse(url: url, statusCode: response.status, httpVersion: nil, headerFields: nil) else {
            throw APIError(code: -1, errorBody: "Non-HTTP response")
        }
        return (response.body, http)
    }
}
