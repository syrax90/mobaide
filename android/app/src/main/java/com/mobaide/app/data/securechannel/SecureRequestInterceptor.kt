package com.mobaide.app.data.securechannel

import java.io.IOException
import java.io.InterruptedIOException
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.async
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import okhttp3.HttpUrl
import okhttp3.Interceptor
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import okio.Buffer

/**
 * An agent API call on the relay's proxy route: `{relay}/proxy/{agent_id}/api/…`.
 * [from] gives null for a URL that is no agent route, and [Malformed] for one
 * that has the `proxy` segment but not exactly this shape: that one is never
 * sent anywhere.
 */
internal sealed interface AgentRoute {
    class Call(
        val agentId: String,
        val path: String,
        val query: Map<String, String>,
        val relayPrefix: List<String>,
    ) : AgentRoute

    data object Malformed : AgentRoute

    companion object {
        fun from(url: HttpUrl): AgentRoute? {
            val segments = url.pathSegments
            val proxy = segments.indexOf("proxy")
            if (proxy < 0) return null
            if (segments.size < proxy + 4 || segments[proxy + 2] != "api") return Malformed
            val agentId = segments[proxy + 1]
            if (!isValidAgentId(agentId)) return Malformed
            // A decoded part with a "/" would change the shape of the path that the agent reads.
            val parts = segments.drop(proxy + 3)
            if (parts.any { part -> part.any { it == '/' || it.isISOControl() } }) return Malformed
            return Call(
                agentId = agentId,
                // The decoded path and the decoded query, as the proxy route hands them to the agent.
                path = "/" + segments.drop(proxy + 2).joinToString("/"),
                query = url.queryParameterNames.associateWith { url.queryParameterValues(it).lastOrNull().orEmpty() },
                relayPrefix = segments.take(proxy),
            )
        }
    }
}

/**
 * Answers the agent API calls of a pinned agent from its request channel, so
 * that none of them reaches the relay's HTTP proxy route. For an agent with no
 * pin it watches the plaintext call for strict mode: after a `403`
 * `secure_channel_required` it sends at most one plaintext call to that agent
 * in 30 seconds, and answers the others with a `403` itself. Both `403`s
 * carry a text for the user in place of the code. It sits after the
 * interceptor that adds the agent token: the token of the call opens the
 * request channel, and a 401 from here makes that interceptor refresh the
 * token and call again.
 *
 * A call goes on as it is only when no account on this device has a pinned
 * key for the agent. In every other case that is not "secure" (the keys cannot
 * be read, no valid account, a route that does not parse, a pin of another
 * account) no call goes on: the answer is 503.
 */
