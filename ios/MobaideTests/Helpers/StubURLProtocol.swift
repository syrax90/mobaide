import Foundation

/// Scriptable URLProtocol: tests enqueue (status, body) responses and assert
/// against the recorded requests (including drained bodies, which URLSession
/// exposes only as a stream inside URLProtocol).
final class StubURLProtocol: URLProtocol {
    struct StubResponse {
        let status: Int
        let body: Data
        var failure: URLError?
    }

    private static let lock = NSLock()
    private nonisolated(unsafe) static var queue: [StubResponse] = []
    private nonisolated(unsafe) static var recordedRequests: [URLRequest] = []
    private nonisolated(unsafe) static var recordedBodies: [Data] = []
    private nonisolated(unsafe) static var onRequestStorage: (@Sendable (URLRequest) -> Void)?
    private nonisolated(unsafe) static var holdStorage: (@Sendable (URLRequest) -> Bool)?
    private nonisolated(unsafe) static var held: [(StubURLProtocol, StubResponse)] = []

    /// Fires on the URLSession loading thread after the request is recorded
    /// and strictly before its response is delivered — the deterministic seam
    /// for mutating app state mid-flight (request issued, response not yet
    /// applied). Cleared by `reset()`.
    static var onRequest: (@Sendable (URLRequest) -> Void)? {
        get { lock.withLock { onRequestStorage } }
        set { lock.withLock { onRequestStorage = newValue } }
    }

    /// Requests it matches are recorded but answered only by `releaseHeld()`,
    /// so a test can keep one request in flight while others complete.
    /// Cleared by `reset()`.
    static var hold: (@Sendable (URLRequest) -> Bool)? {
        get { lock.withLock { holdStorage } }
        set { lock.withLock { holdStorage = newValue } }
    }

    static func releaseHeld() {
        let pending = lock.withLock { () -> [(StubURLProtocol, StubResponse)] in
            defer { held = [] }
            return held
        }
        for (stub, response) in pending {
            stub.deliver(response)
        }
    }

    static func reset() {
        lock.withLock {
            queue = []
            recordedRequests = []
            recordedBodies = []
            onRequestStorage = nil
            holdStorage = nil
            held = []
        }
    }

    static func enqueue(status: Int, body: String) {
        lock.withLock {
            queue.append(StubResponse(status: status, body: Data(body.utf8)))
        }
    }

    static func enqueueFailure(_ error: URLError) {
        lock.withLock {
            queue.append(StubResponse(status: 0, body: Data(), failure: error))
        }
    }

    static var requests: [URLRequest] {
        lock.withLock { recordedRequests }
    }

    static var bodies: [Data] {
        lock.withLock { recordedBodies }
    }

    override class func canInit(with request: URLRequest) -> Bool { true }

    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        let body = Self.drainBody(from: request)
        let response = Self.lock.withLock { () -> StubResponse in
            Self.recordedRequests.append(request)
            Self.recordedBodies.append(body)
            return Self.queue.isEmpty
                ? StubResponse(status: 200, body: Data("{}".utf8))
                : Self.queue.removeFirst()
        }
        Self.onRequest?(request)
        if Self.hold?(request) == true {
            Self.lock.withLock { Self.held.append((self, response)) }
            return
        }
        deliver(response)
    }

    private func deliver(_ response: StubResponse) {
        if let failure = response.failure {
            client?.urlProtocol(self, didFailWithError: failure)
            return
        }
        let http = HTTPURLResponse(
            url: request.url!,
            statusCode: response.status,
            httpVersion: "HTTP/1.1",
            headerFields: ["Content-Type": "application/json"]
        )!
        client?.urlProtocol(self, didReceive: http, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: response.body)
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}

    private static func drainBody(from request: URLRequest) -> Data {
        if let body = request.httpBody {
            return body
        }
        guard let stream = request.httpBodyStream else {
            return Data()
        }
        stream.open()
        defer { stream.close() }
        var data = Data()
        let bufferSize = 4096
        let buffer = UnsafeMutablePointer<UInt8>.allocate(capacity: bufferSize)
        defer { buffer.deallocate() }
        while stream.hasBytesAvailable {
            let read = stream.read(buffer, maxLength: bufferSize)
            guard read > 0 else { break }
            data.append(buffer, count: read)
        }
        return data
    }
}

extension URLError {
    /// What a request gets without a network, with the text that iOS puts into it.
    static let offline = URLError(
        .notConnectedToInternet,
        userInfo: [NSLocalizedDescriptionKey: "The Internet connection appears to be offline."]
    )
}
