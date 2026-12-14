import XCTest
@testable import Mobaide

/// The panel's grouping rules, the same cases as web `sessionsTree.test.ts`:
/// every client must put a session under the same workspace.
final class SessionsTreeTests: XCTestCase {
    private func session(
        _ id: String, workspace: String? = nil, cwd: String? = nil, worktreeWorkspace: String? = nil
    ) -> SessionResponse {
        makeSessionResponse(id: id, workspaceName: workspace, cwd: cwd, worktreeWorkspace: worktreeWorkspace)
    }

    private func layout(_ groups: [SessionGroup]) -> [String] {
        groups.map { "\($0.key) \($0.configured) \($0.sessions.map(\.session_id))" }
    }

    func testListsTheAgentsWorkspacesInItsOrderThenNamesOnlySessionsKeepThenTheRest() {
        let workspaces = [
            WorkspaceInfo(name: "web", path: "/srv/web"),
            WorkspaceInfo(name: "docs", path: "/srv/docs"),
            WorkspaceInfo(name: "api", path: "/srv/api"),
        ]

        let groups = SessionsTree.group([
            session("s1", workspace: "web"),
            session("s2", workspace: "zeta"),
            session("s3", cwd: "/tmp/scratch"),
            session("s4", workspace: "api"),
            session("s5", workspace: "alpha"),
            session("s6", workspace: "web"),
            session("s7"),
        ], workspaces: workspaces)

        // `docs` stays though empty: each listed workspace is where a new
        // session can start. `alpha` and `zeta` were deleted or renamed since.
        XCTAssertEqual(layout(groups), [
            #"w:web true ["s1", "s6"]"#,
            #"w:docs true []"#,
            #"w:api true ["s4"]"#,
            #"w:alpha false ["s5"]"#,
            #"w:zeta false ["s2"]"#,
            #"other false ["s3", "s7"]"#,
        ])
        XCTAssertEqual(
            SessionsTree.group([session("s1", workspace: "web")], workspaces: workspaces).map(\.key),
            ["w:web", "w:docs", "w:api"],
            "no empty group for sessions outside every workspace"
        )
    }

    func testGroupsASessionByItsWorkspaceOrTheDeepestFolderThatHoldsIt() {
        // The shallower workspace comes first, so a first match would win
        // wrongly; a root workspace would otherwise claim every folder.
        let workspaces = [
            WorkspaceInfo(name: "root", path: "/"),
            WorkspaceInfo(name: "app", path: "/srv/app/"),
            WorkspaceInfo(name: "web", path: "/srv/app/web"),
            WorkspaceInfo(name: "tool", path: #"C:\code\tool"#),
            WorkspaceInfo(name: "drive", path: #"D:\"#),
        ]
        let cases: [(String, SessionResponse, String)] = [
            ("names its workspace, whatever its folder", session("s1", workspace: "app", cwd: "/srv/app/web"), "w:app"),
            (
                "runs in a worktree the workspace owns",
                session("s1", cwd: "/home/me/.mobaide/worktrees/app/cla-1", worktreeWorkspace: "app"),
                "w:app"
            ),
            (
                "names its workspace and a worktree owner",
                session("s1", workspace: "web", cwd: "/srv/app/web", worktreeWorkspace: "app"),
                "w:web"
            ),
            ("ran inside a nested workspace", session("s1", cwd: "/srv/app/web/src"), "w:web"),
            ("ran in a workspace folder itself", session("s1", cwd: "/srv/app"), "w:app"),
            ("ran in a sibling that only shares a name prefix", session("s1", cwd: "/srv/app-old"), "other"),
            ("ran in a Windows folder", session("s1", cwd: #"C:\code\tool\bin"#), "w:tool"),
            ("ran under a workspace at the filesystem root", session("s1", cwd: "/home/me"), "other"),
            ("ran under a workspace at a drive root", session("s1", cwd: #"D:\work"#), "other"),
        ]
        for (name, session, key) in cases {
            let groups = SessionsTree.group([session], workspaces: workspaces)
            XCTAssertEqual(groups.first { !$0.sessions.isEmpty }?.key, key, name)
        }
    }

    func testSplitIdleKeepsTheGroupsInUseFirstAndFoldsTheEmptyWorkspacesAway() {
        let groups = SessionsTree.group([
            session("s1", workspace: "api"),
            session("s2", workspace: "legacy"),
            session("s3", cwd: "/tmp/scratch"),
        ], workspaces: [
            WorkspaceInfo(name: "web", path: "/srv/web"),
            WorkspaceInfo(name: "api", path: "/srv/api"),
            WorkspaceInfo(name: "docs", path: "/srv/docs"),
        ])

        let (active, idle) = SessionsTree.splitIdle(groups)

        XCTAssertEqual(layout(active), [#"w:api true ["s1"]"#, #"w:legacy false ["s2"]"#, #"other false ["s3"]"#])
        XCTAssertEqual(layout(idle), [#"w:web true []"#, #"w:docs true []"#])
        XCTAssertEqual(SessionsTree.reorderableWorkspaces(active), ["api"], "only configured workspaces can be saved")
    }

    func testMergeWorkspaceOrderPutsTheMovedWorkspacesIntoThePlacesTheyHeld() {
        // b, c and d hold sessions; a and e are under "Other workspaces".
        XCTAssertEqual(SessionsTree.mergeWorkspaceOrder(["a", "b", "c", "d", "e"], moved: ["d", "b", "c"]), ["a", "d", "b", "c", "e"])
        // `gone` was deleted on another device while the user dragged.
        XCTAssertEqual(SessionsTree.mergeWorkspaceOrder(["a", "b", "c"], moved: ["c", "gone", "a"]), ["c", "b", "a"])
        XCTAssertEqual(SessionsTree.mergeWorkspaceOrder(["a", "b"], moved: []), ["a", "b"])
    }
}
