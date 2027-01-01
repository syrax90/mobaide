package com.mobaide.app.data.network

import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.network.dto.AgentSettingsResponse
import com.mobaide.app.data.network.dto.AntigravityKeyRequest
import com.mobaide.app.data.network.dto.AntigravityKeySaveResponse
import com.mobaide.app.data.network.dto.AntigravityUseForRequest
import com.mobaide.app.data.network.dto.AutoScanListResponse
import com.mobaide.app.data.network.dto.AutoScanTemplatesResponse
import com.mobaide.app.data.network.dto.ChatRespondRequest
import com.mobaide.app.data.network.dto.ChatRespondResponse
import com.mobaide.app.data.network.dto.ChatStoredSessionsResponse
import com.mobaide.app.data.network.dto.ClaudeOptionsModel
import com.mobaide.app.data.network.dto.CodexLoginRequest
import com.mobaide.app.data.network.dto.CodexLoginResponse
import com.mobaide.app.data.network.dto.ContinueInterruptedChatsRequest
import com.mobaide.app.data.network.dto.CreateCustomAgentTypeRequest
import com.mobaide.app.data.network.dto.CreateSessionRequest
import com.mobaide.app.data.network.dto.CustomAgentTypeDto
import com.mobaide.app.data.network.dto.CustomAgentTypesResponse
import com.mobaide.app.data.network.dto.UpdateCustomAgentTypeRequest
import com.mobaide.app.data.network.dto.ForceUpdateResponse
import com.mobaide.app.data.network.dto.FsDirsResponse
import com.mobaide.app.data.network.dto.SessionFilesResponse
import com.mobaide.app.data.network.dto.GitCommitContextResponse
import com.mobaide.app.data.network.dto.GitCommitRequest
import com.mobaide.app.data.network.dto.GitCommitResponse
import com.mobaide.app.data.network.dto.GitConflictResolveRequest
import com.mobaide.app.data.network.dto.GitConflictResponse
import com.mobaide.app.data.network.dto.GitConflictRestoreRequest
import com.mobaide.app.data.network.dto.GitConflictTakeRequest
import com.mobaide.app.data.network.dto.GitDeleteRequest
import com.mobaide.app.data.network.dto.GitHubLabelsResponse
import com.mobaide.app.data.network.dto.GitHubSetupRequest
import com.mobaide.app.data.network.dto.GitHubStatusDto
import com.mobaide.app.data.network.dto.GitCheckoutRequest
import com.mobaide.app.data.network.dto.GitBranchResponse
import com.mobaide.app.data.network.dto.GitBranchCreateRequest
import com.mobaide.app.data.network.dto.GitDeleteJobResponse
import com.mobaide.app.data.network.dto.GitDeleteResponse
import com.mobaide.app.data.network.dto.GitDiffResponse
import com.mobaide.app.data.network.dto.GitDiscardRequest
import com.mobaide.app.data.network.dto.GitItemsResponse
import com.mobaide.app.data.network.dto.GitJobResponse
import com.mobaide.app.data.network.dto.GitMutationResponse
import com.mobaide.app.data.network.dto.GitPathsRequest
import com.mobaide.app.data.network.dto.GitPullRequest
import com.mobaide.app.data.network.dto.GitPushRequest
import com.mobaide.app.data.network.dto.GitRebaseRequest
import com.mobaide.app.data.network.dto.GitRebaseResponse
import com.mobaide.app.data.network.dto.GitStatusResponse
import com.mobaide.app.data.network.dto.KeepAwakeSettingsRequest
import com.mobaide.app.data.network.dto.CreatePreviewRequest
import com.mobaide.app.data.network.dto.PreviewGrant
import com.mobaide.app.data.network.dto.PreviewsResponse
import com.mobaide.app.data.network.dto.PreviewsSettingsRequest
import com.mobaide.app.data.network.dto.LinearLabelDto
import com.mobaide.app.data.network.dto.LinearStateDto
import com.mobaide.app.data.network.dto.SaveAutoScanTemplateRequest
import com.mobaide.app.data.network.dto.WorkspaceInfo
import com.mobaide.app.data.network.dto.WorkspaceOrderRequest
import com.mobaide.app.data.network.dto.WorkspaceUpdate
import com.mobaide.app.data.network.dto.WorkspaceWrite
import com.mobaide.app.data.network.dto.RunNowRequest
import com.mobaide.app.data.network.dto.RunNowResponse
import com.mobaide.app.data.network.dto.ScrollbackResponse
import com.mobaide.app.data.network.dto.SessionResponse
import com.mobaide.app.data.network.dto.StartScanRequest
import com.mobaide.app.data.network.dto.StopScanRequest
import com.mobaide.app.data.network.dto.VersionInfoResponse
import com.mobaide.app.data.network.dto.VoiceCleanupRequest
import com.mobaide.app.data.network.dto.VoiceCleanupResponse
import com.mobaide.app.data.network.dto.VoiceCleanupSettingsRequest
import com.mobaide.app.data.network.dto.VoiceDictationAudioRequest
import com.mobaide.app.data.network.dto.VoiceDictationAudioResponse
import com.mobaide.app.data.network.dto.VoiceDictationCreateRequest
import com.mobaide.app.data.network.dto.VoiceDictationFinishRequest
import com.mobaide.app.data.network.dto.VoiceDictationResponse
import com.mobaide.app.data.network.dto.VoiceDictationResultResponse
import com.mobaide.app.data.network.dto.VoiceInstallRequest
import com.mobaide.app.data.network.dto.VoiceStatusResponse
import com.mobaide.app.data.network.dto.WorktreeBasesResponse
import com.mobaide.app.data.securechannel.isValidSessionId
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import java.net.URLEncoder

