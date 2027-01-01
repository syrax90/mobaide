package com.mobaide.app.data.network.dto

import kotlinx.serialization.Serializable

/**
 * DTO mirroring the server-side CopilotOptionsModel; serialized as JSON on
 * session creation.
 */
@Serializable
data class CopilotOptionsModel(
    val allow_all: Boolean = false,
    // Copilot's --sandbox; false sends no flag, so a sandbox saved in Copilot stays on.
    val sandbox: Boolean = false,
    // Copilot's --model fusion --fusion-tier; null sends no flag (Copilot's own model setting).
    val fusion_tier: String? = null,
    val worktree: Boolean = false,
    val branch_name: String? = null,
    // The ref the new worktree starts from; null = the agent's default branch.
    val base_branch: String? = null,
)
