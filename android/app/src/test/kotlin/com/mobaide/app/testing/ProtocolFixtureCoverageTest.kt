package com.mobaide.app.testing

import com.mobaide.app.data.network.dto.DtoFixtureRegistry
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The gate over `tests/protocol_fixtures/`: a new fixture file fails here
 * until an Android test reads it or [ProtocolFixtureCoverage] defers it.
 */
class ProtocolFixtureCoverageTest {

    private val onDisk = ProtocolFixtures.listAll()

    @Test
    fun everyFixtureFile_isCoveredOrDeferredExactlyOnce() {
        assertTrue("no fixture files found", onDisk.isNotEmpty())
        val claims = onDisk.associateWith { ProtocolFixtureCoverage.claimsOn(it) }

        assertEquals(
            "fixture files that no Android test reads: register each in DtoFixtureRegistry, " +
                "or add it to ProtocolFixtureCoverage as covered or deferred",
            emptyList<String>(),
            claims.filterValues { it.isEmpty() }.keys.toList(),
        )
        assertEquals(
            "fixture files classified more than once",
            emptyMap<String, List<String>>(),
            claims.filterValues { it.size > 1 },
        )
    }

    @Test
    fun everyClassification_namesAFixtureOnDisk() {
        val classifiedFiles =
            ProtocolFixtureCoverage.covered.keys.filterNot { it.endsWith("/") } + ProtocolFixtureCoverage.deferred.keys
        val dtoTypesOnDisk =
            onDisk.filter { it.startsWith("dto/") }.map { it.substringAfterLast('/').removeSuffix(".json") }.toSet()

        assertEquals("classified fixtures that are gone", emptyList<String>(), classifiedFiles.filterNot { it in onDisk })
        assertEquals(
            "registered DTO types without a fixture file",
            emptySet<String>(),
            DtoFixtureRegistry.types - dtoTypesOnDisk,
        )
        assertEquals(
            "deferred fixtures without a reason",
            emptyList<String>(),
            ProtocolFixtureCoverage.deferred.filterValues { it.isBlank() }.keys.toList(),
        )
    }
}
