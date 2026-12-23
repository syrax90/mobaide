package com.mobaide.app.ui.preview

import com.mobaide.app.data.network.ApiException
import com.mobaide.app.data.repository.extractDetail
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonPrimitive

/** Web `previewText.ts` and iOS `PreviewCopy` hold the same text. */
object PreviewCopy {
    const val MENU = "Preview…"
    const val TITLE = "Preview"
    const val DETECTED = "Detected in this session"
    const val NO_CANDIDATES = "No dev server found in this session yet."
    const val OPEN_PREVIEWS = "Open previews"
    const val NO_GRANTS = "No previews are open."
    const val ANOTHER_PORT = "Another port…"
    const val PORT_LABEL = "Port"
    const val OPEN = "Open"
    const val STOP = "Stop"
    const val CLOSE = "Close"
    const val NOTE =
        "Preview pages pass the Mobaide relay without end-to-end encryption. Only your account can open them."
    const val OUTDATED = "Update Mobaide on the computer to use previews."
    const val STRICT = "Previews are off while this computer is in strict mode."
    const val OFF = "Previews are turned off for this computer."
    const val OFF_ACTION = "Agent settings"
    const val RELAY_UNSUPPORTED = "This server does not offer previews."
    const val CHECKING = "Checking previews…"
    const val UNREACHABLE = "Couldn’t reach the computer. Is it online?"
    const val RETRY = "Try again"
    const val PORT_OUT_OF_RANGE = "Enter a port from 1024 to 65535."
    const val OPENING = "Opening…"
    const val LINK_TITLE = "Open this link?"
    const val OPEN_PREVIEW = "Open preview"
    const val OPEN_LINK = "Open link"
    const val CANCEL = "Cancel"
    const val ALLOW_LABEL = "Allow previews"
    const val SETTING_TITLE = "Previews"

    fun linkHint(port: Int) =
        "It points at port $port on the computer. Open preview shows that page through Mobaide; " +
            "Open link opens it on this device."

    fun allowHint(agentName: String) =
        "Lets you open a dev server that runs on $agentName in a browser tab. Each preview still needs " +
            "your tap for its port. Turning this off closes every preview."

    fun allowSaveFailed(agentName: String) = "Couldn’t save this setting on $agentName. Try again."

    const val SECURE_FIRST_TITLE = "Secure this device first"
    const val SECURE_FIRST =
        "This computer already has a device with end-to-end encryption, so it opens previews only from " +
            "encrypted devices. This device is not encrypted yet. Secure it once, then open the preview again."
    const val SECURED = "This device is encrypted now. Open the preview again."
    const val SECURE_FIRST_SETTING =
        "This computer already has a device with end-to-end encryption, so only encrypted devices can " +
            "change this setting. Choose “Secure this computer” on this screen, then try again."

    /** One short text for each refusal of the agent and the relay; the server's own message otherwise. */
    fun errorText(error: Throwable, port: Int?): String {
        val detail = detailOf(error)
        return when (codeOf(detail)) {
            "no_listener" -> if (port == null) "Nothing listens on that port." else "Nothing listens on port $port."
            "port_is_agent" -> "That port belongs to the Mobaide agent itself."
            "port_out_of_range" -> PORT_OUT_OF_RANGE
            "too_many_grants" -> "8 previews are open on this computer. Stop one first."
            "secure_channel_required" -> SECURE_FIRST
            "grant_not_found" -> "That preview closed. Open it again."
            "agent_offline" -> "The computer is offline."
            "preview_disabled" -> "Previews are off on this server."
            "rate_limited" -> "Too many previews opened in the last minute. Try again shortly."
            "budget_exceeded" -> "Today’s preview data is used up. Try again tomorrow."
            "strict_mode" -> STRICT
            "previews_off" -> OFF
            "relay_unsupported" -> RELAY_UNSUPPORTED
            else -> (detail as? JsonObject)?.get("message")?.jsonPrimitive?.contentOrNull
                ?: (detail as? String)?.takeIf { it.isNotBlank() }
                ?: "Couldn’t open the preview. Try again."
        }
    }

    /** True when [error] is the agent's `secure_channel_required` refusal. */
    fun isSecureChannelRequired(error: Throwable): Boolean =
        codeOf(detailOf(error)) == "secure_channel_required"

    private fun detailOf(error: Throwable): Any? = (error as? ApiException)?.let { extractDetail(it.errorBody) }

    /** The `code` of a `{"detail": {"code", "message"}}` refusal, or a bare code as the detail. */
    private fun codeOf(detail: Any?): String? = when (detail) {
        is JsonObject -> detail["code"]?.jsonPrimitive?.contentOrNull
        is String -> detail.takeIf { codePattern.matches(it) }
        else -> null
    }

    private val codePattern = Regex("^[a-z_]+$")
}
