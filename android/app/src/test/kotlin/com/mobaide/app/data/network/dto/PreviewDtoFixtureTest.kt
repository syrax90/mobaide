package com.mobaide.app.data.network.dto

import com.mobaide.app.testing.ProtocolFixtures
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Test

/**
 * The preview capabilities of an agent's and a relay's `GET /api/version`,
 * and the one-time launch link that never reaches a log. The DTO round trips
 * are in [DtoFixtureRoundTripTest].
 */
class PreviewDtoFixtureTest {

    @Serializable
    private data class VersionCase(val name: String, val wire: VersionInfoResponse)

    @Serializable
    private data class VersionFixture(val cases: List<VersionCase>)

    private fun version(capabilities: JsonObject) = VersionInfoResponse(
        name = "mobaide-agent",
        server_version = "1.0.0",
        protocol_versions = listOf(8),
        min_client_version = 1,
        capabilities = capabilities,
    )

    @Test
    fun versionFixture_previewCapabilities() {
        val cases = ProtocolFixtures.load<VersionFixture>("dto/agent/VersionInfoResponse.json")
            .cases.associateBy { it.name }
        // case -> (previewCapability, previewsSettingCapability)
        val expected = mapOf(
            "preview_capability" to (true to true),
            "relay_preview_capability" to (true to false),
            "agent_settings_capability" to (false to true),
            "missing_capabilities_defaults_to_empty_object" to (false to false),
        )

        for ((name, capabilities) in expected) {
            val wire = cases.getValue(name).wire
            assertEquals(name, capabilities, wire.previewCapability() to wire.previewsSettingCapability())
        }
    }

    @Test
    fun previewCapabilities_areOnlyAnExplicitTrue() {
        fun settings(previews: JsonElement) = buildJsonObject { put("agent_settings", buildJsonObject { put("previews", previews) }) }
        val cases: List<Triple<String, JsonObject, Pair<Boolean, Boolean>>> = listOf(
            Triple("preview true", buildJsonObject { put("preview", true) }, true to false),
            Triple("preview false", buildJsonObject { put("preview", false) }, false to false),
            Triple("preview \"true\"", buildJsonObject { put("preview", "true") }, false to false),
            Triple("preview 1", buildJsonObject { put("preview", 1) }, false to false),
            Triple("preview object", buildJsonObject { put("preview", buildJsonObject { put("enabled", true) }) }, false to false),
            Triple("no capabilities", JsonObject(emptyMap()), false to false),
            Triple("previews switch true", settings(JsonPrimitive(true)), false to true),
            Triple("previews switch \"true\"", settings(JsonPrimitive("true")), false to false),
            Triple("previews switch false", settings(JsonPrimitive(false)), false to false),
        )

        for ((name, capabilities, expected) in cases) {
            val wire = version(capabilities)
            assertEquals(name, expected, wire.previewCapability() to wire.previewsSettingCapability())
        }
    }

    @Test
    fun launchResponse_neverPrintsItsOneTimeLink() {
        val response = PreviewLaunchResponse(
            url = "https://k3j2h4g5f6d7s8a9q2w3e4r5t6.preview.example/__mobaide/launch?code=one-time-secret",
            expires_in = 60,
        )

        assertFalse(response.toString().contains("one-time-secret"))
        assertFalse(response.toString().contains("preview.example"))
    }
}
