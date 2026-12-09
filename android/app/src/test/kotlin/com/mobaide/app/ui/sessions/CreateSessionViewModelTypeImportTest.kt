package com.mobaide.app.ui.sessions

import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.local.PreferencesStore
import com.mobaide.app.data.network.RestApi
import com.mobaide.app.data.network.dto.AgentSummaryResponse
import com.mobaide.app.data.network.dto.CustomAgentTypeDto
import com.mobaide.app.data.network.dto.CustomAgentTypeImportResponse
import com.mobaide.app.data.network.dto.CustomAgentTypeImportSkip
import com.mobaide.app.data.network.dto.VersionInfoResponse
import com.mobaide.app.data.network.dto.WorkspaceInfo
import com.mobaide.app.data.repository.AgentRepository
import com.mobaide.app.data.repository.AutoScanRepository
import com.mobaide.app.data.repository.ComputerCustomTypes
import com.mobaide.app.data.repository.ComputerCustomTypesRepository
import com.mobaide.app.data.repository.CustomAgentTypesRepository
import com.mobaide.app.data.repository.GitRepository
import com.mobaide.app.data.repository.LinearMetadataRepository
import com.mobaide.app.data.repository.PathSuggestionRepository
import com.mobaide.app.data.repository.SessionRepository
import com.mobaide.app.data.repository.WorkspacesRepository
import com.mobaide.app.testing.MainDispatcherRule
import com.mobaide.app.ui.voice.DEFAULT_AGENT_NAME
import io.mockk.coEvery
import io.mockk.every
import io.mockk.mockk
import java.io.IOException
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test

