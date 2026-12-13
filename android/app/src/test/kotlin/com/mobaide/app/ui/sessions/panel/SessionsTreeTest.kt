package com.mobaide.app.ui.sessions.panel

import com.mobaide.app.data.network.dto.SessionResponse
import com.mobaide.app.data.network.dto.WorkspaceInfo
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * The panel's grouping, shared with the web client (`sessionsTree.test.ts`):
 * which workspace each session lands in, and the order of the groups.
 */
class SessionsTreeTest {

    private fun session(id: String, workspace: String? = null, cwd: String? = null) = SessionResponse(
        session_id = id,
        state = "running",
        created_at = "2026-08-04T10:00:00Z",
        workspace_name = workspace,
        cwd = cwd,
    )

    /** Each group as `[key, configured, session ids]`, in the order the panel shows them. */
    private fun layout(groups: List<SessionGroup>) =
        groups.map { group -> Triple(group.key, group.configured, group.sessions.map { it.session_id }) }

    @Test
    fun listsTheAgentsWorkspacesInItsOrder_thenNamesOnlySessionsKeep_thenTheRest() {
        val workspaces = listOf(
            WorkspaceInfo(name = "web", path = "/srv/web"),
            WorkspaceInfo(name = "docs", path = "/srv/docs"),
            WorkspaceInfo(name = "api", path = "/srv/api"),
        )
        val groups = groupSessionsByWorkspace(
            listOf(
                session("s1", workspace = "web"),
                session("s2", workspace = "zeta"),
                session("s3", cwd = "/tmp/scratch"),
                session("s4", workspace = "api"),
                session("s5", workspace = "alpha"),
                session("s6", workspace = "web"),
                session("s7"),
            ),
            workspaces,
        )

        // `docs` stays though empty: each listed workspace is where a new
        // session can start. `alpha` and `zeta` were deleted or renamed
        // since, so nothing can start there.
        assertEquals(
            listOf(
                Triple("w:web", true, listOf("s1", "s6")),
                Triple("w:docs", true, emptyList()),
                Triple("w:api", true, listOf("s4")),
                Triple("w:alpha", false, listOf("s5")),
                Triple("w:zeta", false, listOf("s2")),
                Triple(OTHER_GROUP_KEY, false, listOf("s3", "s7")),
            ),
            layout(groups),
        )
        assertEquals(
            listOf("w:web", "w:docs", "w:api"),
            groupSessionsByWorkspace(listOf(session("s1", workspace = "web")), workspaces).map { it.key },
        )
    }

    @Test
    fun groupsEachSessionUnderTheDeepestWorkspaceThatHoldsIt() {
        // The shallower workspace comes first, so a first match would win
        // wrongly; a root workspace would otherwise claim every folder on the disk.
        val workspaces = listOf(
            WorkspaceInfo(name = "root", path = "/"),
            WorkspaceInfo(name = "app", path = "/srv/app/"),
            WorkspaceInfo(name = "web", path = "/srv/app/web"),
            WorkspaceInfo(name = "tool", path = "C:\\code\\tool"),
            WorkspaceInfo(name = "drive", path = "D:\\"),
        )
        val cases = listOf(
            Triple("names its workspace, whatever its folder", session("s1", workspace = "app", cwd = "/srv/app/web"), "w:app"),
            Triple("ran inside a nested workspace", session("s1", cwd = "/srv/app/web/src"), "w:web"),
            Triple("ran in a workspace folder itself", session("s1", cwd = "/srv/app"), "w:app"),
            Triple("ran in a sibling that only shares a name prefix", session("s1", cwd = "/srv/app-old"), OTHER_GROUP_KEY),
            Triple("ran in a Windows folder", session("s1", cwd = "C:\\code\\tool\\bin"), "w:tool"),
            Triple("ran under a workspace at the filesystem root", session("s1", cwd = "/home/me"), OTHER_GROUP_KEY),
            Triple("ran under a workspace at a drive root", session("s1", cwd = "D:\\work"), OTHER_GROUP_KEY),
        )
        for ((case, session, key) in cases) {
            val groups = groupSessionsByWorkspace(listOf(session), workspaces)
            assertEquals(case, key, groups.first { it.sessions.isNotEmpty() }.key)
        }
    }
}
