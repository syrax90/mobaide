package com.mobaide.app.data.network

import com.mobaide.app.data.network.dto.PreviewLaunchRequest
import com.mobaide.app.data.network.dto.previewCapability
import io.mockk.every
import io.mockk.mockk
import io.mockk.slot
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.Json
import okhttp3.Call
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import okio.Buffer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test

/**
 * [PreviewRelayApi]: the relay's own routes (PROTOCOL.md "Dev-server
 * preview", "Relay routes"), on the relay URL and not under `/proxy/`. Same
 * mocked [OkHttpClient] / [Call] arrangement as `RestApiTest`.
 */
class PreviewRelayApiTest {

    private val jsonType = "application/json".toMediaType()
    private val requests = ArrayList<Request>()
    private var answer: (Request) -> Response = { respond(it, 200, "{}") }

    private val client = mockk<OkHttpClient>().also { client ->
        val captured = slot<Request>()
        val call = mockk<Call>()
        every { client.newCall(capture(captured)) } answers {
            requests += captured.captured
            call
        }
        every { call.execute() } answers { answer(captured.captured) }
    }

    private val api = PreviewRelayApi(client) { "https://relay.example.com/" }

    private fun respond(request: Request, code: Int, body: String): Response = Response.Builder()
        .request(request)
        .protocol(Protocol.HTTP_1_1)
        .code(code)
        .message(if (code in 200..299) "OK" else "ERR")
        .body(body.toResponseBody(jsonType))
        .build()

    /** The launch body, read strictly: `path` is its only key. */
    private fun launchPath(request: Request): String? {
        val buffer = Buffer()
        request.body!!.writeTo(buffer)
        return Json.decodeFromString(PreviewLaunchRequest.serializer(), buffer.readUtf8()).path
    }

    @Test
    fun routes_areTheRelaysOwn() = runTest {
        answer = { request ->
            if (request.url.encodedPath == "/api/version") {
                respond(
                    request,
                    200,
                    """{"name":"central_server","server_version":"1.4.0","protocol_versions":[8],""" +
                        """"min_client_version":6,"capabilities":{"preview":true}}""",
                )
            } else {
                respond(request, 200, """{"url":"$LAUNCH_URL","expires_in":60}""")
            }
        }

        assertTrue(api.getVersion().previewCapability())
        assertEquals(LAUNCH_URL, api.launch(AGENT, GRANT, "/path?x=1").url)
        api.launch(AGENT, GRANT, null)

        assertEquals(
            listOf(
                "GET https://relay.example.com/api/version",
                "POST https://relay.example.com/api/preview/agents/$AGENT/grants/$GRANT/launch",
                "POST https://relay.example.com/api/preview/agents/$AGENT/grants/$GRANT/launch",
            ),
            requests.map { "${it.method} ${it.url}" },
        )
        assertEquals("/path?x=1", launchPath(requests[1]))
        assertNull(launchPath(requests[2]))
    }

    @Test
    fun launchRefusal_keepsTheStatusAndTheBodyThatHoldsItsCode() = runTest {
        val refusal = """{"detail":{"code":"grant_not_found","message":"No such grant."}}"""
        answer = { respond(it, 404, refusal) }

        try {
            api.launch(AGENT, GRANT, null)
            fail("a refusal must reach the caller")
        } catch (e: ApiException) {
            assertEquals(404, e.code)
            assertEquals(refusal, e.errorBody)
        }
    }

    private companion object {
        const val AGENT = "a1b2c3d4e5f6"
        const val GRANT = "Q2xhdWRlX3ByZXZpZXctZ3JhbnQ"
        const val LAUNCH_URL = "https://k3j2h4g5f6d7s8a9q2w3e4r5t6.preview.example/__mobaide/launch?code=c"
    }
}
