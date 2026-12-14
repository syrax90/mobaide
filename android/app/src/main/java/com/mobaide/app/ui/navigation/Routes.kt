package com.mobaide.app.ui.navigation

import android.net.Uri

object Routes {
    const val LOGIN = "login"
    const val REGISTER = "register"
    const val VERIFY_EMAIL = "verify_email/{email}"
    const val AGENT_LIST = "agent_list"
    const val SESSION_LIST = "session_list"
    const val SESSION_DETAIL = "session_detail/{sessionId}?stopped={stopped}"
    const val CREATE_SESSION = "create_session?workspace={workspace}"
    const val SETTINGS = "settings"
    const val AGENT_SETTINGS = "agent_settings"
    const val SUPPORT = "support"
    const val AUTO_SCAN_DETAIL = "auto_scan_detail/{workspaceName}"
    const val CONNECTIONS = "connections"
    const val WORKSPACES = "workspaces"
    const val GIT_MANAGEMENT = "git/{workspaceName}"
    const val SESSION_GIT_CHANGES =
        "session_git_changes/{sessionId}?commit={commit}&sync={sync}&rebase={rebase}"
    const val SESSION_GIT_DIFF =
        "session_git_diff/{sessionId}?path={path}&scope={scope}&origPath={origPath}"
    const val SESSION_GIT_CONFLICT = "session_git_conflict/{sessionId}?path={path}"
    const val INCOMPATIBLE_SERVER = "incompatible_server"
    const val TEMPLATES = "templates"
    const val DEVICES = "devices"
    const val GET_APPROVAL = "get_approval"

    const val FORGOT_PASSWORD = "forgot_password"
    const val RESET_PASSWORD = "reset_password/{email}"

    /** [stoppedSessionId] marks a hand-off from the terminal whose session was
     *  just stopped from its sessions panel: the drawer arrives already open. */
    fun sessionDetail(sessionId: String, stoppedSessionId: String? = null) =
        if (stoppedSessionId == null) "session_detail/$sessionId"
        else "session_detail/$sessionId?stopped=${Uri.encode(stoppedSessionId)}"
    /** [workspace] opens the wizard at its mode step in that workspace (a
     *  workspace's "+" in the sessions panel); null starts at the workspace step. */
    fun createSession(workspace: String? = null) =
        if (workspace == null) "create_session" else "create_session?workspace=${Uri.encode(workspace)}"
    fun autoScanDetail(workspaceName: String) =
        "auto_scan_detail/${Uri.encode(workspaceName)}"
    fun verifyEmail(email: String) = "verify_email/${Uri.encode(email)}"
    fun resetPassword(email: String) = "reset_password/${Uri.encode(email)}"
    fun gitManagement(workspaceName: String) = "git/${Uri.encode(workspaceName)}"
    /** [commit] presents the commit sheet over the list on arrival (the terminal
     *  menu's Commit…), [sync] the Fetch / Pull / Push sheet (its Fetch / Pull / Push…),
     *  [rebase] the Rebase sheet (its Rebase…). */
    fun sessionGitChanges(
        sessionId: String,
        commit: Boolean = false,
        sync: Boolean = false,
        rebase: Boolean = false,
    ) = "session_git_changes/$sessionId?commit=$commit&sync=$sync&rebase=$rebase"

    // Query args, not path segments: a repo-relative path carries `/`, spaces
    // and `#`. Uri.encode leaves no raw `+`, so the navigation library's single
    // decode returns the path byte-for-byte.
    fun sessionGitDiff(sessionId: String, path: String, scope: String, origPath: String?): String {
        val base = "session_git_diff/$sessionId?path=${Uri.encode(path)}&scope=${Uri.encode(scope)}"
        return if (origPath == null) base else "$base&origPath=${Uri.encode(origPath)}"
    }

    fun sessionGitConflict(sessionId: String, path: String) =
        "session_git_conflict/$sessionId?path=${Uri.encode(path)}"

    /** Saved-state key the conflict resolver leaves its outcome under for the Changes screen. */
    const val RESULT_GIT_CONFLICT_MESSAGE = "git_conflict_message"
}
