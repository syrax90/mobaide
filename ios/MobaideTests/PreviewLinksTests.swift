import XCTest
@testable import Mobaide

/// `PreviewLinks`: which chat links open a dev-server preview, and which
/// typed ports reach the agent. Web `previewLink.ts` and Android
/// `PreviewLinks` hold the same rule.
final class PreviewLinksTests: XCTestCase {
    func testMatchTakesOnlyHttpLoopbackLinksWithAPortTheAgentAccepts() throws {
        let longest = "/" + String(repeating: "a", count: 2047)
        let tooLong = "/" + String(repeating: "a", count: 2048)
        let cases: [(link: String, expected: PreviewLink?)] = [
            ("http://localhost:5173/path?x=1", PreviewLink(port: 5173, path: "/path?x=1")),
            ("HTTP://LocalHost:5173/a", PreviewLink(port: 5173, path: "/a")),
            ("http://127.0.0.1:3000", PreviewLink(port: 3000, path: nil)),
            ("http://[::1]:8080/", PreviewLink(port: 8080, path: nil)),
            ("http://0.0.0.0:1024/x", PreviewLink(port: 1024, path: "/x")),
            ("http://localhost:65535/", PreviewLink(port: 65535, path: nil)),
            ("http://localhost:5173", PreviewLink(port: 5173, path: nil)),
            ("http://localhost:5173/", PreviewLink(port: 5173, path: nil)),
            ("http://localhost:5173/a#section", PreviewLink(port: 5173, path: "/a")),
            ("http://localhost:5173//evil.com/x", PreviewLink(port: 5173, path: nil)),
            ("http://localhost:5173\(longest)", PreviewLink(port: 5173, path: longest)),
            ("http://localhost:5173\(tooLong)", PreviewLink(port: 5173, path: nil)),
            ("https://localhost:5173/", nil),
            ("http://example.com:5173/", nil),
            ("http://192.168.1.2:5173/", nil),
            ("http://localhost.evil.com:5173/", nil),
            ("http://localhost/", nil),
            ("http://localhost:80/", nil),
            ("http://localhost:1023/", nil),
            ("http://localhost:65536/", nil),
            ("http://user@localhost:5173/", nil),
        ]
        for (link, expected) in cases {
            let url = try XCTUnwrap(URL(string: link), link)
            XCTAssertEqual(PreviewLinks.match(url), expected, String(link.prefix(80)))
        }
    }

    func testParsePortTakesOnlyAWholeNumberFrom1024To65535() {
        let cases: [(text: String, expected: Int?)] = [
            ("5173", 5173),
            (" 5173 ", 5173),
            ("1024", 1024),
            ("65535", 65535),
            ("1023", nil),
            ("65536", nil),
            ("0", nil),
            ("", nil),
            ("abc", nil),
            ("51 73", nil),
            ("+5173", nil),
            ("-1", nil),
            ("5173.0", nil),
        ]
        for (text, expected) in cases {
            XCTAssertEqual(PreviewLinks.parsePort(text), expected, "\"\(text)\"")
        }
    }
}
