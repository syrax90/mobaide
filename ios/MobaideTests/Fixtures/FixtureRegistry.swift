import Foundation
@testable import Mobaide

struct FixtureMismatch: Error, CustomStringConvertible {
    let typeName: String
    let caseName: String
    let expected: JSONValue
    let actual: JSONValue

    var description: String {
        "\(typeName).\(caseName) round-trip mismatch:\n  expected: \(expected)\n  actual:   \(actual)"
    }
}

/// Maps fixture `type` names to type-erased round-trip runners. The DTO
/// fixture test asserts bidirectionally: every fixture file has a runner and
/// every registered type has at least one fixture file.
enum FixtureRegistry {
    struct Runner: Sendable {
        let run: @Sendable (String, DTOFixtureCase) throws -> Void
    }

    static func runner<T: Codable>(_ type: T.Type) -> Runner {
        Runner { typeName, fixtureCase in
            let wireData = try WireJSON.encoder().encode(fixtureCase.wire)
            let decoded = try WireJSON.decoder().decode(T.self, from: wireData)
            let reencoded = try WireJSON.encoder().encode(decoded)
            let actual = try WireJSON.decoder().decode(JSONValue.self, from: reencoded)
            let expected = fixtureCase.decoded_canonical ?? fixtureCase.wire
            guard actual == expected else {
                throw FixtureMismatch(
                    typeName: typeName,
                    caseName: fixtureCase.name,
                    expected: expected,
                    actual: actual
                )
            }
        }
    }