/**
 * An agent's REST API at the address [agentBaseUrl] gives for each call. The
 * app's instance serves the connected agent; another agent's calls build one
 * on that agent's relay address and token ([com.mobaide.app.data.events.OtherAgentChannels]).
 */
class RestApi(
    private val client: OkHttpClient,
    private val agentBaseUrl: () -> String?,
) {
    constructor(client: OkHttpClient, tokenStore: TokenStore) : this(client, tokenStore::getEffectiveBaseUrl)

    // coerceInputValues no longer touches unknown SessionKind strings (they
    // decode verbatim via SessionKindSerializer's STRING descriptor, proto-v7);
    // it is kept so an explicit `"kind": null` still falls back to
    // SessionResponse.kind's default instead of throwing.
    private val json = Json { ignoreUnknownKeys = true; coerceInputValues = true }

    // Dedicated encoder for `WorkspaceUpdate`: `explicitNulls = false` +
    // `encodeDefaults = false` drop null/default fields from the wire, so the
    // server's "omitted = keep existing value" three-state semantics (rename,
    // linear_api_key, conda_env, default_flags) work correctly. Do NOT use
    // this for `WorkspaceWrite`: we want `default_flags = emptyMap()` to be
    // encoded as `"default_flags": {}`, not dropped.
    private val jsonForUpdate = Json {
        ignoreUnknownKeys = true
        explicitNulls = false
        encodeDefaults = false
    }
    private val jsonMediaType = "application/json".toMediaType()

    private fun baseUrl(): String = agentBaseUrl()
        ?: throw IllegalStateException("Agent URL not configured")

    /**
     * A session ID goes into the path as one segment. One that could change
     * the shape of the route (also from a notification or a link) is refused
     * before any request is built.
     */
    private fun sessionSegment(sessionId: String): String {
        if (!isValidSessionId(sessionId)) throw ApiException(400, """{"detail":"Invalid session ID"}""")
        return sessionId
    }

    private fun sessionUrl(sessionId: String): HttpUrl.Builder =
        baseUrl().toHttpUrl().newBuilder()
            .addPathSegment("api")
            .addPathSegment("sessions")
            .addPathSegment(sessionSegment(sessionId))

    suspend fun forceAgentUpdate(): ForceUpdateResponse {
        val body = "".toRequestBody(jsonMediaType)
        val request = Request.Builder()
            .url("${baseUrl()}/api/agent/update/force_now")
            .post(body)
            .build()
        return execute(request)
    }

    suspend fun getAgentVersion(): VersionInfoResponse {
        val request = Request.Builder()
            .url("${baseUrl()}/api/version")
            .get()
            .build()
        return execute(request)
    }

    // Note: token refresh is handled exclusively by SessionManager, which
    // uses a dedicated bare OkHttpClient with no AuthInterceptor and
    // single-flight coalesces concurrent callers through an
    // AtomicReference<Deferred<RefreshResult>>. A RestApi.refreshToken
    // method would go through the authenticated client and bypass that
    // coordination — exactly the second independent refresh path that
    // produced the original crash. Do not re-introduce it here.

    suspend fun createSession(createRequest: CreateSessionRequest): SessionResponse {
        val body = json.encodeToString(createRequest).toRequestBody(jsonMediaType)
        val request = Request.Builder()
            .url("${baseUrl()}/api/sessions")
            .post(body)
            .build()
        return execute(request)
    }

    suspend fun listSessions(): List<SessionResponse> {
        val request = Request.Builder()
            .url("${baseUrl()}/api/sessions")
            .get()
            .build()
        return execute(request)
    }

    /** Cancellable: the resume picker supersedes a page when the folder scope changes. */
    suspend fun listChatSessions(kind: String, cwd: String?, cursor: String?): ChatStoredSessionsResponse {
        val url = baseUrl().toHttpUrl().newBuilder()
            .addPathSegment("api")
            .addPathSegment("chat")
            .addPathSegment(kind)
            .addPathSegment("sessions")
            .apply {
                if (cwd != null) addQueryParameter("cwd", cwd)
                if (cursor != null) addQueryParameter("cursor", cursor)
            }
            .build()
        return executeCancellable(Request.Builder().url(url).get().build())
    }

    /** `DELETE /api/chat/{kind}/sessions/{sessionId}`: the agent deletes (or, for Codex, archives) it. */
    suspend fun deleteChatSession(kind: String, sessionId: String) {
        val url = baseUrl().toHttpUrl().newBuilder()
            .addPathSegment("api")
            .addPathSegment("chat")
            .addPathSegment(kind)
            .addPathSegment("sessions")
            .addPathSegment(sessionSegment(sessionId))
            .build()
        executeRaw(Request.Builder().url(url).delete().build())
    }

    /** `POST /api/sessions/{id}/chat/respond`: answers the chat request a notification names. */
    suspend fun respondToChatRequest(sessionId: String, body: ChatRespondRequest) {
        val url = baseUrl().toHttpUrl().newBuilder()
            .addPathSegment("api")
            .addPathSegment("sessions")
            .addPathSegment(sessionSegment(sessionId))
            .addPathSegment("chat")
            .addPathSegment("respond")
            .build()
        val request = Request.Builder()
            .url(url)
            .post(json.encodeToString(body).toRequestBody(jsonMediaType))
            .build()
        // Cancellable: the notification action gives up after a few seconds.
        executeCancellable<ChatRespondResponse>(request)
    }

    /** Authenticate the host's Codex CLI with an OpenAI API key (stdin-piped,
     *  never persisted by app or agent). */
    suspend fun codexLogin(apiKey: String): CodexLoginResponse {
        val body = json.encodeToString(CodexLoginRequest(apiKey)).toRequestBody(jsonMediaType)
        val request = Request.Builder()
            .url("${baseUrl()}/api/codex/login")
            .post(body)
            .build()
        return execute(request)
    }

    suspend fun deleteSession(
        sessionId: String,
        force: Boolean = false,
        removeWorktree: Boolean = false,
    ): Unit {
        val url = sessionUrl(sessionId)
            .apply {
                if (force) addQueryParameter("force", "true")
                if (removeWorktree) addQueryParameter("remove_worktree", "true")
            }
            .build()
        val request = Request.Builder()
            .url(url)
            .delete()
            .build()
        executeRaw(request)
    }

    suspend fun getScrollback(sessionId: String, lines: Int = 1000): ScrollbackResponse {
        val request = Request.Builder()
            .url(
                sessionUrl(sessionId)
                    .addPathSegment("scrollback")
                    .addQueryParameter("lines", lines.toString())
                    .build(),
            )
            .get()
            .build()
        return execute(request)
    }

    suspend fun getWorkspaces(): List<WorkspaceInfo> {
        val request = Request.Builder()
            .url("${baseUrl()}/api/projects")
            .get()
            .build()
        return execute(request)
    }

    suspend fun createWorkspace(body: WorkspaceWrite): WorkspaceInfo {
        val payload = json.encodeToString(body).toRequestBody(jsonMediaType)
        val request = Request.Builder()
            .url("${baseUrl()}/api/projects")
            .post(payload)
            .build()
        return execute(request)
    }

    suspend fun updateWorkspace(currentName: String, body: WorkspaceUpdate): WorkspaceInfo {
        val payload = jsonForUpdate.encodeToString(body).toRequestBody(jsonMediaType)
        val request = Request.Builder()
            .url("${baseUrl()}/api/projects/${encodePathSegment(currentName)}")
            .put(payload)
            .build()
        return execute(request)
    }

    suspend fun deleteWorkspace(name: String) {
        val request = Request.Builder()
            .url("${baseUrl()}/api/projects/${encodePathSegment(name)}")
            .delete()
            .build()
        executeRaw(request)
    }

    suspend fun reorderWorkspaces(body: WorkspaceOrderRequest): List<WorkspaceInfo> {
        val payload = json.encodeToString(body).toRequestBody(jsonMediaType)
        val request = Request.Builder()
            .url("${baseUrl()}/api/projects/order")
            .patch(payload)
            .build()
        return execute(request)
    }

    suspend fun getLinearLabels(workspaceName: String): List<LinearLabelDto> {
        val request = Request.Builder()
            .url("${baseUrl()}/api/projects/${encodePathSegment(workspaceName)}/linear/labels")
            .get()
            .build()
        return execute(request)
    }

    suspend fun getLinearStates(workspaceName: String): List<LinearStateDto> {
        val request = Request.Builder()
            .url("${baseUrl()}/api/projects/${encodePathSegment(workspaceName)}/linear/states")
            .get()
            .build()
        return execute(request)
    }

    private fun encodePathSegment(name: String): String =
        URLEncoder.encode(name, "UTF-8").replace("+", "%20")

    // Always asks for the remote-tracking rows: the flag shields *older
    // clients* from a kind they would offer for delete, and an older agent
    // ignores it.
    suspend fun getGitItems(workspaceName: String): GitItemsResponse {
        val url = workspaceGitUrl(workspaceName, "items")
            .addQueryParameter("remote", "true")
            .build()
        return execute(Request.Builder().url(url).get().build())
    }

    /**
     * Cancellable: the new-session wizard drops a listing when the workspace changes.
     * [refresh] makes the agent fetch the remotes even when it fetched moments ago.
     */
    suspend fun getWorktreeBases(workspaceName: String, refresh: Boolean = false): WorktreeBasesResponse {
        val url = workspaceGitUrl(workspaceName, "worktree-bases")
            .apply { if (refresh) addQueryParameter("refresh", "true") }
            .build()
        return executeCancellable(Request.Builder().url(url).get().build())
    }

    suspend fun createGitBranch(
        workspaceName: String,
        body: GitBranchCreateRequest,
    ): GitBranchResponse {
        val payload = json.encodeToString(body).toRequestBody(jsonMediaType)
        val url = workspaceGitUrl(workspaceName, "branches").build()
        return execute(Request.Builder().url(url).post(payload).build())
    }

    suspend fun checkoutGitRef(
        workspaceName: String,
        body: GitCheckoutRequest,
    ): GitBranchResponse {
        val payload = json.encodeToString(body).toRequestBody(jsonMediaType)
        val url = workspaceGitUrl(workspaceName, "checkout").build()
        return execute(Request.Builder().url(url).post(payload).build())
    }

    /** Cancellable: the path field supersedes a listing as soon as the user moves on. */
    suspend fun listDirs(path: String, q: String?): FsDirsResponse {
        val url = baseUrl().toHttpUrl().newBuilder()
            .addPathSegment("api")
            .addPathSegment("fs")
            .addPathSegment("dirs")
            .addQueryParameter("path", path)
            .apply { if (q != null) addQueryParameter("q", q) }
            .build()
        return executeCancellable(Request.Builder().url(url).get().build())
    }

    private fun workspaceGitUrl(workspaceName: String, leaf: String): HttpUrl.Builder =
        baseUrl().toHttpUrl().newBuilder()
            .addPathSegment("api")
            .addPathSegment("projects")
            .addPathSegment(workspaceName)
            .addPathSegment("git")
            .addPathSegment(leaf)

    suspend fun deleteGitItems(
        workspaceName: String,
        body: GitDeleteRequest,
    ): GitDeleteResponse {
        val payload = json.encodeToString(body).toRequestBody(jsonMediaType)
        val request = Request.Builder()
            .url("${baseUrl()}/api/projects/${encodePathSegment(workspaceName)}/git/items:delete")
            .post(payload)
            .build()
        return execute(request)
    }

    suspend fun startGitDeleteJob(
        workspaceName: String,
        body: GitDeleteRequest,
    ): GitDeleteJobResponse {
        val payload = json.encodeToString(body).toRequestBody(jsonMediaType)
        val url = workspaceGitUrl(workspaceName, "delete-jobs").build()
        return execute(Request.Builder().url(url).post(payload).build())
    }

    suspend fun getGitDeleteJob(workspaceName: String, jobId: String): GitDeleteJobResponse {
        val url = workspaceGitUrl(workspaceName, "delete-jobs").addPathSegment(jobId).build()
        return executeCancellable(Request.Builder().url(url).get().build())
    }

    /** Cancellable: each keystroke after `@` supersedes the listing before it. */
    suspend fun listSessionFiles(sessionId: String, q: String, limit: Int): SessionFilesResponse {
        val url = baseUrl().toHttpUrl().newBuilder()
            .addPathSegment("api")
            .addPathSegment("sessions")
            .addPathSegment(sessionSegment(sessionId))
            .addPathSegment("files")
            .addQueryParameter("q", q)
            .addQueryParameter("limit", limit.toString())
            .build()
        return executeCancellable(Request.Builder().url(url).get().build())
    }

    suspend fun getSessionGitStatus(sessionId: String, etag: String?): GitStatusResponse {
        val url = sessionGitUrl(sessionId, "status")
            .apply { if (etag != null) addQueryParameter("etag", etag) }
            .build()
        return executeCancellable(Request.Builder().url(url).get().build())
    }

    suspend fun getSessionGitDiff(
        sessionId: String,
        path: String,
        scope: String,
        context: Int,
        origPath: String?,
    ): GitDiffResponse {
        val url = sessionGitUrl(sessionId, "diff")
            .addQueryParameter("path", path)
            .addQueryParameter("scope", scope)
            .addQueryParameter("context", context.toString())
            .apply { if (origPath != null) addQueryParameter("orig_path", origPath) }
            .build()
        return executeCancellable(Request.Builder().url(url).get().build())
    }

    suspend fun stageSessionGit(sessionId: String, body: GitPathsRequest): GitMutationResponse =
        postSessionGit(sessionId, "stage", json.encodeToString(body))

    suspend fun unstageSessionGit(sessionId: String, body: GitPathsRequest): GitMutationResponse =
        postSessionGit(sessionId, "unstage", json.encodeToString(body))

    suspend fun discardSessionGit(sessionId: String, body: GitDiscardRequest): GitMutationResponse =
        postSessionGit(sessionId, "discard", json.encodeToString(body))

    suspend fun getSessionGitCommitContext(sessionId: String): GitCommitContextResponse {
        val url = sessionGitUrl(sessionId, "commit").addPathSegment("context").build()
        return executeCancellable(Request.Builder().url(url).get().build())
    }

    suspend fun commitSessionGit(sessionId: String, body: GitCommitRequest): GitCommitResponse =
        postSessionGit(sessionId, "commit", json.encodeToString(body))

    suspend fun fetchSessionGit(sessionId: String): GitJobResponse =
        postSessionGit(sessionId, "fetch", "{}")

    suspend fun pullSessionGit(sessionId: String, body: GitPullRequest): GitJobResponse =
        postSessionGit(sessionId, "pull", json.encodeToString(body))

    suspend fun pushSessionGit(sessionId: String, body: GitPushRequest): GitJobResponse =
        postSessionGit(sessionId, "push", json.encodeToString(body))

    suspend fun rebaseSessionGit(sessionId: String, body: GitRebaseRequest): GitRebaseResponse =
        postSessionGit(sessionId, "rebase", json.encodeToString(body))

    /** `step` is `continue`, `skip` or `abort`: `POST …/git/rebase/<step>`. */
    suspend fun stepSessionGitRebase(sessionId: String, step: String): GitRebaseResponse =
        postJson(sessionGitUrl(sessionId, "rebase").addPathSegment(step).build(), "{}")

    suspend fun getSessionGitConflict(sessionId: String, path: String): GitConflictResponse {
        val url = sessionGitUrl(sessionId, "conflict").addQueryParameter("path", path).build()
        return executeCancellable(Request.Builder().url(url).get().build())
    }

    suspend fun resolveSessionGitConflict(
        sessionId: String,
        body: GitConflictResolveRequest,
    ): GitMutationResponse = postSessionGitConflict(sessionId, "resolve", json.encodeToString(body))

    suspend fun takeSessionGitConflict(
        sessionId: String,
        body: GitConflictTakeRequest,
    ): GitMutationResponse = postSessionGitConflict(sessionId, "take", json.encodeToString(body))

    suspend fun restoreSessionGitConflict(
        sessionId: String,
        body: GitConflictRestoreRequest,
    ): GitMutationResponse = postSessionGitConflict(sessionId, "restore", json.encodeToString(body))

    private suspend fun postSessionGitConflict(
        sessionId: String,
        leaf: String,
        payload: String,
    ): GitMutationResponse =
        postJson(sessionGitUrl(sessionId, "conflict").addPathSegment(leaf).build(), payload)

    suspend fun getSessionGitJob(sessionId: String, jobId: String): GitJobResponse {
        val url = sessionGitUrl(sessionId, "jobs").addPathSegment(jobId).build()
        return executeCancellable(Request.Builder().url(url).get().build())
    }

    suspend fun cancelSessionGitJob(sessionId: String, jobId: String): GitJobResponse {
        val url = sessionGitUrl(sessionId, "jobs")
            .addPathSegment(jobId)
            .addPathSegment("cancel")
            .build()
        return postJson(url, "{}")
    }

    // Plain `execute`, not the cancellable path: a mutation the agent has
    // already started runs to completion either way, so an abandoned caller
    // would only lose the answer, never the effect.
    private suspend inline fun <reified T> postSessionGit(
        sessionId: String,
        leaf: String,
        payload: String,
    ): T = postJson(sessionGitUrl(sessionId, leaf).build(), payload)

    private suspend inline fun <reified T> postJson(url: HttpUrl, payload: String): T {
        val request = Request.Builder()
            .url(url)
            .post(payload.toRequestBody(jsonMediaType))
            .build()
        return execute(request)
    }

    // HttpUrl.Builder rather than string concatenation: repo-relative paths carry
    // spaces, `#`, `%` and non-ASCII, and addQueryParameter encodes them all.
    private fun sessionGitUrl(sessionId: String, leaf: String): HttpUrl.Builder =
        baseUrl().toHttpUrl().newBuilder()
            .addPathSegment("api")
            .addPathSegment("sessions")
            .addPathSegment(sessionSegment(sessionId))
            .addPathSegment("git")
            .addPathSegment(leaf)

    suspend fun getVoiceStatus(): VoiceStatusResponse =
        executeCancellable(Request.Builder().url(voiceUrl("status").build()).get().build())

    suspend fun installVoice(): VoiceStatusResponse =
        postJson(voiceUrl("install").build(), json.encodeToString(VoiceInstallRequest()))

    suspend fun cancelVoiceInstall(): VoiceStatusResponse =
        postJson(voiceUrl("install", "cancel").build(), "{}")

    suspend fun removeVoice(): VoiceStatusResponse =
        execute(Request.Builder().url(voiceUrl("model").build()).delete().build())

    // Not cancellable on purpose: a dictation the agent opened must come back
    // with its id so it can be deleted, or it would hold one of the agent's
    // two slots until it expires.
    suspend fun createVoiceDictation(sessionId: String?): VoiceDictationResponse =
        postJson(
            voiceUrl("dictations").build(),
            json.encodeToString(VoiceDictationCreateRequest(session_id = sessionId)),
        )

    suspend fun appendVoiceAudio(
        dictationId: String,
        body: VoiceDictationAudioRequest,
    ): VoiceDictationAudioResponse = executeCancellable(
        Request.Builder()
            .url(voiceUrl("dictations", dictationId, "audio").build())
            .post(json.encodeToString(body).toRequestBody(jsonMediaType))
            .build(),
    )

    suspend fun finishVoiceDictation(dictationId: String, lastSeq: Int): VoiceDictationResultResponse =
        executeCancellable(
            Request.Builder()
                .url(voiceUrl("dictations", dictationId, "finish").build())
                .post(
                    json.encodeToString(VoiceDictationFinishRequest(last_seq = lastSeq))
                        .toRequestBody(jsonMediaType),
                )
                .build(),
        )

    suspend fun deleteVoiceDictation(dictationId: String) =
        executeRaw(Request.Builder().url(voiceUrl("dictations", dictationId).build()).delete().build())

    // Cancellable: a cancelled dictation stops waiting for its cleanup at once.
    suspend fun cleanupVoiceTranscript(text: String, kind: String): VoiceCleanupResponse =
        executeCancellable(
            Request.Builder()
                .url(voiceUrl("cleanup").build())
                .post(json.encodeToString(VoiceCleanupRequest(text, kind)).toRequestBody(jsonMediaType))
                .build(),
        )

    suspend fun setVoiceCleanupSettings(enabled: Boolean): VoiceStatusResponse =
        execute(
            Request.Builder()
                .url(voiceUrl("cleanup", "settings").build())
                .put(json.encodeToString(VoiceCleanupSettingsRequest(enabled)).toRequestBody(jsonMediaType))
                .build(),
        )

    private fun voiceUrl(vararg segments: String): HttpUrl.Builder =
        baseUrl().toHttpUrl().newBuilder()
            .addPathSegment("api")
            .addPathSegment("voice")
            .apply { segments.forEach { addPathSegment(it) } }

    suspend fun getAgentSettings(): AgentSettingsResponse =
        executeCancellable(Request.Builder().url(agentSettingsUrl().build()).get().build())

    /** The agent applies it before it answers; a failure to apply is `keep_awake.state`, not an error. */
    suspend fun setKeepAwake(enabled: Boolean): AgentSettingsResponse =
        execute(
            Request.Builder()
                .url(agentSettingsUrl("keep_awake").build())
                .put(json.encodeToString(KeepAwakeSettingsRequest(enabled)).toRequestBody(jsonMediaType))
                .build(),
        )

    suspend fun setContinueInterruptedChats(enabled: Boolean): AgentSettingsResponse =
        execute(
            Request.Builder()
                .url(agentSettingsUrl("continue_interrupted_chats").build())
                .put(json.encodeToString(ContinueInterruptedChatsRequest(enabled)).toRequestBody(jsonMediaType))
                .build(),
        )

    /** The agent asks Google about the key first, which can take ~10 s; `400 invalid_key` when Google refuses it. */
    suspend fun saveAntigravityKey(apiKey: String): AntigravityKeySaveResponse =
        execute(
            Request.Builder()
                .url(agentSettingsUrl("antigravity_key").build())
                .put(json.encodeToString(AntigravityKeyRequest(apiKey)).toRequestBody(jsonMediaType))
                .build(),
        )

    suspend fun removeAntigravityKey(): AgentSettingsResponse =
        execute(Request.Builder().url(agentSettingsUrl("antigravity_key").build()).delete().build())

    /** [useFor] replaces the whole set; `409 no_key` for a non-empty set while no key is saved. */
    suspend fun setAntigravityUseFor(useFor: List<String>): AgentSettingsResponse =
        execute(
            Request.Builder()
                .url(agentSettingsUrl("antigravity_use_for").build())
                .put(json.encodeToString(AntigravityUseForRequest(useFor)).toRequestBody(jsonMediaType))
                .build(),
        )

    /**
     * "Allow previews"; turning it off closes every preview of the agent.
     * `409 unencrypted_consent_required` in strict mode without [acceptUnencrypted].
     */
    suspend fun setPreviewsAllowed(allowed: Boolean, acceptUnencrypted: Boolean = false): AgentSettingsResponse =
        execute(
            Request.Builder()
                .url(agentSettingsUrl("previews").build())
                .put(
                    json.encodeToString(PreviewsSettingsRequest(allowed, acceptUnencrypted))
                        .toRequestBody(jsonMediaType),
                )
                .build(),
        )

    /** Every open grant of the agent, and the port hints of [sessionId] (none when null). */
    suspend fun getPreviews(sessionId: String?): PreviewsResponse =
        executeCancellable(
            Request.Builder()
                .url(previewsUrl().apply { if (sessionId != null) addQueryParameter("session_id", sessionId) }.build())
                .get()
                .build(),
        )

    /** `201` with a new grant, or `200` with the one that is open for [port] already. */
    suspend fun createPreview(port: Int, sessionId: String?): PreviewGrant =
        execute(
            Request.Builder()
                .url(previewsUrl().build())
                .post(json.encodeToString(CreatePreviewRequest(port, sessionId)).toRequestBody(jsonMediaType))
                .build(),
        )

    /** `404 grant_not_found` when the grant is not open. */
    suspend fun deletePreview(grantId: String) =
        executeRaw(Request.Builder().url(previewsUrl().addPathSegment(grantId).build()).delete().build())

    private fun previewsUrl(): HttpUrl.Builder =
        baseUrl().toHttpUrl().newBuilder()
            .addPathSegment("api")
            .addPathSegment("previews")

    private fun agentSettingsUrl(vararg segments: String): HttpUrl.Builder =
        baseUrl().toHttpUrl().newBuilder()
            .addPathSegment("api")
            .addPathSegment("agent")
            .addPathSegment("settings")
            .apply { segments.forEach { addPathSegment(it) } }

    /** The custom agent types that this computer keeps itself (`capabilities.custom_agent_types.local`). */
    suspend fun listCustomAgentTypes(): CustomAgentTypesResponse =
        execute(Request.Builder().url(customAgentTypesUrl().build()).get().build())

    suspend fun createCustomAgentType(name: String, command: String): CustomAgentTypeDto =
        execute(
            Request.Builder()
                .url(customAgentTypesUrl().build())
                .post(json.encodeToString(CreateCustomAgentTypeRequest(name, command)).toRequestBody(jsonMediaType))
                .build(),
        )

    suspend fun updateCustomAgentType(typeId: String, body: UpdateCustomAgentTypeRequest): CustomAgentTypeDto =
        execute(
            Request.Builder()
                .url(customAgentTypesUrl(customTypeSegment(typeId)).build())
                .patch(jsonForUpdate.encodeToString(body).toRequestBody(jsonMediaType))
                .build(),
        )

    suspend fun deleteCustomAgentType(typeId: String) =
        executeRaw(Request.Builder().url(customAgentTypesUrl(customTypeSegment(typeId)).build()).delete().build())

    private fun customAgentTypesUrl(vararg segments: String): HttpUrl.Builder =
        baseUrl().toHttpUrl().newBuilder()
            .addPathSegment("api")
            .addPathSegment("custom-agent-types")
            .apply { segments.forEach { addPathSegment(it) } }

    /** A type ID is 12 lowercase hex characters; any other text never reaches a path. */
    private fun customTypeSegment(typeId: String): String {
        if (!CUSTOM_TYPE_ID.matches(typeId)) throw ApiException(404, """{"detail":"Custom agent type not found"}""")
        return typeId
    }

    suspend fun getAutoScanList(): AutoScanListResponse {
        val request = Request.Builder()
            .url("${baseUrl()}/api/autoscan/list")
            .get()
            .build()
        return execute(request)
    }

    suspend fun startAutoScan(workspaceName: String, claudeOptions: ClaudeOptionsModel? = null) =
        startAutoScan(StartScanRequest(workspaceName, claudeOptions))

    suspend fun startAutoScan(startRequest: StartScanRequest) {
        val body = json.encodeToString(startRequest).toRequestBody(jsonMediaType)
        val request = Request.Builder()
            .url("${baseUrl()}/api/autoscan/start")
            .post(body)
            .build()
        executeRaw(request)
    }

    suspend fun getGitHubStatus(workspaceName: String): GitHubStatusDto =
        execute(Request.Builder().url(autoScanGitHubUrl("status", workspaceName)).get().build())

    suspend fun getGitHubLabels(workspaceName: String): GitHubLabelsResponse =
        execute(Request.Builder().url(autoScanGitHubUrl("labels", workspaceName)).get().build())

    suspend fun getAutoScanTemplates(): AutoScanTemplatesResponse =
        execute(Request.Builder().url(autoScanTemplatesUrl()).get().build())

    suspend fun saveAutoScanTemplate(body: SaveAutoScanTemplateRequest): AutoScanTemplatesResponse =
        execute(
            Request.Builder()
                .url(autoScanTemplatesUrl())
                .post(json.encodeToString(body).toRequestBody(jsonMediaType))
                .build(),
        )

    suspend fun deleteAutoScanTemplate(templateId: String): AutoScanTemplatesResponse =
        execute(Request.Builder().url(autoScanTemplatesUrl(templateId)).delete().build())

    private fun autoScanTemplatesUrl(templateId: String? = null): HttpUrl =
        baseUrl().toHttpUrl().newBuilder()
            .addPathSegment("api")
            .addPathSegment("autoscan")
            .addPathSegment("templates")
            .apply { templateId?.let(::addPathSegment) }
            .build()

    suspend fun startGitHubSetup(body: GitHubSetupRequest): SessionResponse {
        val request = Request.Builder()
            .url("${baseUrl()}/api/autoscan/github/setup")
            .post(json.encodeToString(body).toRequestBody(jsonMediaType))
            .build()
        return execute(request)
    }

    private fun autoScanGitHubUrl(route: String, workspaceName: String): HttpUrl =
        baseUrl().toHttpUrl().newBuilder()
            .addPathSegment("api")
            .addPathSegment("autoscan")
            .addPathSegment("github")
            .addPathSegment(route)
            .addQueryParameter("project_name", workspaceName)
            .build()

    suspend fun stopAutoScan(workspaceName: String) {
        val body = json.encodeToString(StopScanRequest(workspaceName))
            .toRequestBody(jsonMediaType)
        val request = Request.Builder()
            .url("${baseUrl()}/api/autoscan/stop")
            .post(body)
            .build()
        executeRaw(request)
    }

    suspend fun runAutoScanNow(workspaceName: String): RunNowResponse {
        val body = json.encodeToString(RunNowRequest(workspaceName))
            .toRequestBody(jsonMediaType)
        val request = Request.Builder()
            .url("${baseUrl()}/api/autoscan/run-now")
            .post(body)
            .build()
        return execute(request)
    }

    private suspend inline fun <reified T> execute(request: Request): T =
        withContext(Dispatchers.IO) {
            client.newCall(request).execute().use { decodeBody<T>(it) }
        }

    /**
     * [execute] for callers that supersede requests (`transformLatest`,
     * `WhileSubscribed` restarts): the blocking `Call.execute` ignores coroutine
     * cancellation, so an obsolete git diff would otherwise be downloaded and
     * decoded in full — and the caller made to wait for it — before the
     * replacement could start. Cancelling the coroutine now cancels the call,
     * an in-progress body read included, because the body is consumed on
     * OkHttp's thread inside the callback rather than handed across a
     * dispatcher hop where a cancellation could strand it unclosed.
     */
    private suspend inline fun <reified T> executeCancellable(request: Request): T =
        client.newCall(request).await { decodeBody<T>(it) }

    private inline fun <reified T> decodeBody(response: Response): T {
        if (!response.isSuccessful) {
            val errorBody = response.body?.string() ?: ""
            throw ApiException(response.code, errorBody)
        }
        val body = response.body?.string()
            ?: throw ApiException(response.code, "Empty response body")
        return json.decodeFromString<T>(body)
    }

    private suspend fun executeRaw(request: Request) = withContext(Dispatchers.IO) {
        client.newCall(request).execute().use { response ->
            if (!response.isSuccessful) {
                val errorBody = response.body?.string() ?: ""
                throw ApiException(response.code, errorBody)
            }
        }
    }
}

private val CUSTOM_TYPE_ID = Regex("^[0-9a-f]{12}$")

class ApiException(val code: Int, val errorBody: String) :
    Exception("HTTP $code: $errorBody")
