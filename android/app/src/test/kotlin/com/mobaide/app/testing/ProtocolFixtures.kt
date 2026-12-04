package com.mobaide.app.testing

import java.io.File
import java.math.BigDecimal
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull

/**
 * The root is found by walking up from the Gradle test working directory rather
 * than by a fixed `../../` — the working directory differs between a Gradle run
 * from the repo root, a run from `android/`, and an IDE run configuration.
 */
object ProtocolFixtures {

    val json: Json = Json { ignoreUnknownKeys = true }

    val root: File by lazy {
        var candidate: File? = File(System.getProperty("user.dir") ?: ".").absoluteFile
        while (candidate != null) {
            val fixtures = File(candidate, "tests/protocol_fixtures")
            if (fixtures.isDirectory) return@lazy fixtures
            candidate = candidate.parentFile
        }
        error(
            "tests/protocol_fixtures not found above ${System.getProperty("user.dir")} — " +
                "the golden fixtures live at the repo root",
        )
    }

    /** Read a fixture by its `/`-separated path relative to `tests/protocol_fixtures/`. */
    inline fun <reified T> load(relativePath: String): T {
        val file = File(root, relativePath)
        check(file.isFile) { "fixture not found: $relativePath" }
        return json.decodeFromString<T>(file.readText())
    }

    /** Every `.json` under the root, as sorted `/`-separated relative paths. */
    fun listAll(): List<String> =
        root.walkTopDown()
            .filter { it.isFile && it.extension == "json" }
            .map { it.relativeTo(root).invariantSeparatorsPath }
            .sorted()
            .toList()
}

/** A fixture file of the `dto/` tree: the wire shapes of one type. */
@Serializable
data class DtoFixtureFile(val type: String, val cases: List<DtoFixtureCase>)

/** [decoded_canonical] is the expected re-encoding after a decode; it defaults to [wire]. */
@Serializable
data class DtoFixtureCase(
    val name: String,
    val wire: JsonElement,
    val decoded_canonical: JsonElement? = null,
)

/**
 * A JSON tree as plain values that compare by meaning: numbers by value, so
 * `1.7518E9` equals `1751800000`, objects without regard to key order, and
 * a null object member as an absent one.
 */
fun JsonElement.toComparableTree(): Any? = when (this) {
    is JsonNull -> null
    is JsonObject ->
        entries.filterNot { it.value is JsonNull }
            .associate { (key, value) -> key to value.toComparableTree() }
            .toSortedMap()
    is JsonArray -> map { it.toComparableTree() }
    is JsonPrimitive ->
        if (isString) content else booleanOrNull ?: BigDecimal(content).stripTrailingZeros()
}

/** Lowercase hex, matching the `*_hex` convention every fixture file uses. */
fun ByteArray.toFixtureHex(): String = joinToString("") { "%02x".format(it.toInt() and 0xFF) }
