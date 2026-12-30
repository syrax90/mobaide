package com.mobaide.app.ui.preview

import okhttp3.HttpUrl.Companion.toHttpUrlOrNull

/** A link in chat output that points at a dev server on the user's computer. */
data class PreviewLink(
    val port: Int,
    /** Path and query in origin form, or null for `/`. */
    val path: String?,
)

/**
 * Which links point at a dev server on the user's computer. Web
 * `previewLink.ts` and iOS `PreviewLinks` hold the same rule.
 */
object PreviewLinks {
    /** The ports a preview can open (the agent refuses the others). */
    const val PORT_MIN = 1024
    const val PORT_MAX = 65535

    private val loopbackHosts = setOf("localhost", "127.0.0.1", "::1", "0.0.0.0")

    /** Longest `path` the relay's launch route takes. */
    private const val MAX_PATH_LENGTH = 2048

    private val digits = Regex("^\\d{1,5}$")

    fun isPreviewPort(port: Int): Boolean = port in PORT_MIN..PORT_MAX

    /**
     * The port in what the user typed, or null when it is not a whole number
     * from 1024 to 65535. Checked before any call, so the agent never sees it.
     */
    fun parsePort(text: String): Int? {
        val trimmed = text.trim()
        if (!digits.matches(trimmed)) return null
        return trimmed.toInt().takeIf(::isPreviewPort)
    }

    /**
     * `http://localhost:<port>`, `http://127.0.0.1:<port>`, `http://[::1]:<port>`
     * or `http://0.0.0.0:<port>` with a port from 1024 to 65535; null for any
     * other link. A path the launch route would refuse opens the preview at `/`.
     * OkHttp parses like a browser (a backslash is a slash, other unsafe
     * characters are percent-encoded), so the path matches web's.
     */
    fun match(url: String): PreviewLink? {
        val parsed = url.trim().toHttpUrlOrNull() ?: return null
        if (parsed.scheme != "http" || parsed.host !in loopbackHosts) return null
        if (parsed.username.isNotEmpty() || parsed.password.isNotEmpty()) return null
        // A link without a port gets 80, which is out of range.
        val port = parsed.port.takeIf(::isPreviewPort) ?: return null
        val path = parsed.encodedPath + (parsed.encodedQuery?.let { "?$it" } ?: "")
        return PreviewLink(port, path.takeUnless { it == "/" || !isOriginFormPath(it) })
    }

    /** The relay's rule for `path`: one leading `/`, printable ASCII, no space, `#` or a backslash. */
    private fun isOriginFormPath(path: String): Boolean {
        if (!path.startsWith("/") || path.startsWith("//") || path.length > MAX_PATH_LENGTH) return false
        return path.all { it.code in 0x21..0x7e && it != '#' && it != '\\' }
    }
}
