package com.mobaide.app.ui.sessions.panel

import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.events.OtherAgentChannels
import com.mobaide.app.data.repository.WorkspacesRepository
import io.mockk.coEvery
import io.mockk.coVerify
import io.mockk.every
import io.mockk.mockk
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.async
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Test

/**
 * The tree's workspace-order saves pick the agent's path when a save runs, not
 * when it was dropped: the connected agent's API follows the live connection.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class WorkspaceOrderSavesTest {

    @Test
    fun aSaveQueuedBeforeAnAgentSwitch_reachesItsAgentThroughItsOwnChannel() = runTest {
        val workspacesRepo = mockk<WorkspacesRepository>()
        val channels = mockk<OtherAgentChannels>()
        var connected = "a1"
        val tokenStore = mockk<TokenStore>()
        every { tokenStore.getAgentId() } answers { connected }
        val gate = CompletableDeferred<Unit>()
        coEvery { channels.reorderWorkspaces("c3", any()) } coAnswers {
            gate.await()
            emptyList()
        }
        coEvery { channels.reorderWorkspaces("a1", any()) } returns emptyList()
        val saves = WorkspaceOrderSaves(workspacesRepo, channels, tokenStore)

        val earlier = async { saves.save("c3", listOf("q", "p")) }
        runCurrent()
        // Dropped while a1 is the connected agent, behind the save above.
        val queued = async { saves.save("a1", listOf("y", "x")) }
        runCurrent()
        // The user switches to another computer while it waits.
        connected = "b2"
        gate.complete(Unit)
        earlier.await()
        queued.await()

        coVerify(exactly = 1) { channels.reorderWorkspaces("a1", listOf("y", "x")) }
        coVerify(exactly = 0) { workspacesRepo.reorderWorkspaces(any()) }
    }
}
