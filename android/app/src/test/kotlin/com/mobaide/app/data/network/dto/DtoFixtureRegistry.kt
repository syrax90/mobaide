package com.mobaide.app.data.network.dto

import com.mobaide.app.data.events.FirstAgentPairedPayload
import kotlinx.serialization.KSerializer
import kotlinx.serialization.json.Json

/**
 * Maps the `type` of each golden fixture in the `dto/` tree to the class that decodes
 * it in the app, and to the decoder configurations production reads it with.
 */
internal object DtoFixtureRegistry {

    class Entry(val serializer: KSerializer<*>, val decoders: List<Json>)

    /** The configuration of `RestApi` and `AgentEventBus`. */
    private val agentJson = Json { ignoreUnknownKeys = true; coerceInputValues = true }

    /** The configuration of `CentralApi`, `UserEventBus` and `AutoScanWsClient`. */
    private val centralJson = Json { ignoreUnknownKeys = true }

    private val agent: Map<String, KSerializer<*>> = mapOf(
        "AgentSettingsResponse" to AgentSettingsResponse.serializer(),
        "AntigravityKeySaveResponse" to AntigravityKeySaveResponse.serializer(),
        "AntigravityOptionsModel" to AntigravityOptionsModel.serializer(),
        "AntigravityUseForRequest" to AntigravityUseForRequest.serializer(),
        "AutoScanFilterDto" to AutoScanFilterDto.serializer(),
        "AutoScanInstanceDto" to AutoScanInstanceDto.serializer(),
        "AutoScanListResponse" to AutoScanListResponse.serializer(),
        "AutoScanTemplatesResponse" to AutoScanTemplatesResponse.serializer(),
        "BusyByResponse" to BusyByResponse.serializer(),
        "BusyHolder" to BusyHolder.serializer(),
        "ChatStoredSessionsResponse" to ChatStoredSessionsResponse.serializer(),
        "ClaudeOptionsModel" to ClaudeOptionsModel.serializer(),
        "CodexLoginRequest" to CodexLoginRequest.serializer(),
        "CodexLoginResponse" to CodexLoginResponse.serializer(),
        "CodexOptionsModel" to CodexOptionsModel.serializer(),
        "CopilotOptionsModel" to CopilotOptionsModel.serializer(),
        "CreateSessionRequest" to CreateSessionRequest.serializer(),
        "CursorOptionsModel" to CursorOptionsModel.serializer(),
        "CustomAgentTypesResponse" to CustomAgentTypesResponse.serializer(),
        "ForceUpdateResponse" to ForceUpdateResponse.serializer(),
        "FsDirsResponse" to FsDirsResponse.serializer(),
        "GitBranchCreateRequest" to GitBranchCreateRequest.serializer(),
        "GitBranchResponse" to GitBranchResponse.serializer(),
        "GitCheckoutRequest" to GitCheckoutRequest.serializer(),
        "GitCommitContextResponse" to GitCommitContextResponse.serializer(),
        "GitCommitRequest" to GitCommitRequest.serializer(),
        "GitCommitResponse" to GitCommitResponse.serializer(),
        "GitConflictResolveRequest" to GitConflictResolveRequest.serializer(),
        "GitConflictResponse" to GitConflictResponse.serializer(),
        "GitConflictRestoreRequest" to GitConflictRestoreRequest.serializer(),
        "GitConflictTakeRequest" to GitConflictTakeRequest.serializer(),
        "GitDeleteItem" to GitDeleteItem.serializer(),
        "GitDeleteJobResponse" to GitDeleteJobResponse.serializer(),
        "GitDeleteRequest" to GitDeleteRequest.serializer(),
        "GitDeleteResponse" to GitDeleteResponse.serializer(),
        "GitDeleteResultItem" to GitDeleteResultItem.serializer(),
        "GitDiffResponse" to GitDiffResponse.serializer(),
        "GitDiscardRequest" to GitDiscardRequest.serializer(),
        "GitItem" to GitItem.serializer(),
        "GitItemsResponse" to GitItemsResponse.serializer(),
        "GitJobResponse" to GitJobResponse.serializer(),
        "GitMutationResponse" to GitMutationResponse.serializer(),
        "GitPathsRequest" to GitPathsRequest.serializer(),
        "GitPullRequest" to GitPullRequest.serializer(),
        "GitPushRequest" to GitPushRequest.serializer(),
        "GitRebaseRequest" to GitRebaseRequest.serializer(),
        "GitRebaseResponse" to GitRebaseResponse.serializer(),
        "GitStatusResponse" to GitStatusResponse.serializer(),
        "JunieOptionsModel" to JunieOptionsModel.serializer(),
        "KeepAwakeSettingsRequest" to KeepAwakeSettingsRequest.serializer(),
        "ContinueInterruptedChatsRequest" to ContinueInterruptedChatsRequest.serializer(),
        "LinearLabelDto" to LinearLabelDto.serializer(),
        "LinearStateDto" to LinearStateDto.serializer(),
        "OpenCodeOptionsModel" to OpenCodeOptionsModel.serializer(),
        "PiOptionsModel" to PiOptionsModel.serializer(),
        "CreatePreviewRequest" to CreatePreviewRequest.serializer(),
        "PreviewGrant" to PreviewGrant.serializer(),
        "PreviewsChangedPayload" to PreviewsChangedPayload.serializer(),
        "PreviewsResponse" to PreviewsResponse.serializer(),
        "PreviewsSettingsRequest" to PreviewsSettingsRequest.serializer(),
        "ProjectInfo" to WorkspaceInfo.serializer(),
        "ProjectOrderRequest" to WorkspaceOrderRequest.serializer(),
        "ProjectUpdate" to WorkspaceUpdate.serializer(),
        "ProjectWrite" to WorkspaceWrite.serializer(),
        "RefreshRequest" to RefreshRequest.serializer(),
        "RunNowRequest" to RunNowRequest.serializer(),
        "RunNowResponse" to RunNowResponse.serializer(),
        "ScrollbackResponse" to ScrollbackResponse.serializer(),
        "SessionFilesResponse" to SessionFilesResponse.serializer(),
        "SessionKind" to SessionKind.serializer(),
        "SessionResponse" to SessionResponse.serializer(),
        "StartScanRequest" to StartScanRequest.serializer(),
        "StopScanRequest" to StopScanRequest.serializer(),
        "VersionInfoResponse" to VersionInfoResponse.serializer(),
        "VoiceCleanupRequest" to VoiceCleanupRequest.serializer(),
        "VoiceCleanupResponse" to VoiceCleanupResponse.serializer(),
        "VoiceCleanupSettingsRequest" to VoiceCleanupSettingsRequest.serializer(),
        "VoiceDictationAudioRequest" to VoiceDictationAudioRequest.serializer(),
        "VoiceDictationAudioResponse" to VoiceDictationAudioResponse.serializer(),
        "VoiceDictationCreateRequest" to VoiceDictationCreateRequest.serializer(),
        "VoiceDictationFinishRequest" to VoiceDictationFinishRequest.serializer(),
        "VoiceDictationResponse" to VoiceDictationResponse.serializer(),
        "VoiceDictationResultResponse" to VoiceDictationResultResponse.serializer(),
        "VoiceInstallRequest" to VoiceInstallRequest.serializer(),
        "VoiceStatusResponse" to VoiceStatusResponse.serializer(),
        "WorktreeBasesResponse" to WorktreeBasesResponse.serializer(),
    )

