package com.mobaide.app.ui.sessions.panel

import com.mobaide.app.data.network.dto.SessionResponse
import com.mobaide.app.data.network.dto.WorkspaceInfo
import java.text.Collator

/**
 * The sessions panel's tree under one agent: its sessions grouped by
 * workspace. Pure, so the grouping rules are testable without a UI; a port of
 * the web client's `sessionsTree.ts`, which both mobile clients follow.
 */
data class SessionGroup(
    /** Unique within one agent; rows and the fold state are keyed by it. */
    val key: String,
    /** The workspace name, or null for the sessions that belong to none. */
    val workspace: String?,
    /** The agent still has this workspace, so a session can be started in it. */
    val configured: Boolean,
    val sessions: List<SessionResponse>,
)

/** The key of the group for sessions outside every workspace. */
const val OTHER_GROUP_KEY = "other"

private val TRAILING_SEPARATORS = Regex("[\\\\/]+$")
private val DRIVE_ROOT = Regex("[A-Za-z]:")

private fun holdsFolder(workspacePath: String, cwd: String): Boolean {
    val base = workspacePath.replace(TRAILING_SEPARATORS, "")
    // A workspace at a filesystem root would claim every folder on the disk.
    if (base.isEmpty() || DRIVE_ROOT.matches(base)) return false
    return cwd == base || cwd.startsWith("$base/") || cwd.startsWith("$base\\")
}

/**
 * Which workspace a session belongs to. A session started from a workspace
 * names it, and an Auto Scan session names the workspace that owns its
 * worktree; one started in a typed folder belongs to the deepest workspace
 * whose folder holds it, so a path typed by hand still lands with its project.
 */
private fun workspaceOf(session: SessionResponse, workspaces: List<WorkspaceInfo>): String? {
    session.workspace_name?.takeIf { it.isNotEmpty() }?.let { return it }
    session.worktree_workspace?.takeIf { it.isNotEmpty() }?.let { return it }
    val cwd = session.cwd?.takeIf { it.isNotEmpty() } ?: return null
    var owner: WorkspaceInfo? = null
    for (workspace in workspaces) {
        if (!holdsFolder(workspace.path, cwd)) continue
        if (owner == null || workspace.path.length > owner.path.length) owner = workspace
    }
    return owner?.name
}

/**
 * Every workspace of the agent in its own order, each with its sessions (empty
 * ones too, so each can start a session), then the workspaces that only
 * sessions still name (deleted or renamed since), then the sessions outside
 * every workspace. Sessions keep the agent's order inside a group.
 */
fun groupSessionsByWorkspace(
    sessions: List<SessionResponse>,
    workspaces: List<WorkspaceInfo>,
): List<SessionGroup> {
    val configured = workspaces.mapTo(HashSet()) { it.name }
    val byWorkspace = LinkedHashMap<String, MutableList<SessionResponse>>()
    val other = mutableListOf<SessionResponse>()
    for (session in sessions) {
        val name = workspaceOf(session, workspaces)
        if (name == null) other += session else byWorkspace.getOrPut(name) { mutableListOf() } += session
    }

    val groups = workspaces.mapTo(mutableListOf()) { workspace ->
        SessionGroup(
            key = "w:${workspace.name}",
            workspace = workspace.name,
            configured = true,
            sessions = byWorkspace[workspace.name].orEmpty(),
        )
    }
    val collator = Collator.getInstance()
    byWorkspace.keys
        .filter { it !in configured }
        .sortedWith(collator::compare)
        .forEach { name ->
            groups += SessionGroup(
                key = "w:$name",
                workspace = name,
                configured = false,
                sessions = byWorkspace.getValue(name),
            )
        }
    if (other.isNotEmpty()) {
        groups += SessionGroup(key = OTHER_GROUP_KEY, workspace = null, configured = false, sessions = other)
    }
    return groups
}

/**
 * The key of the "Other workspaces" node, which holds the workspaces with no
 * session. Folded by default, so its fold key in the fold store means the user
 * opened it. Workspace keys start with `w:`, so it cannot clash.
 */
const val IDLE_GROUP_KEY = "idle"

/**
 * The tree's two parts under one agent: [active] holds the groups with at
 * least one row, in the tree's order; [idle] the agent's workspaces with no
 * session, in its order. A row that is still fading out keeps its group in
 * [active] until it is gone.
 */
data class WorkspaceSections(val active: List<SessionGroup>, val idle: List<SessionGroup>)

/**
 * Puts the workspaces where the user works now first and folds the rest away
 * under "Other workspaces", so a long list of unused workspaces does not push
 * the sessions off screen.
 */
fun splitIdleWorkspaces(groups: List<SessionGroup>): WorkspaceSections {
    val (active, idle) = groups.partition { it.sessions.isNotEmpty() }
    return WorkspaceSections(active, idle)
}

/** The workspace names of the groups the user can drag into a new order. */
fun reorderableWorkspaces(groups: List<SessionGroup>): List<String> =
    groups.mapNotNull { group -> group.workspace.takeIf { group.configured } }

/**
 * The agent's whole workspace order after the user dragged some of them: the
 * names in [moved] take the places those names held in [all], in their new
 * order, and every other workspace keeps its place. `PATCH
 * /api/projects/order` takes only the complete list.
 */
fun mergeWorkspaceOrder(all: List<String>, moved: List<String>): List<String> {
    val known = all.toHashSet()
    val placed = moved.filter { it in known }
    val movedSet = placed.toHashSet()
    var next = 0
    return all.map { name ->
        if (name !in movedSet) return@map name
        val replacement = placed.getOrNull(next) ?: name
        next += 1
        replacement
    }
}

/** `items` ranked by [order]; an item the order does not name keeps its place after the named ones. */
fun <T> rankedBy(items: List<T>, order: List<String>, keyOf: (T) -> String): List<T> {
    val rank = order.withIndex().associate { (index, key) -> key to index }
    return items.sortedBy { rank[keyOf(it)] ?: Int.MAX_VALUE }
}

/** The sessions in the order the panel shows them, for "the nearest row". */
fun displayOrder(groups: List<SessionGroup>): List<SessionResponse> = groups.flatMap { it.sessions }

/** The last segment of a folder path, for a row its group does not name. */
fun folderName(path: String): String {
    val trimmed = path.replace(TRAILING_SEPARATORS, "")
    val cut = maxOf(trimmed.lastIndexOf('/'), trimmed.lastIndexOf('\\'))
    return trimmed.substring(cut + 1).ifEmpty { path }
}
