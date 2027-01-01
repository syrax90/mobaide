package com.mobaide.app.data.network

import com.mobaide.app.data.auth.TokenStore
import io.mockk.every
import io.mockk.mockk
import io.mockk.slot
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.Json
import okhttp3.Call
import okhttp3.Callback
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import okio.Buffer
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * The agent's preview routes on [RestApi] (PROTOCOL.md "Dev-server preview",
 * "Grants" and "The switch"). Same mocked [OkHttpClient] / [Call]
 * arrangement as `RestApiTest`; the list call `enqueue`s, the others
 * `execute`.
 */
class RestApiPreviewTest {

    private val jsonType = "application/json".toMediaType()
    private val requests = ArrayList<Request>()

    private fun answer(request: Request): Response {
        val (code, body) = when (request.method to request.url.encodedPath) {
            "GET" to "/api/previews" -> 200 to """{"enabled":true,"reason":null,"grants":[],"candidates":[]}"""
            "POST" to "/api/previews" -> 201 to GRANT_JSON
            "DELETE" to "/api/previews/g-1" -> 204 to ""
            "PUT" to "/api/agent/settings/previews" ->
                200 to """{"keep_awake":{"enabled":false,"state":"off"},"previews":{"allowed":false}}"""
            else -> 404 to """{"detail":"Not Found"}"""
        }
        return Response.Builder()
            .request(request)
            .protocol(Protocol.HTTP_1_1)
            .code(code)
            .message("OK")
            .body(body.toResponseBody(jsonType))
            .build()
    }

    private fun newApi(): RestApi {
        val client = mockk<OkHttpClient>()
        val tokenStore = mockk<TokenStore>()
        every { tokenStore.getEffectiveBaseUrl() } returns "https://api.example.com"
        val captured = slot<Request>()
        val call = mockk<Call>(relaxed = true)
        every { client.newCall(capture(captured)) } answers {
            requests += captured.captured
            call
        }
        every { call.execute() } answers { answer(captured.captured) }
        every { call.enqueue(any()) } answers { firstArg<Callback>().onResponse(call, answer(captured.captured)) }
        return RestApi(client, tokenStore)
    }

    private fun Request.jsonBody() = Buffer().also { body!!.writeTo(it) }.readUtf8().let(Json::parseToJsonElement)

    @Test
    fun previewRoutes_matchTheAgentContract() = runTest {
        val api = newApi()

        api.getPreviews("s-1")
        api.getPreviews(null)
        assertEquals("g-1", api.createPreview(5173, "s-1").id)
        api.deletePreview("g-1")
        assertEquals(false, api.setPreviewsAllowed(false).previews?.allowed)
        api.setPreviewsAllowed(true, acceptUnencrypted = true)

        assertEquals(
            listOf(
                "GET https://api.example.com/api/previews?session_id=s-1",
                "GET https://api.example.com/api/previews",
                "POST https://api.example.com/api/previews",
                "DELETE https://api.example.com/api/previews/g-1",
                "PUT https://api.example.com/api/agent/settings/previews",
                "PUT https://api.example.com/api/agent/settings/previews",
            ),
            requests.map { "${it.method} ${it.url}" },
        )
        assertEquals(Json.parseToJsonElement("""{"port":5173,"session_id":"s-1"}"""), requests[2].jsonBody())
        assertEquals(Json.parseToJsonElement("""{"allowed":false}"""), requests[4].jsonBody())
        assertEquals(Json.parseToJsonElement("""{"allowed":true,"accept_unencrypted":true}"""), requests[5].jsonBody())
    }

    private companion object {
        const val GRANT_JSON = """{"id":"g-1","port":5173,"session_id":"s-1","created_at":"2026-12-15T10:00:00Z",""" +
            """"last_used_at":null,"expires_at":"2026-12-15T12:00:00Z"}"""
    }
}
