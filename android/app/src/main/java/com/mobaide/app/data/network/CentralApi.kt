package com.mobaide.app.data.network

import com.mobaide.app.data.network.dto.AgentOrderRequest
import com.mobaide.app.data.network.dto.AgentSummaryResponse
import com.mobaide.app.data.network.dto.CancelAccountDeletionResponse
import com.mobaide.app.data.network.dto.CloudVoiceEngineRequest
import com.mobaide.app.data.network.dto.CloudVoiceStatus
import com.mobaide.app.data.network.dto.CreateAgentRequest
import com.mobaide.app.data.network.dto.CreateAgentResponse
import com.mobaide.app.data.network.dto.CreateCustomAgentTypeRequest
import com.mobaide.app.data.network.dto.MeResponse
import com.mobaide.app.data.network.dto.CreateShortcutRequest
import com.mobaide.app.data.network.dto.CreateTemplateRequest
import com.mobaide.app.data.network.dto.CustomAgentTypeDto
import com.mobaide.app.data.network.dto.DeleteAccountRequest
import com.mobaide.app.data.network.dto.DeviceCodeConfirmRequest
import com.mobaide.app.data.network.dto.DeviceCodeMintResponse
import com.mobaide.app.data.network.dto.DeviceCodeStatusResponse
import com.mobaide.app.data.network.dto.DeviceLinkCreatedResponse
import com.mobaide.app.data.network.dto.DeviceLinkSealRequest
import com.mobaide.app.data.network.dto.DeviceLinkStateResponse
import com.mobaide.app.data.network.dto.DeviceResponse
import com.mobaide.app.data.network.dto.ForgotPasswordRequest
import com.mobaide.app.data.network.dto.ForgotPasswordResponse
import com.mobaide.app.data.network.dto.GoogleAuthRequest
import com.mobaide.app.data.network.dto.MobileTokenRequest
import com.mobaide.app.data.network.dto.MobileTokenResponse
import com.mobaide.app.data.network.dto.PairingClaimRequest
import com.mobaide.app.data.network.dto.PairingClaimResponse
import com.mobaide.app.data.network.dto.ReRegisterAgentResponse
import com.mobaide.app.data.network.dto.ResendVerificationRequest
import com.mobaide.app.data.network.dto.ResendVerificationResponse
import com.mobaide.app.data.network.dto.ResetPasswordRequest
import com.mobaide.app.data.network.dto.ResetPasswordResponse
import com.mobaide.app.data.network.dto.SessionModeOrderDto
import com.mobaide.app.data.network.dto.ShortcutDto
import com.mobaide.app.data.network.dto.TemplateDto
import com.mobaide.app.data.network.dto.TrustPinResponse
import com.mobaide.app.data.network.dto.UpdateCustomAgentTypeRequest
import com.mobaide.app.data.network.dto.UpdateSessionModeOrderRequest
import com.mobaide.app.data.network.dto.UpdateShortcutRequest
import com.mobaide.app.data.network.dto.UpdateTemplateRequest
import com.mobaide.app.data.network.dto.UserAuthResponse
import com.mobaide.app.data.network.dto.UserLoginRequest
import com.mobaide.app.data.network.dto.UserRegisterRequest
import com.mobaide.app.data.network.dto.VerifyEmailRequest
import com.mobaide.app.data.network.dto.VersionInfoResponse
import com.mobaide.app.data.network.dto.VoiceDictationAudioRequest
import com.mobaide.app.data.network.dto.VoiceDictationAudioResponse
import com.mobaide.app.data.network.dto.VoiceDictationFinishRequest
import com.mobaide.app.data.network.dto.VoiceDictationResponse
import com.mobaide.app.data.network.dto.VoiceDictationResultResponse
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

private val DEVICE_LINK_ID = Regex("[0-9a-f]{32}")

/**
 * HTTP client for **central server** user-auth endpoints (register, login,
 * Google OAuth). Uses a bare [OkHttpClient] without [com.mobaide.app.data.auth.AuthInterceptor]
 * because user-auth calls do not carry agent-connection tokens.
 *
 * This is the user-identity counterpart to [RestApi], which targets per-agent
 * URLs for session management.
 */
