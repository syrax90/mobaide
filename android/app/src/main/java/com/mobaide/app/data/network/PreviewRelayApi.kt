package com.mobaide.app.data.network

import com.mobaide.app.data.network.dto.PreviewLaunchRequest
import com.mobaide.app.data.network.dto.PreviewLaunchResponse
import com.mobaide.app.data.network.dto.VersionInfoResponse
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody

/**
 * The relay's own preview routes. [client] is the agent-scoped client, so the launch
 * call carries the agent's mobile token; the path is outside `/proxy/`, so the
 * secure channel interceptor lets it pass to the relay.
 */
class PreviewRelayApi(
    private val client: OkHttpClient,
    private val relayUrl: () -> String?,
) {
    private val json = Json { ignoreUnknownKeys = true }
    private val jsonMediaType = "application/json".toMediaType()

    private fun base(): String = relayUrl()?.trimEnd('/') ?: throw IllegalStateException("Relay URL not configured")

    /** The relay's `GET /api/version`: `capabilities.preview` says whether it offers previews. */
    suspend fun getVersion(): VersionInfoResponse =
        execute(Request.Builder().url("${base()}/api/version").get().build())

    /** A one-time launch link for this device; the relay waits up to 5 s for a grant made just now. */
    suspend fun launch(agentId: String, grantId: String, path: String?): PreviewLaunchResponse {
        val url = base().toHttpUrl().newBuilder()
            .addPathSegments("api/preview/agents")
            .addPathSegment(agentId)
            .addPathSegment("grants")
            .addPathSegment(grantId)
            .addPathSegment("launch")
            .build()
        val body = json.encodeToString(PreviewLaunchRequest(path)).toRequestBody(jsonMediaType)
        return execute(Request.Builder().url(url).post(body).build())
    }

    private suspend inline fun <reified T> execute(request: Request): T = withContext(Dispatchers.IO) {
        client.newCall(request).execute().use { response ->
            val text = response.body?.string().orEmpty()
            if (!response.isSuccessful) throw ApiException(response.code, text)
            json.decodeFromString<T>(text)
        }
    }
}
