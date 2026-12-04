package com.mobaide.app.data.network.dto

import com.mobaide.app.testing.DtoFixtureCase
import com.mobaide.app.testing.DtoFixtureFile
import com.mobaide.app.testing.ProtocolFixtureCoverage
import com.mobaide.app.testing.ProtocolFixtures
import com.mobaide.app.testing.toComparableTree
import kotlinx.serialization.KSerializer
import kotlinx.serialization.SerializationException
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import org.junit.runner.RunWith
import org.junit.runners.Parameterized

/**
 * The Android arm of every golden file in `tests/protocol_fixtures/dto/`: each
 * case decodes from `wire` with the production decoder configuration and
 * re-encodes to `decoded_canonical` (or to `wire` when the case has none).
 */
@RunWith(Parameterized::class)
class DtoFixtureRoundTripTest(private val path: String) {

    companion object {
        @JvmStatic
        @Parameterized.Parameters(name = "{0}")
        fun fixtureFiles(): List<String> =
            ProtocolFixtures.listAll()
                .filter { it.startsWith("dto/") && it !in ProtocolFixtureCoverage.deferred }

        private val encodersWritingDefaults = mutableMapOf<Json, Json>()
    }

    @Test
    fun everyCase_decodesAndReEncodesToTheCanonicalForm() {
        val file: DtoFixtureFile = ProtocolFixtures.load(path)
        assertEquals("$path must be named after its type", "${file.type}.json", path.substringAfterLast('/'))
        assertTrue("$path has no cases", file.cases.isNotEmpty())
        val entry = DtoFixtureRegistry.entry(file.type)
            ?: return fail(
                "$path: no Android class is registered for ${file.type}; add it to " +
                    "DtoFixtureRegistry or defer it in ProtocolFixtureCoverage",
            )

        val mismatches = file.cases.flatMap { case ->
            entry.decoders.mapNotNull { decoder -> mismatch(entry.serializer, decoder, case) }
        }

        assertTrue(mismatches.joinToString("\n", prefix = "${file.type}:\n"), mismatches.isEmpty())
    }

    private fun <T> mismatch(serializer: KSerializer<T>, decoder: Json, case: DtoFixtureCase): String? {
        val canonical = case.decoded_canonical ?: case.wire
        val actual = try {
            val decoded = decoder.decodeFromString(serializer, case.wire.toString())
            // The app's encoder sends some explicit nulls and omits every default;
            // the canonical form does neither. So a null counts as absent, and a
            // default is compared only where the canonical form states it.
            val withDefaults = writingDefaults(decoder).encodeToJsonElement(serializer, decoded)
            val asSent = decoder.encodeToJsonElement(serializer, decoded)
            withDefaults.keepingDefaultsStatedIn(canonical, asSent)
        } catch (e: SerializationException) {
            return "  ${case.name}: ${e.message?.lineSequence()?.first()}"
        }
        val expectedTree = canonical.toComparableTree()
        val actualTree = actual.toComparableTree()
        return if (actualTree == expectedTree) {
            null
        } else {
            "  ${case.name}:\n    expected: $expectedTree\n    actual:   $actualTree"
        }
    }

    private fun writingDefaults(decoder: Json): Json =
        encodersWritingDefaults.getOrPut(decoder) { Json(from = decoder) { encodeDefaults = true } }

    private fun JsonElement.keepingDefaultsStatedIn(canonical: JsonElement?, asSent: JsonElement?): JsonElement =
        when (this) {
            is JsonObject -> {
                val stated = canonical as? JsonObject
                val sent = asSent as? JsonObject
                JsonObject(
                    filterKeys { sent?.containsKey(it) == true || stated?.containsKey(it) == true }
                        .mapValues { (key, value) -> value.keepingDefaultsStatedIn(stated?.get(key), sent?.get(key)) },
                )
            }
            is JsonArray -> JsonArray(
                mapIndexed { index, item ->
                    item.keepingDefaultsStatedIn(
                        (canonical as? JsonArray)?.getOrNull(index),
                        (asSent as? JsonArray)?.getOrNull(index),
                    )
                },
            )
            else -> this
        }
}