class CentralApi(
    private val client: OkHttpClient,
    private val centralServerUrl: String,
) {
    private val json = Json { ignoreUnknownKeys = true }
    private val jsonMediaType = "application/json".toMediaType()

    private fun baseUrl(): String = centralServerUrl.trimEnd('/')

    suspend fun getVersion(): VersionInfoResponse {
        val request = Request.Builder()
            .url("${baseUrl()}/api/version")
            .get()
            .build()
        return execute(request)
    }

    suspend fun register(
        email: String,
        password: String,
        deviceId: String? = null,
    ): UserAuthResponse {
        val body = json.encodeToString(UserRegisterRequest(email, password, deviceId))
            .toRequestBody(jsonMediaType)
        val request = Request.Builder()
            .url("${baseUrl()}/api/auth/register")
            .post(body)
            .build()
        return execute(request)
    }

    suspend fun login(
        email: String,
        password: String,
        deviceId: String? = null,
    ): UserAuthResponse {
        val body = json.encodeToString(UserLoginRequest(email, password, deviceId))
            .toRequestBody(jsonMediaType)
        val request = Request.Builder()
            .url("${baseUrl()}/api/auth/login")
            .post(body)
            .build()
        return execute(request)
    }

    suspend fun loginWithGoogle(idToken: String, deviceId: String? = null): UserAuthResponse {
        val body = json.encodeToString(GoogleAuthRequest(idToken, deviceId))
            .toRequestBody(jsonMediaType)
        val request = Request.Builder()
            .url("${baseUrl()}/api/auth/google")
            .post(body)
            .build()
        return execute(request)
    }

    suspend fun verifyEmail(
        email: String,
        code: String,
        password: String? = null,
        deviceId: String? = null,
    ): UserAuthResponse {
        val body = json.encodeToString(VerifyEmailRequest(email, code, password, deviceId))
            .toRequestBody(jsonMediaType)
        val request = Request.Builder()
            .url("${baseUrl()}/api/auth/verify-email")
            .post(body)
            .build()
        return execute(request)
    }

    suspend fun resendVerification(email: String): ResendVerificationResponse {
        val body = json.encodeToString(ResendVerificationRequest(email))
            .toRequestBody(jsonMediaType)
        val request = Request.Builder()
            .url("${baseUrl()}/api/auth/resend-verification")
            .post(body)
            .build()
        return execute(request)
    }

    suspend fun forgotPassword(email: String): ForgotPasswordResponse {
        val body = json.encodeToString(ForgotPasswordRequest(email))
            .toRequestBody(jsonMediaType)
        val request = Request.Builder()
            .url("${baseUrl()}/api/auth/forgot-password")
            .post(body)
            .build()
        return execute(request)
    }

    suspend fun resetPassword(
        email: String,
        code: String,
        newPassword: String,
    ): ResetPasswordResponse {
        val body = json.encodeToString(ResetPasswordRequest(email, code, newPassword))
            .toRequestBody(jsonMediaType)
        val request = Request.Builder()
            .url("${baseUrl()}/api/auth/reset-password")
            .post(body)
            .build()
        return execute(request)
    }

    // Agent management endpoints require a user dashboard token in the Authorization header.

    suspend fun listAgents(userToken: String): List<AgentSummaryResponse> {
        val request = Request.Builder()
            .url("${baseUrl()}/api/agents")
            .get()
            .header("Authorization", "Bearer $userToken")
            .build()
        return executeCancellable(request)
    }

    /** Saves the account's order of its agents; answers with the list in that order. */
    suspend fun putAgentOrder(userToken: String, agentIds: List<String>): List<AgentSummaryResponse> {
        val payload = json.encodeToString(AgentOrderRequest(agentIds)).toRequestBody(jsonMediaType)
        val request = Request.Builder()
            .url("${baseUrl()}/api/agents/order")
            .put(payload)
            .header("Authorization", "Bearer $userToken")
            .build()
        return execute(request)
    }

    suspend fun createAgent(userToken: String, name: String): CreateAgentResponse {
        val body = json.encodeToString(CreateAgentRequest(name))
            .toRequestBody(jsonMediaType)
        val request = Request.Builder()
            .url("${baseUrl()}/api/agents")
            .post(body)
            .header("Authorization", "Bearer $userToken")
            .build()
        return execute(request)
    }

    suspend fun reregisterAgent(userToken: String, agentId: String): ReRegisterAgentResponse {
        val request = Request.Builder()
            .url("${baseUrl()}/api/agents/$agentId/reregister")
            .post("".toRequestBody(jsonMediaType))
            .header("Authorization", "Bearer $userToken")
            .build()
        return execute(request)
    }

    suspend fun deleteAgent(userToken: String, agentId: String, uninstall: Boolean = false) {
        val query = if (uninstall) "?uninstall=true" else ""
        val request = Request.Builder()
            .url("${baseUrl()}/api/agents/$agentId$query")
            .delete()
            .header("Authorization", "Bearer $userToken")
            .build()
        executeNoContent(request)
    }

    /**
     * Schedule the calling user's account for soft-delete (14-day grace by
     * default). Server returns 204; subsequent WS-4010 close drives the
     * `SessionManager.AccountRemoved` cleanup automatically.
     */
    suspend fun requestAccountDeletion(
        userToken: String,
        body: DeleteAccountRequest,
    ) {
        val payload = json.encodeToString(body).toRequestBody(jsonMediaType)
        val request = Request.Builder()
            .url("${baseUrl()}/api/auth/me/delete")
            .post(payload)
            .header("Authorization", "Bearer $userToken")
            .build()
        executeNoContent(request)
    }

    suspend fun cancelAccountDeletion(userToken: String): CancelAccountDeletionResponse {
        val request = Request.Builder()
            .url("${baseUrl()}/api/auth/me/delete/cancel")
            .post("".toRequestBody(jsonMediaType))
            .header("Authorization", "Bearer $userToken")
            .build()
        return execute(request)
    }

    suspend fun getMe(userToken: String): MeResponse {
        val request = Request.Builder()
            .url("${baseUrl()}/api/auth/me")
            .get()
            .header("Authorization", "Bearer $userToken")
            .build()
        return execute(request)
    }

    suspend fun getMobileTokens(
        userToken: String,
        agentId: String,
        body: MobileTokenRequest,
    ): MobileTokenResponse {
        val payload = json.encodeToString(body).toRequestBody(jsonMediaType)
        val request = Request.Builder()
            .url("${baseUrl()}/api/agents/$agentId/token")
            .post(payload)
            .header("Authorization", "Bearer $userToken")
            .build()
        return executeCancellable(request)
    }

    suspend fun listDevices(userToken: String): List<DeviceResponse> {
        val request = Request.Builder()
            .url("${baseUrl()}/api/devices")
            .get()
            .header("Authorization", "Bearer $userToken")
            .build()
        return execute(request)
    }

    suspend fun revokeDevice(userToken: String, deviceId: String) {
        val request = Request.Builder()
            .url("${baseUrl()}/api/devices/$deviceId")
            .delete()
            .header("Authorization", "Bearer $userToken")
            .build()
        executeNoContent(request)
    }

    /**
     * Device approval links (PROTOCOL.md, "Secure channel device approval").
     * The relay only carries the sealed agent keys: it cannot open them. No
     * link ID that is not 32 lowercase hex characters goes into a path.
     */
    suspend fun createDeviceLink(userToken: String): DeviceLinkCreatedResponse {
        val request = Request.Builder()
            .url("${baseUrl()}/api/device-links")
            .post(ByteArray(0).toRequestBody(jsonMediaType))
            .header("Authorization", "Bearer $userToken")
            .build()
        return execute(request)
    }

    suspend fun getDeviceLink(userToken: String, linkId: String): DeviceLinkStateResponse {
        val request = Request.Builder()
            .url(deviceLinkUrl(linkId))
            .get()
            .header("Authorization", "Bearer $userToken")
            .build()
        return execute(request)
    }

    suspend fun sealDeviceLink(userToken: String, linkId: String, sealed: String) {
        val payload = json.encodeToString(DeviceLinkSealRequest(sealed)).toRequestBody(jsonMediaType)
        val request = Request.Builder()
            .url(deviceLinkUrl(linkId))
            .put(payload)
            .header("Authorization", "Bearer $userToken")
            .build()
        executeNoContent(request)
    }

    suspend fun deleteDeviceLink(userToken: String, linkId: String) {
        val request = Request.Builder()
            .url(deviceLinkUrl(linkId))
            .delete()
            .header("Authorization", "Bearer $userToken")
            .build()
        executeNoContent(request)
    }

    private fun deviceLinkUrl(linkId: String): String {
        require(DEVICE_LINK_ID.matches(linkId)) { "the link ID is not valid" }
        return "${baseUrl()}/api/device-links/$linkId"
    }

    /**
     * Claim a scanned QR pairing nonce. The server creates or transfers the
     * `agents` row, mints a fresh token, pushes the credentials to the agent
     * over its pairing WebSocket, and returns only the public-facing agent
     * id + friendly name. The token never reaches the mobile UI.
     *
     * Throws [ApiException] with HTTP 410 if the nonce is consumed/expired.
     */
    suspend fun claimAgentByPairing(
        userToken: String,
        body: PairingClaimRequest,
    ): PairingClaimResponse {
        val payload = json.encodeToString(body).toRequestBody(jsonMediaType)
        val request = Request.Builder()
            .url("${baseUrl()}/api/pairing/claim")
            .post(payload)
            .header("Authorization", "Bearer $userToken")
            .build()
        return execute(request)
    }

    /**
     * Mint a short pairing code for the operator to retype on the agent host.
     *
     * Supersedes this account's previous unredeemed code, so the set of live
     * codes stays at one — part of what keeps the ~34.6-bit code space safe.
     */
    suspend fun mintDeviceCode(userToken: String): DeviceCodeMintResponse {
        val request = Request.Builder()
            .url("${baseUrl()}/api/pairing/device-code")
            .post("".toRequestBody(jsonMediaType))
            .header("Authorization", "Bearer $userToken")
            .build()
        return execute(request)
    }

    suspend fun getDeviceCodeStatus(
        userToken: String,
        requestId: String,
    ): DeviceCodeStatusResponse {
        val request = Request.Builder()
            .url("${baseUrl()}/api/pairing/device-code/$requestId")
            .get()
            .header("Authorization", "Bearer $userToken")
            .build()
        return execute(request)
    }

    /**
     * Approve a redeemed code, releasing credentials to the waiting agent.
     *
     * Throws [ApiException] with HTTP 409 when the target agent belongs to
     * another account or the relay's trust key no longer matches this
     * account's pin, and 410 once the request has expired or settled.
     */
    suspend fun confirmDeviceCode(
        userToken: String,
        requestId: String,
        body: DeviceCodeConfirmRequest,
    ): PairingClaimResponse {
        val payload = json.encodeToString(body).toRequestBody(jsonMediaType)
        val request = Request.Builder()
            .url("${baseUrl()}/api/pairing/device-code/$requestId/confirm")
            .post(payload)
            .header("Authorization", "Bearer $userToken")
            .build()
        return execute(request)
    }

    suspend fun cancelDeviceCode(userToken: String, requestId: String) {
        val request = Request.Builder()
            .url("${baseUrl()}/api/pairing/device-code/$requestId")
            .delete()
            .header("Authorization", "Bearer $userToken")
            .build()
        executeNoContent(request)
    }

    suspend fun getTrustPin(userToken: String): TrustPinResponse {
        val request = Request.Builder()
            .url("${baseUrl()}/api/pairing/trust-pin")
            .get()
            .header("Authorization", "Bearer $userToken")
            .build()
        return execute(request)
    }

    // Prompt-template endpoints (per-user CRUD, JWT-authed via the user dashboard token).

    suspend fun listTemplates(userToken: String): List<TemplateDto> {
        val request = Request.Builder()
            .url("${baseUrl()}/api/templates")
            .get()
            .header("Authorization", "Bearer $userToken")
            .build()
        return execute(request)
    }

    suspend fun createTemplate(
        userToken: String,
        name: String,
        body: String,
    ): TemplateDto {
        val payload = json.encodeToString(CreateTemplateRequest(name, body))
            .toRequestBody(jsonMediaType)
        val request = Request.Builder()
            .url("${baseUrl()}/api/templates")
            .post(payload)
            .header("Authorization", "Bearer $userToken")
            .build()
        return execute(request)
    }

    suspend fun updateTemplate(
        userToken: String,
        templateId: String,
        update: UpdateTemplateRequest,
    ): TemplateDto {
        val payload = json.encodeToString(update).toRequestBody(jsonMediaType)
        val request = Request.Builder()
            .url("${baseUrl()}/api/templates/$templateId")
            .method("PATCH", payload)
            .header("Authorization", "Bearer $userToken")
            .build()
        return execute(request)
    }

    suspend fun deleteTemplate(userToken: String, templateId: String) {
        val request = Request.Builder()
            .url("${baseUrl()}/api/templates/$templateId")
            .delete()
            .header("Authorization", "Bearer $userToken")
            .build()
        executeNoContent(request)
    }

    suspend fun touchTemplate(userToken: String, templateId: String): TemplateDto {
        val request = Request.Builder()
            .url("${baseUrl()}/api/templates/$templateId/touch")
            .post("".toRequestBody(jsonMediaType))
            .header("Authorization", "Bearer $userToken")
            .build()
        return execute(request)
    }

    // Saved-shortcut endpoints (per-user CRUD, JWT-authed via the user dashboard token).

    suspend fun listShortcuts(userToken: String): List<ShortcutDto> {
        val request = Request.Builder()
            .url("${baseUrl()}/api/shortcuts")
            .get()
            .header("Authorization", "Bearer $userToken")
            .build()
        return execute(request)
    }

    suspend fun createShortcut(
        userToken: String,
        kind: String,
        chordToken: String,
        name: String?,
    ): ShortcutDto {
        val payload = json.encodeToString(CreateShortcutRequest(kind, chordToken, name))
            .toRequestBody(jsonMediaType)
        val request = Request.Builder()
            .url("${baseUrl()}/api/shortcuts")
            .post(payload)
            .header("Authorization", "Bearer $userToken")
            .build()
        return execute(request)
    }

    suspend fun updateShortcut(
        userToken: String,
        shortcutId: String,
        update: UpdateShortcutRequest,
    ): ShortcutDto {
        val payload = json.encodeToString(update).toRequestBody(jsonMediaType)
        val request = Request.Builder()
            .url("${baseUrl()}/api/shortcuts/$shortcutId")
            .method("PATCH", payload)
            .header("Authorization", "Bearer $userToken")
            .build()
        return execute(request)
    }

    suspend fun deleteShortcut(userToken: String, shortcutId: String) {
        val request = Request.Builder()
            .url("${baseUrl()}/api/shortcuts/$shortcutId")
            .delete()
            .header("Authorization", "Bearer $userToken")
            .build()
        executeNoContent(request)
    }

    // Custom agent type endpoints (per-user CRUD, JWT-authed via the user dashboard token).

    suspend fun listCustomAgentTypes(userToken: String): List<CustomAgentTypeDto> {
        val request = Request.Builder()
            .url("${baseUrl()}/api/custom-agent-types")
            .get()
            .header("Authorization", "Bearer $userToken")
            .build()
        return execute(request)
    }

    suspend fun createCustomAgentType(
        userToken: String,
        name: String,
        command: String,
    ): CustomAgentTypeDto {
        val payload = json.encodeToString(CreateCustomAgentTypeRequest(name, command))
            .toRequestBody(jsonMediaType)
        val request = Request.Builder()
            .url("${baseUrl()}/api/custom-agent-types")
            .post(payload)
            .header("Authorization", "Bearer $userToken")
            .build()
        return execute(request)
    }

    suspend fun updateCustomAgentType(
        userToken: String,
        typeId: String,
        update: UpdateCustomAgentTypeRequest,
    ): CustomAgentTypeDto {
        val payload = json.encodeToString(update).toRequestBody(jsonMediaType)
        val request = Request.Builder()
            .url("${baseUrl()}/api/custom-agent-types/$typeId")
            .method("PATCH", payload)
            .header("Authorization", "Bearer $userToken")
            .build()
        return execute(request)
    }

    suspend fun deleteCustomAgentType(userToken: String, typeId: String) {
        val request = Request.Builder()
            .url("${baseUrl()}/api/custom-agent-types/$typeId")
            .delete()
            .header("Authorization", "Bearer $userToken")
            .build()
        executeNoContent(request)
    }

    // Mode picker order (per-user, JWT-authed via the user dashboard token).

    suspend fun getSessionModeOrder(userToken: String): SessionModeOrderDto {
        val request = Request.Builder()
            .url("${baseUrl()}/api/session-mode-order")
            .get()
            .header("Authorization", "Bearer $userToken")
            .build()
        return execute(request)
    }

    suspend fun putSessionModeOrder(userToken: String, order: List<String>): SessionModeOrderDto {
        val payload = json.encodeToString(UpdateSessionModeOrderRequest(order))
            .toRequestBody(jsonMediaType)
        val request = Request.Builder()
            .url("${baseUrl()}/api/session-mode-order")
            .put(payload)
            .header("Authorization", "Bearer $userToken")
            .build()
        return execute(request)
    }

    // Cloud voice input (PROTOCOL.md "cloud voice input"), JWT-authed via the user
    // dashboard token. The dictation routes mirror the agent's body for body.

    suspend fun getCloudVoice(userToken: String): CloudVoiceStatus {
        val request = Request.Builder()
            .url(cloudVoiceUrl())
            .get()
            .header("Authorization", "Bearer $userToken")
            .build()
        return execute(request)
    }

    suspend fun putCloudVoiceEngine(userToken: String, agentId: String, engine: String): CloudVoiceStatus {
        val payload = json.encodeToString(CloudVoiceEngineRequest(engine))
            .toRequestBody(jsonMediaType)
        val request = Request.Builder()
            .url(cloudVoiceUrl("engines", agentId))
            .put(payload)
            .header("Authorization", "Bearer $userToken")
            .build()
        return execute(request)
    }

    // Not cancellable on purpose: a dictation the server opened must come back
    // with its id so it can be deleted.
    suspend fun createCloudDictation(userToken: String): VoiceDictationResponse {
        val request = Request.Builder()
            .url(cloudVoiceUrl("dictations"))
            .post("".toRequestBody(jsonMediaType))
            .header("Authorization", "Bearer $userToken")
            .build()
        return execute(request)
    }

    suspend fun appendCloudAudio(
        userToken: String,
        dictationId: String,
        body: VoiceDictationAudioRequest,
    ): VoiceDictationAudioResponse {
        val request = Request.Builder()
            .url(cloudVoiceUrl("dictations", dictationId, "audio"))
            .post(json.encodeToString(body).toRequestBody(jsonMediaType))
            .header("Authorization", "Bearer $userToken")
            .build()
        return executeCancellable(request)
    }

    suspend fun finishCloudDictation(
        userToken: String,
        dictationId: String,
        lastSeq: Int,
    ): VoiceDictationResultResponse {
        val payload = json.encodeToString(VoiceDictationFinishRequest(last_seq = lastSeq))
            .toRequestBody(jsonMediaType)
        val request = Request.Builder()
            .url(cloudVoiceUrl("dictations", dictationId, "finish"))
            .post(payload)
            .header("Authorization", "Bearer $userToken")
            .build()
        return executeCancellable(request)
    }

    suspend fun deleteCloudDictation(userToken: String, dictationId: String) {
        val request = Request.Builder()
            .url(cloudVoiceUrl("dictations", dictationId))
            .delete()
            .header("Authorization", "Bearer $userToken")
            .build()
        executeNoContent(request)
    }

    private fun cloudVoiceUrl(vararg segments: String): HttpUrl =
        baseUrl().toHttpUrl().newBuilder()
            .addPathSegment("api")
            .addPathSegment("voice")
            .addPathSegment("cloud")
            .apply { segments.forEach { addPathSegment(it) } }
            .build()

    private suspend inline fun <reified T> execute(request: Request): T =
        withContext(Dispatchers.IO) {
            client.newCall(request).execute().use { decodeBody<T>(it) }
        }

    /**
     * [execute] for callers that bound a request with a timeout: the blocking
     * `Call.execute` ignores coroutine cancellation, so such a caller would
     * wait for an abandoned request.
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

    private suspend fun executeNoContent(request: Request) =
        withContext(Dispatchers.IO) {
            client.newCall(request).execute().use { response ->
                if (!response.isSuccessful) {
                    val errorBody = response.body?.string() ?: ""
                    throw ApiException(response.code, errorBody)
                }
            }
        }
}
