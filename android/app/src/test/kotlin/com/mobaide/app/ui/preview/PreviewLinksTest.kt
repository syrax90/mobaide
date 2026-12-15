package com.mobaide.app.ui.preview

import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * [PreviewLinks]: which chat links open a preview, and which typed ports the
 * sheet sends to the agent. Web `previewLink.ts` and iOS `PreviewLinks`
 * hold the same rule.
 */
class PreviewLinksTest {

    @Test
    fun match_takesOnlyAnHttpLinkToALoopbackHostAndAPreviewPort() {
        val cases: List<Pair<String, PreviewLink?>> = listOf(
            "http://localhost:5173/path?x=1" to PreviewLink(5173, "/path?x=1"),
            "HTTP://LOCALHOST:5173/a" to PreviewLink(5173, "/a"),
            "http://127.0.0.1:3000/app" to PreviewLink(3000, "/app"),
            "http://[::1]:8080/" to PreviewLink(8080, null),
            "http://0.0.0.0:1024" to PreviewLink(1024, null),
            "http://localhost:65535/" to PreviewLink(65535, null),
            "http://localhost:5173" to PreviewLink(5173, null),
            "http://localhost:5173/" to PreviewLink(5173, null),
            // A path the relay's launch route refuses still opens the preview, at `/`.
            "http://localhost:5173/a\\b" to PreviewLink(5173, "/a/b"),
            "http://localhost:5173//evil.example/x" to PreviewLink(5173, null),
            "http://localhost:5173/" + "a".repeat(2048) to PreviewLink(5173, null),
            "https://localhost:5173/" to null,
            "http://example.com:5173/" to null,
            "http://192.168.1.2:5173/" to null,
            "http://localhost.evil.com:5173/" to null,
            "http://localhost/" to null,
            "http://localhost:80/" to null,
            "http://localhost:1023/" to null,
            "http://localhost:65536/" to null,
            "http://user@localhost:5173/" to null,
        )

        val wrong = cases.filter { (url, expected) -> PreviewLinks.match(url) != expected }
            .map { (url, expected) -> "$url -> ${PreviewLinks.match(url)}, expected $expected" }
        assertEquals(emptyList<String>(), wrong)
    }

    @Test
    fun parsePort_takesOnlyAWholeNumberFrom1024To65535() {
        val cases: List<Pair<String, Int?>> = listOf(
            "5173" to 5173,
            " 5173 " to 5173,
            "1024" to 1024,
            "65535" to 65535,
            "1023" to null,
            "65536" to null,
            "0" to null,
            "" to null,
            "abc" to null,
            "51 73" to null,
            "+5173" to null,
            "-1" to null,
            "5173.0" to null,
        )

        val wrong = cases.filter { (text, expected) -> PreviewLinks.parsePort(text) != expected }
            .map { (text, expected) -> "'$text' -> ${PreviewLinks.parsePort(text)}, expected $expected" }
        assertEquals(emptyList<String>(), wrong)
    }
}
