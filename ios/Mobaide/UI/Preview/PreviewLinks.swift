import Foundation

/// A link in chat output that points at a dev server on the user's computer.
struct PreviewLink: Equatable, Sendable {
    let port: Int
    /// Path and query in origin form, or nil for `/`.
    let path: String?
}

/// Which links point at a dev server on the user's computer. Web
/// `previewLink.ts` and Android `PreviewLinks` hold the same rule.
enum PreviewLinks {
    /// The ports a preview can open (the agent refuses the others).
    static let portRange = 1024...65535

    private static let loopbackHosts: Set<String> = ["localhost", "127.0.0.1", "::1", "0.0.0.0"]

    /// Longest `path` the relay's launch route takes.
    private static let maxPathLength = 2048

    /// The port in what the user typed, or nil when it is not a whole number
    /// from 1024 to 65535. Checked before any call, so the agent never sees it.
    static func parsePort(_ text: String) -> Int? {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard (1...5).contains(trimmed.count), trimmed.allSatisfy({ $0.isASCII && $0.isNumber }),
              let port = Int(trimmed), portRange.contains(port) else { return nil }
        return port
    }

    /// `http://localhost:<port>`, `http://127.0.0.1:<port>`, `http://[::1]:<port>`
    /// or `http://0.0.0.0:<port>` with a port from 1024 to 65535; nil for any
    /// other link. A path the launch route would refuse opens the preview at `/`.
    static func match(_ url: URL) -> PreviewLink? {
        guard let components = URLComponents(url: url, resolvingAgainstBaseURL: false),
              components.scheme?.lowercased() == "http",
              let host = components.host?.lowercased(),
              loopbackHosts.contains(host.trimmingCharacters(in: CharacterSet(charactersIn: "[]"))),
              components.user == nil, components.password == nil,
              let port = components.port, portRange.contains(port) else { return nil }
        let pathPart = components.percentEncodedPath.isEmpty ? "/" : components.percentEncodedPath
        let path = pathPart + (components.percentEncodedQuery.map { "?\($0)" } ?? "")
        return PreviewLink(port: port, path: path == "/" || !isOriginFormPath(path) ? nil : path)
    }

    /// The relay's rule for `path`: one leading `/`, printable ASCII, no space, `#` or a backslash.
    private static func isOriginFormPath(_ path: String) -> Bool {
        guard path.hasPrefix("/"), !path.hasPrefix("//"), path.utf8.count <= maxPathLength else { return false }
        return path.utf8.allSatisfy { $0 >= 0x21 && $0 <= 0x7E && $0 != 0x23 && $0 != 0x5C }
    }
}