    static let all: [String: Runner] = [
        // AgentDto.swift
        "AgentSummaryResponse": runner(AgentSummaryResponse.self),
        "AgentOrderRequest": runner(AgentOrderRequest.self),
        "AgentOrderUpdatedPayload": runner(AgentOrderUpdatedPayload.self),
        "CreateAgentRequest": runner(CreateAgentRequest.self),
        "CreateAgentResponse": runner(CreateAgentResponse.self),
        "ReRegisterAgentResponse": runner(ReRegisterAgentResponse.self),
        "MobileTokenResponse": runner(MobileTokenResponse.self),
        "MobileTokenRequest": runner(MobileTokenRequest.self),
        // AgentSettingsDto.swift
        "AgentSettingsResponse": runner(AgentSettingsResponse.self),
        "KeepAwakeSettingsRequest": runner(KeepAwakeSettingsRequest.self),
        "ContinueInterruptedChatsRequest": runner(ContinueInterruptedChatsRequest.self),
        "AntigravityKeySaveResponse": runner(AntigravityKeySaveResponse.self),
        "AntigravityUseForRequest": runner(AntigravityUseForRequest.self),
        // PreviewDto.swift
        "PreviewsResponse": runner(PreviewsResponse.self),
        "PreviewGrant": runner(PreviewGrant.self),
        "PreviewsChangedPayload": runner(PreviewsChangedPayload.self),
        "CreatePreviewRequest": runner(CreatePreviewRequest.self),
        "PreviewsSettingsRequest": runner(PreviewsSettingsRequest.self),
        "PreviewLaunchRequest": runner(PreviewLaunchRequest.self),
        "PreviewLaunchResponse": runner(PreviewLaunchResponse.self),
        // AntigravityOptionsModel.swift
        "AntigravityOptionsModel": runner(AntigravityOptionsModel.self),
        // OpenCodeOptionsModel.swift
        "OpenCodeOptionsModel": runner(OpenCodeOptionsModel.self),
        // PiOptionsModel.swift
        "PiOptionsModel": runner(PiOptionsModel.self),
        // AuthDto.swift
        "TokenRequest": runner(TokenRequest.self),
        "TokenResponse": runner(TokenResponse.self),
        "RefreshRequest": runner(RefreshRequest.self),
        "UserRegisterRequest": runner(UserRegisterRequest.self),
        "UserLoginRequest": runner(UserLoginRequest.self),
        "GoogleAuthRequest": runner(GoogleAuthRequest.self),
        "UserAuthResponse": runner(UserAuthResponse.self),
        "VerifyEmailRequest": runner(VerifyEmailRequest.self),
        "ResendVerificationRequest": runner(ResendVerificationRequest.self),
        "ResendVerificationResponse": runner(ResendVerificationResponse.self),
        "VerificationRequiredDetail": runner(VerificationRequiredDetail.self),
        "VerificationRequiredErrorBody": runner(VerificationRequiredErrorBody.self),
        "ResendRateLimitedDetail": runner(ResendRateLimitedDetail.self),
        "ResendRateLimitedErrorBody": runner(ResendRateLimitedErrorBody.self),
        "ForgotPasswordRequest": runner(ForgotPasswordRequest.self),
        "ForgotPasswordResponse": runner(ForgotPasswordResponse.self),
        "ResetPasswordRequest": runner(ResetPasswordRequest.self),
        "ResetPasswordResponse": runner(ResetPasswordResponse.self),
        "ResetIpRateLimitedDetail": runner(ResetIpRateLimitedDetail.self),
        "ResetIpRateLimitedErrorBody": runner(ResetIpRateLimitedErrorBody.self),
        "ResetErrorDetail": runner(ResetErrorDetail.self),
        "ResetErrorBody": runner(ResetErrorBody.self),
        "DeleteAccountRequest": runner(DeleteAccountRequest.self),
        "CancelAccountDeletionResponse": runner(CancelAccountDeletionResponse.self),
        "MeResponse": runner(MeResponse.self),
        "DeleteAccountReauthDetail": runner(DeleteAccountReauthDetail.self),
        "DeleteAccountReauthErrorBody": runner(DeleteAccountReauthErrorBody.self),
        // AutoScanDto.swift
        "AutoScanInstanceDto": runner(AutoScanInstanceDto.self),
        "AutoScanListResponse": runner(AutoScanListResponse.self),
        "StartScanRequest": runner(StartScanRequest.self),
        "AutoScanTemplatesResponse": runner(AutoScanTemplatesResponse.self),
        "StopScanRequest": runner(StopScanRequest.self),
        "RunNowRequest": runner(RunNowRequest.self),
        "RunNowResponse": runner(RunNowResponse.self),
        // AutoScanFilterDto.swift
        "AutoScanFilterDto": runner(AutoScanFilterDto.self),
        "LinearLabelDto": runner(LinearLabelDto.self),
        "LinearStateDto": runner(LinearStateDto.self),
        // CloudVoiceDto.swift
        "CloudVoiceStatus": runner(CloudVoiceStatus.self),
        "CloudVoiceChangedPayload": runner(CloudVoiceChangedPayload.self),
        // ChatDto.swift
        "ChatStoredSessionsResponse": runner(ChatStoredSessionsResponse.self),
        // ClaudeOptionsModel.swift
        "ClaudeOptionsModel": runner(ClaudeOptionsModel.self),
        // CodexLoginDto.swift
        "CodexLoginRequest": runner(CodexLoginRequest.self),
        "CodexLoginResponse": runner(CodexLoginResponse.self),
        // CodexOptionsModel.swift
        "CodexOptionsModel": runner(CodexOptionsModel.self),
        // CopilotOptionsModel.swift
        "CopilotOptionsModel": runner(CopilotOptionsModel.self),
        // CursorOptionsModel.swift
        "CursorOptionsModel": runner(CursorOptionsModel.self),
        // JunieOptionsModel.swift
        "JunieOptionsModel": runner(JunieOptionsModel.self),
        // CustomAgentTypeDto.swift
        "CustomAgentTypeDto": runner(CustomAgentTypeDto.self),
        "CreateCustomAgentTypeRequest": runner(CreateCustomAgentTypeRequest.self),
        "UpdateCustomAgentTypeRequest": runner(UpdateCustomAgentTypeRequest.self),
        "CustomTypeDeletedPayload": runner(CustomTypeDeletedPayload.self),
        "CustomAgentTypesResponse": runner(CustomAgentTypesResponse.self),
        "SessionModeOrderDto": runner(SessionModeOrderDto.self),
        "UpdateSessionModeOrderRequest": runner(UpdateSessionModeOrderRequest.self),
        // DeviceDto.swift
        "DeviceResponse": runner(DeviceResponse.self),
        "RegisterPushTokenRequest": runner(RegisterPushTokenRequest.self),
        // ForceUpdateResponse.swift
        "ForceUpdateResponse": runner(ForceUpdateResponse.self),
        // GitDto.swift
        "GitItem": runner(GitItem.self),
        "GitItemsResponse": runner(GitItemsResponse.self),
        "WorktreeBasesResponse": runner(WorktreeBasesResponse.self),
        "GitDeleteItem": runner(GitDeleteItem.self),
        "GitDeleteRequest": runner(GitDeleteRequest.self),
        "GitDeleteResultItem": runner(GitDeleteResultItem.self),
        "GitDeleteResponse": runner(GitDeleteResponse.self),
        "GitDeleteJobResponse": runner(GitDeleteJobResponse.self),
        "BusyHolder": runner(BusyHolder.self),
        "BusyByResponse": runner(BusyByResponse.self),
        "GitBranchCreateRequest": runner(GitBranchCreateRequest.self),
        "GitCheckoutRequest": runner(GitCheckoutRequest.self),
        "GitBranchResponse": runner(GitBranchResponse.self),
        "GitStatusResponse": runner(GitStatusResponse.self),
        "GitDiffResponse": runner(GitDiffResponse.self),
        "GitPathsRequest": runner(GitPathsRequest.self),
        "GitDiscardRequest": runner(GitDiscardRequest.self),
        "GitMutationResponse": runner(GitMutationResponse.self),
        "GitCommitRequest": runner(GitCommitRequest.self),
        "GitCommitResponse": runner(GitCommitResponse.self),
        "GitCommitContextResponse": runner(GitCommitContextResponse.self),
        "GitPullRequest": runner(GitPullRequest.self),
        "GitPushRequest": runner(GitPushRequest.self),
        "GitJobResponse": runner(GitJobResponse.self),
        "GitRebaseRequest": runner(GitRebaseRequest.self),
        "GitRebaseResponse": runner(GitRebaseResponse.self),
        "GitConflictResponse": runner(GitConflictResponse.self),
        "GitConflictResolveRequest": runner(GitConflictResolveRequest.self),
        "GitConflictTakeRequest": runner(GitConflictTakeRequest.self),
        "GitConflictRestoreRequest": runner(GitConflictRestoreRequest.self),
        // PairingDtos.swift
        "PairingClaimRequest": runner(PairingClaimRequest.self),
        "PairingClaimResponse": runner(PairingClaimResponse.self),
        "DeviceCodeMintResponse": runner(DeviceCodeMintResponse.self),
        "DeviceCodeStatusResponse": runner(DeviceCodeStatusResponse.self),
        "DeviceCodeConfirmRequest": runner(DeviceCodeConfirmRequest.self),
        "TrustPinResponse": runner(TrustPinResponse.self),
        // WorkspaceInfo.swift
        "ProjectInfo": runner(WorkspaceInfo.self),
        // WorkspaceOrderRequest.swift
        "ProjectOrderRequest": runner(WorkspaceOrderRequest.self),
        // WorkspaceUpdate.swift
        "ProjectUpdate": runner(WorkspaceUpdate.self),
        // WorkspaceWrite.swift
        "ProjectWrite": runner(WorkspaceWrite.self),
        // SessionDto.swift
        "SessionKind": runner(SessionKind.self),
        "SessionResponse": runner(SessionResponse.self),
        "CreateSessionRequest": runner(CreateSessionRequest.self),
        "ScrollbackResponse": runner(ScrollbackResponse.self),
        // ShortcutDto.swift
        "ShortcutDto": runner(ShortcutDto.self),
        "CreateShortcutRequest": runner(CreateShortcutRequest.self),
        "UpdateShortcutRequest": runner(UpdateShortcutRequest.self),
        "ShortcutDeletedPayload": runner(ShortcutDeletedPayload.self),
        // TemplateDto.swift
        "TemplateDto": runner(TemplateDto.self),
        "CreateTemplateRequest": runner(CreateTemplateRequest.self),
        "UpdateTemplateRequest": runner(UpdateTemplateRequest.self),
        "TemplateDeletedPayload": runner(TemplateDeletedPayload.self),
        "FirstAgentPairedPayload": runner(FirstAgentPairedPayload.self),
        // FsDto.swift
        "FsDirsResponse": runner(FsDirsResponse.self),
        "SessionFilesResponse": runner(SessionFilesResponse.self),
        // VersionDto.swift
        "VersionInfoResponse": runner(VersionInfoResponse.self),
        // VoiceDto.swift
        "VoiceStatusResponse": runner(VoiceStatusResponse.self),
        "VoiceInstallRequest": runner(VoiceInstallRequest.self),
        "VoiceDictationCreateRequest": runner(VoiceDictationCreateRequest.self),
        "VoiceDictationResponse": runner(VoiceDictationResponse.self),
        "VoiceDictationAudioRequest": runner(VoiceDictationAudioRequest.self),
        "VoiceDictationAudioResponse": runner(VoiceDictationAudioResponse.self),
        "VoiceDictationFinishRequest": runner(VoiceDictationFinishRequest.self),
        "VoiceDictationResultResponse": runner(VoiceDictationResultResponse.self),
        "VoiceCleanupRequest": runner(VoiceCleanupRequest.self),
        "VoiceCleanupResponse": runner(VoiceCleanupResponse.self),
        "VoiceCleanupSettingsRequest": runner(VoiceCleanupSettingsRequest.self),
    ]
}