class SecureRequestInterceptor(
    private val dialer: SecureDialer,
    private val channels: SecureRequestChannels,
    private val strictMode: StrictModeGate? = null,
) : Interceptor {

    override fun intercept(chain: Interceptor.Chain): Response {
        val request = chain.request()
        if (request.header("Upgrade") != null) return chain.proceed(request)
        val call = when (val route = AgentRoute.from(request.url)) {
            null -> return chain.proceed(request)
            AgentRoute.Malformed -> return answer(request, SecureResponse.detail(503, BAD_ROUTE_DETAIL))
            is AgentRoute.Call -> route
        }
        awaitStrictModeHints(chain, call.agentId)
        val params = try {
            dialer.paramsFor(call.agentId, Purpose.REQUESTS)
        } catch (e: SecureChannelBlockedException) {
            return answer(request, SecureResponse.detail(503, blockDetail(e.reason)))
        } ?: return plaintext(chain, call.agentId)

        val token = request.header("Authorization")?.removePrefix("Bearer ")?.takeIf { it.isNotBlank() }
            ?: return answer(request, SecureResponse.detail(401, "Session expired"))
        val url = request.url.newBuilder()
            .encodedPath("/")
            .query(null)
            .apply { call.relayPrefix.forEach(::addPathSegment) }
            .addPathSegments("relay/ws/secure")
            .addPathSegment(call.agentId)
            .addPathSegment(Purpose.REQUESTS.routeName)
            .addQueryParameter("token", token)
            .build()
            .toString()
        val secureRequest = SecureRequest(request.method, call.path, call.query, jsonBody(request))

        val response = runBlocking {
            val work = async {
                try {
                    channels.execute(call.agentId, url, params, secureRequest)
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    SecureResponse.detail(503, "Agent is offline")
                }
            }
            // A blocked interceptor does not see Call.cancel(), so look for it.
            val watcher = launch {
                while (isActive) {
                    delay(CANCEL_POLL_MS)
                    if (chain.call().isCanceled()) work.cancel()
                }
            }
            try {
                work.await()
            } catch (e: CancellationException) {
                null
            } finally {
                watcher.cancel()
            }
        } ?: throw IOException("Canceled")
        return answer(request, explained(secureRequest, response))
    }

    // The pins are read after this wait: a pin can come meanwhile.
    private fun awaitStrictModeHints(chain: Interceptor.Chain, agentId: String) {
        val gate = strictMode ?: return
        while (true) {
            val wait = gate.strictHintWaitMs(agentId)
            if (wait <= 0L) return
            if (chain.call().isCanceled()) throw IOException("Canceled")
            try {
                Thread.sleep(minOf(wait, CANCEL_POLL_MS))
            } catch (e: InterruptedException) {
                throw InterruptedIOException("Canceled")
            }
        }
    }

    private fun plaintext(chain: Interceptor.Chain, agentId: String): Response {
        val gate = strictMode ?: return chain.proceed(chain.request())
        if (gate.claimPlaintextTry(agentId) > 0) {
            return answer(chain.request(), SecureResponse.detail(403, STRICT_MODE_DETAIL))
        }
        val response = chain.proceed(chain.request())
        if (response.code == 403 && isSecureChannelRequired(response)) {
            gate.secureChannelRequired(agentId)
            response.close()
            return answer(chain.request(), SecureResponse.detail(403, STRICT_MODE_DETAIL))
        }
        if (response.isSuccessful) gate.plaintextServed(agentId)
        return response
    }

    private fun isSecureChannelRequired(response: Response): Boolean = try {
        val body = Json.parseToJsonElement(response.peekBody(MAX_DETAIL_BYTES).string())
        ((body as? JsonObject)?.get("detail") as? JsonPrimitive)?.content == StrictModeGate.SECURE_CHANNEL_REQUIRED
    } catch (e: Exception) {
        false
    }

    /**
     * An agent that is older than custom agent types on the agent cannot find
     * the launch command on the request channel, because the relay cannot add
     * it there, and answers that session create with 400 and
     * [RELAY_ONLY_CUSTOM_TYPE_DETAIL]. The caller gets one clear reason for
     * exactly this answer, also before the version probe has told which kind
     * of agent this is.
     */
    private fun explained(request: SecureRequest, response: SecureResponse): SecureResponse {
        if (response.status != 400 || request.method != "POST" || request.path != "/api/sessions") return response
        val detail = ((response.body as? JsonObject)?.get("detail") as? JsonPrimitive)?.takeIf { it.isString }?.content
        return if (detail == RELAY_ONLY_CUSTOM_TYPE_DETAIL) SecureResponse.detail(400, CUSTOM_TYPE_DETAIL) else response
    }

    private fun jsonBody(request: Request): JsonElement? {
        val body = request.body ?: return null
        val text = Buffer().also(body::writeTo).readUtf8()
        if (text.isEmpty()) return null
        return try {
            Json.parseToJsonElement(text)
        } catch (e: Exception) {
            null
        }
    }

    private fun answer(request: Request, response: SecureResponse): Response {
        val text = when {
            response.status == 204 -> ""
            else -> (response.body ?: JsonNull).toString()
        }
        return Response.Builder()
            .request(request)
            .protocol(Protocol.HTTP_1_1)
            .code(response.status)
            .message(if (response.status in 200..299) "OK" else "Error")
            .body(text.toResponseBody(JSON_MEDIA_TYPE))
            .build()
    }

    companion object {
        const val KEYS_UNREADABLE_DETAIL = "Cannot read the encryption keys on this device."
        const val OTHER_ACCOUNT_DETAIL = "This computer is secured by another account on this device."
        const val NO_ACCOUNT_DETAIL = "Sign in again to connect to this computer."
        const val BAD_ROUTE_DETAIL = "This request has no valid route to a computer."
        const val CUSTOM_TYPE_DETAIL = "Update Mobaide on this computer to start custom agent types."

        /** The `detail` of an agent from before custom agent types on the agent, for a custom kind. */
        const val RELAY_ONLY_CUSTOM_TYPE_DETAIL = "Custom agent types can only be launched through the relay"

        /** The text of a `403` `secure_channel_required`, and of a plaintext call held back after one. */
        const val STRICT_MODE_DETAIL = "This computer accepts only encrypted devices."

        fun blockDetail(reason: BlockReason): String = when (reason) {
            BlockReason.KeysUnreadable, BlockReason.NoDeviceKey -> KEYS_UNREADABLE_DETAIL
            BlockReason.OtherAccount -> OTHER_ACCOUNT_DETAIL
            BlockReason.NoAccount -> NO_ACCOUNT_DETAIL
            BlockReason.InvalidAgentId -> BAD_ROUTE_DETAIL
        }
        private const val CANCEL_POLL_MS = 100L
        private const val MAX_DETAIL_BYTES = 4096L
        private val JSON_MEDIA_TYPE = "application/json".toMediaType()
    }
}
