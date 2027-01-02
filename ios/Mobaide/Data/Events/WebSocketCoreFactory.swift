import Foundation
import os

/// Connection-state surface of an event bus
/// (Android `AgentEventBus.ConnState` parity).
enum BusConnectionState: Equatable, Sendable {
    case disconnected
    case connecting
    case connected
}

/// Builds one `WebSocketCore` per connection cycle. `WebSocketCore.events`
/// is a single-consumer stream that cannot be re-iterated after its
/// consumer is cancelled, so the buses create a fresh core on every
/// start/stop cycle instead of reusing one.
struct WebSocketCoreFactory: Sendable {
    let make: @Sendable (
        _ urlProvider: @escaping @Sendable () async throws -> String?,
        _ isAuthenticated: @escaping @Sendable () async -> Bool
    ) -> WebSocketCore

    static func live(
        transportFactory: any WebSocketTransportFactory = NWWebSocketTransportFactory(),
        sleeper: any Sleeper = ContinuousSleeper(),
        cores: WebSocketCores? = nil
    ) -> WebSocketCoreFactory {
        WebSocketCoreFactory { urlProvider, isAuthenticated in
            let core = WebSocketCore(
                urlProvider: urlProvider,
                transportFactory: transportFactory,
                isAuthenticated: isAuthenticated,
                sleeper: sleeper
            )
            cores?.add(core)
            return core
        }
    }
}

/// The sockets of the app, whoever owns them: a terminal, a chat, an event bus
/// or Auto Scan. When a computer takes this device again, none of them waits
/// out its backoff.
final class WebSocketCores: Sendable {
    private struct Entry: @unchecked Sendable {
        weak var core: WebSocketCore?
    }

    private let entries = OSAllocatedUnfairLock(initialState: [Entry]())

    func add(_ core: WebSocketCore) {
        entries.withLock { entries in
            entries.removeAll { $0.core == nil }
            entries.append(Entry(core: core))
        }
    }

    /// `WebSocketCore.retryNow` for each socket.
    func retryNow(agentId: String?) {
        for core in entries.withLock({ $0.compactMap(\.core) }) {
            Task { await core.retryNow(agentId: agentId) }
        }
    }
}
