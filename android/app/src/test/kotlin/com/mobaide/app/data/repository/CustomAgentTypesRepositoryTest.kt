package com.mobaide.app.data.repository

import com.mobaide.app.data.auth.UserIdentityStore
import com.mobaide.app.data.network.CentralApi
import com.mobaide.app.data.network.dto.CustomAgentTypeDto
import io.mockk.mockk
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The list behind [CustomAgentTypesRepository.observeTypes]: the custom agent
 * types that the connected computer keeps, and nothing for a computer that
 * keeps none. The mode order has its own test class.
 */
class CustomAgentTypesRepositoryTest {

    private fun type(
        id: String,
        name: String = "Agent $id",
        command: String = "run-$id",
    ): CustomAgentTypeDto = CustomAgentTypeDto(
        id = id,
        name = name,
        command = command,
        created_at = "2026-07-28T12:00:00Z",
        updated_at = "2026-07-28T12:00:00Z",
    )

    private val repo = CustomAgentTypesRepository(mockk<CentralApi>(), mockk<UserIdentityStore>())

    @Test
    fun seedComputerTypes_keepsTheSameAgentsList_andReplacesAnotherAgentsList() = runTest {
        repo.setComputerTypes(ComputerCustomTypes("agent-1", listOf(type("pc-1"))))

        // A second probe after the list loaded must not wipe it.
        repo.seedComputerTypes("agent-1")
        assertEquals(listOf("pc-1"), repo.observeTypes().value.map { it.id })

        // Another computer must never show agent-1's list.
        repo.seedComputerTypes("agent-2")
        assertEquals(ComputerCustomTypes("agent-2", emptyList()), repo.observeComputerTypes().value)
        assertTrue(repo.observeTypes().value.isEmpty())
    }


    @Test
    fun aComputerWithoutItsOwnList_hasNoTypes_andOnlyItsOwnProbeDropsAList() = runTest {
        assertTrue(repo.observeTypes().value.isEmpty())
        repo.setComputerTypes(ComputerCustomTypes("agent-1", listOf(type("pc-1"))))

        // A probe of another agent must not clear the list of agent-1.
        repo.dropComputerTypes("agent-2")
        assertEquals(ComputerCustomTypes("agent-1", listOf(type("pc-1"))), repo.observeComputerTypes().value)
        assertEquals(listOf("pc-1"), repo.observeTypes().value.map { it.id })

        // agent-1 lost the capability (rollback): no other list takes its place.
        repo.dropComputerTypes("agent-1")
        assertNull(repo.observeComputerTypes().value)
        assertTrue(repo.observeTypes().value.isEmpty())
    }

    @Test
    fun clear_dropsTheListOfTheComputer() = runTest {
        repo.setComputerTypes(ComputerCustomTypes("agent-1", listOf(type("pc-1"))))

        repo.clear()

        assertNull(repo.observeComputerTypes().value)
        assertTrue(repo.observeTypes().value.isEmpty())
    }
}