/**
 * The one-time import of the account's custom agent types into a computer that
 * keeps its own list. The wizard offers it at most once per computer in an app
 * run, until the computer says `import_done`; a skip is an empty import.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class CreateSessionViewModelTypeImportTest {

    @get:Rule
    val mainDispatcherRule = MainDispatcherRule()

    private fun type(id: String): CustomAgentTypeDto = CustomAgentTypeDto(
        id = id,
        name = "Agent $id",
        command = "run-$id",
        created_at = "2026-12-01T10:00:00Z",
        updated_at = "2026-12-01T10:00:00Z",
    )

    private val accountTypes = MutableStateFlow(listOf(type("aaaaaaaaaaaa"), type("bbbbbbbbbbbb")))
    private val computer = MutableStateFlow<ComputerCustomTypes?>(ComputerCustomTypes(AGENT, emptyList(), importDone = false))
    private val offered = HashSet<String>()
    private val imports = ArrayList<List<String>>()
    private var importFails = false
    private val agents = MutableStateFlow<List<AgentSummaryResponse>>(emptyList())

    private val computerTypes = mockk<ComputerCustomTypesRepository>(relaxed = true) {
        every { state } returns computer
        every { accountTypes } returns this@CreateSessionViewModelTypeImportTest.accountTypes
        every { claimImportOffer(any()) } answers { offered.add(firstArg()) }
        coEvery { import(any()) } coAnswers {
            val sent = firstArg<List<CustomAgentTypeDto>>()
            if (importFails) throw IOException("offline")
            imports += sent.map { it.id }
            CustomAgentTypeImportResponse(
                types = sent,
                import_done = true,
                imported = sent.map { it.id }.filter { it != "bbbbbbbbbbbb" },
                skipped = sent.filter { it.id == "bbbbbbbbbbbb" }.map { CustomAgentTypeImportSkip(it.id, "name_taken") },
            )
        }
    }

    private fun viewModel(): CreateSessionViewModel {
        val workspacesRepo = mockk<WorkspacesRepository>(relaxed = true)
        val workspaces = listOf(WorkspaceInfo(name = "alpha", path = "/p/alpha", is_git = true))
        every { workspacesRepo.observeWorkspaces() } returns MutableStateFlow(workspaces)
        coEvery { workspacesRepo.listWorkspaces() } returns workspaces
        val sessionRepo = mockk<SessionRepository>(relaxed = true)
        coEvery { sessionRepo.getAgentVersion() } returns VersionInfoResponse(
            name = "mobaide_agent",
            server_version = "0.2.50",
            protocol_versions = listOf(8),
            min_client_version = 5,
            capabilities = Json.parseToJsonElement("""{"custom_agent_types":{"local":true}}""").jsonObject,
        )
        val prefs = mockk<PreferencesStore>(relaxed = true)
        coEvery { prefs.getLastUsedWorkspaceName() } returns null
        coEvery { prefs.getRecentCustomPaths(any()) } returns emptyList()
        val autoScanRepo = mockk<AutoScanRepository>(relaxed = true)
        every { autoScanRepo.getAutoScanPrompt() } returns "default auto scan prompt"
        val tokenStore = mockk<TokenStore>(relaxed = true) { every { getAgentId() } returns AGENT }
        val customTypesRepo = mockk<CustomAgentTypesRepository>(relaxed = true) {
            every { observeTypes() } returns MutableStateFlow(emptyList())
            every { observeModeOrder() } returns MutableStateFlow(emptyList())
        }
        return CreateSessionViewModel(
            workspacesRepo, sessionRepo, autoScanRepo, prefs, tokenStore, customTypesRepo,
            PathSuggestionRepository(mockk<RestApi>(), tokenStore),
            mockk<GitRepository>(relaxed = true) { every { changed } returns MutableSharedFlow() },
            mockk<LinearMetadataRepository>(relaxed = true),
            computerTypes,
            mockk<AgentRepository> { every { observeAgents() } returns agents },
        )
    }

    private fun CreateSessionViewModel.openModePick() {
        selectWorkspace("alpha")
        confirmWorkspace()
        refreshCliAvailability()
    }

    @Test
    fun theImportIsOfferedOnceOnTheModePick_withEveryAccountTypeSelected() = runTest {
        val vm = viewModel()
        advanceUntilIdle()
        // Not before the step that lists the custom types.
        assertEquals(TypeImportState.Hidden, vm.uiState.value.typeImport)

        vm.openModePick()
        advanceUntilIdle()

        assertEquals(
            TypeImportState.Offer(types = accountTypes.value, selected = setOf("aaaaaaaaaaaa", "bbbbbbbbbbbb")),
            vm.uiState.value.typeImport,
        )
        vm.dismissTypeImport()
        // A new list from the computer offers nothing again in this app run.
        computer.value = ComputerCustomTypes(AGENT, listOf(type("cccccccccccc")), importDone = false)
        advanceUntilIdle()
        assertEquals(TypeImportState.Hidden, vm.uiState.value.typeImport)
        // The user's own action still opens it.
        assertTrue(vm.uiState.value.canImportTypes)
        vm.openTypeImport()
        assertTrue(vm.uiState.value.typeImport is TypeImportState.Offer)
    }

    @Test
    fun aComputerThatAnsweredTheImport_getsNoOfferByItself() = runTest {
        computer.value = ComputerCustomTypes(AGENT, emptyList(), importDone = true)
        val vm = viewModel()
        advanceUntilIdle()

        vm.openModePick()
        advanceUntilIdle()

        assertEquals(TypeImportState.Hidden, vm.uiState.value.typeImport)
        assertTrue(offered.isEmpty())
    }

    @Test
    fun importSendsOnlyTheSelectedTypes_andASkipSendsAnEmptyList() = runTest {
        val vm = viewModel()
        advanceUntilIdle()
        vm.openModePick()
        advanceUntilIdle()

        vm.toggleImportType("aaaaaaaaaaaa")
        vm.confirmTypeImport()
        advanceUntilIdle()
        val done = vm.uiState.value.typeImport as TypeImportState.Done
        vm.openTypeImport()
        vm.skipTypeImport()
        advanceUntilIdle()

        assertEquals(listOf(listOf("bbbbbbbbbbbb"), emptyList()), imports)
        assertEquals(0, done.imported)
        assertEquals(1, done.skipped.size)
        assertTrue(done.skipped.single().startsWith("Agent bbbbbbbbbbbb"))
        assertEquals(TypeImportState.Hidden, vm.uiState.value.typeImport)
    }

    @Test
    fun aFailedImport_keepsTheOfferOpenForAnotherTry() = runTest {
        importFails = true
        val vm = viewModel()
        advanceUntilIdle()
        vm.openModePick()
        advanceUntilIdle()

        vm.confirmTypeImport()
        advanceUntilIdle()

        val offer = vm.uiState.value.typeImport as TypeImportState.Offer
        assertFalse(offer.sending)
        assertEquals(CustomAgentTypesCopy.importFailed(CustomAgentTypesCopy.NO_REASON), offer.error)
        assertEquals(setOf("aaaaaaaaaaaa", "bbbbbbbbbbbb"), offer.selected)
    }

    @Test
    fun onlyTheTypesTheComputerLacks_areOffered_andNothingWhenItHasThemAll() = runTest {
        computer.value = ComputerCustomTypes(AGENT, listOf(type("aaaaaaaaaaaa")), importDone = false)
        val vm = viewModel()
        advanceUntilIdle()
        vm.openModePick()
        advanceUntilIdle()

        assertEquals(
            TypeImportState.Offer(types = listOf(type("bbbbbbbbbbbb")), selected = setOf("bbbbbbbbbbbb")),
            vm.uiState.value.typeImport,
        )
        vm.dismissTypeImport()

        computer.value = ComputerCustomTypes(AGENT, accountTypes.value, importDone = false)
        advanceUntilIdle()
        assertFalse(vm.uiState.value.canImportTypes)
        vm.openTypeImport()
        assertEquals(TypeImportState.Hidden, vm.uiState.value.typeImport)
    }

    @Test
    fun theComputerName_followsTheAgentList_whenItLoadsLater() = runTest {
        val vm = viewModel()
        advanceUntilIdle()
        assertEquals(DEFAULT_AGENT_NAME, vm.uiState.value.computerName)

        agents.value = listOf(AgentSummaryResponse(
            agent_id = AGENT,
            name = "MacBook Pro",
            online = true,
            created_at = "2026-12-01T10:00:00Z",
        ))
        advanceUntilIdle()

        assertEquals("MacBook Pro", vm.uiState.value.computerName)
    }

    private companion object {
        const val AGENT = "agent-1"
    }
}