    private val central: Map<String, KSerializer<*>> = mapOf(
        "AgentOrderRequest" to AgentOrderRequest.serializer(),
        "AgentOrderUpdatedPayload" to AgentOrderUpdatedPayload.serializer(),
        "AgentSummaryResponse" to AgentSummaryResponse.serializer(),
        "CancelAccountDeletionResponse" to CancelAccountDeletionResponse.serializer(),
        "CloudVoiceChangedPayload" to CloudVoiceChangedPayload.serializer(),
        "CloudVoiceStatus" to CloudVoiceStatus.serializer(),
        "CreateAgentRequest" to CreateAgentRequest.serializer(),
        "CreateAgentResponse" to CreateAgentResponse.serializer(),
        "CreateCustomAgentTypeRequest" to CreateCustomAgentTypeRequest.serializer(),
        "CreateShortcutRequest" to CreateShortcutRequest.serializer(),
        "CreateTemplateRequest" to CreateTemplateRequest.serializer(),
        "CustomAgentTypeDto" to CustomAgentTypeDto.serializer(),
        "CustomTypeDeletedPayload" to CustomTypeDeletedPayload.serializer(),
        "DeleteAccountReauthDetail" to DeleteAccountReauthDetail.serializer(),
        "DeleteAccountReauthErrorBody" to DeleteAccountReauthErrorBody.serializer(),
        "DeleteAccountRequest" to DeleteAccountRequest.serializer(),
        "DeviceCodeConfirmRequest" to DeviceCodeConfirmRequest.serializer(),
        "DeviceCodeMintResponse" to DeviceCodeMintResponse.serializer(),
        "DeviceCodeStatusResponse" to DeviceCodeStatusResponse.serializer(),
        "DeviceResponse" to DeviceResponse.serializer(),
        "FirstAgentPairedPayload" to FirstAgentPairedPayload.serializer(),
        "ForgotPasswordRequest" to ForgotPasswordRequest.serializer(),
        "ForgotPasswordResponse" to ForgotPasswordResponse.serializer(),
        "GoogleAuthRequest" to GoogleAuthRequest.serializer(),
        "MeResponse" to MeResponse.serializer(),
        "MobileTokenRequest" to MobileTokenRequest.serializer(),
        "MobileTokenResponse" to MobileTokenResponse.serializer(),
        "PairingClaimRequest" to PairingClaimRequest.serializer(),
        "PairingClaimResponse" to PairingClaimResponse.serializer(),
        "PreviewLaunchRequest" to PreviewLaunchRequest.serializer(),
        "PreviewLaunchResponse" to PreviewLaunchResponse.serializer(),
        "ReRegisterAgentResponse" to ReRegisterAgentResponse.serializer(),
        "ResendRateLimitedDetail" to ResendRateLimitedDetail.serializer(),
        "ResendRateLimitedErrorBody" to ResendRateLimitedErrorBody.serializer(),
        "ResendVerificationRequest" to ResendVerificationRequest.serializer(),
        "ResendVerificationResponse" to ResendVerificationResponse.serializer(),
        "ResetErrorBody" to ResetErrorBody.serializer(),
        "ResetErrorDetail" to ResetErrorDetail.serializer(),
        "ResetIpRateLimitedDetail" to ResetIpRateLimitedDetail.serializer(),
        "ResetIpRateLimitedErrorBody" to ResetIpRateLimitedErrorBody.serializer(),
        "ResetPasswordRequest" to ResetPasswordRequest.serializer(),
        "ResetPasswordResponse" to ResetPasswordResponse.serializer(),
        "SessionModeOrderDto" to SessionModeOrderDto.serializer(),
        "ShortcutDeletedPayload" to ShortcutDeletedPayload.serializer(),
        "ShortcutDto" to ShortcutDto.serializer(),
        "TemplateDeletedPayload" to TemplateDeletedPayload.serializer(),
        "TemplateDto" to TemplateDto.serializer(),
        "TrustPinResponse" to TrustPinResponse.serializer(),
        "UpdateCustomAgentTypeRequest" to UpdateCustomAgentTypeRequest.serializer(),
        "UpdateSessionModeOrderRequest" to UpdateSessionModeOrderRequest.serializer(),
        "UpdateShortcutRequest" to UpdateShortcutRequest.serializer(),
        "UpdateTemplateRequest" to UpdateTemplateRequest.serializer(),
        "UserAuthResponse" to UserAuthResponse.serializer(),
        "UserLoginRequest" to UserLoginRequest.serializer(),
        "UserRegisterRequest" to UserRegisterRequest.serializer(),
        "VerificationRequiredDetail" to VerificationRequiredDetail.serializer(),
        "VerificationRequiredErrorBody" to VerificationRequiredErrorBody.serializer(),
        "VerifyEmailRequest" to VerifyEmailRequest.serializer(),
    )

    /** Agent shapes that `CentralApi` or `AutoScanWsClient` also decode, without input coercion. */
    private val agentTypesAlsoReadByTheCentralDecoder = setOf(
        "AutoScanInstanceDto",
        "VersionInfoResponse",
        "VoiceDictationAudioRequest",
        "VoiceDictationAudioResponse",
        "VoiceDictationFinishRequest",
        "VoiceDictationResponse",
        "VoiceDictationResultResponse",
    )

    val types: Set<String> = agent.keys + central.keys

    fun entry(type: String): Entry? {
        agent[type]?.let { serializer ->
            val decoders =
                if (type in agentTypesAlsoReadByTheCentralDecoder) listOf(agentJson, centralJson)
                else listOf(agentJson)
            return Entry(serializer, decoders)
        }
        return central[type]?.let { Entry(it, listOf(centralJson)) }
    }
}
