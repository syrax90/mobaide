import Foundation
import os

struct SecureDeviceIdentity: Sendable {
    let id: String
    let name: String
}

/// The one place where the app opens a WebSocket to an agent.
///
/// For an agent with a pinned key it opens the secure route and wraps the
/// socket in a `SecureWebSocketConnection`. For every other agent, and when
/// the keys cannot be read, nothing is opened: a caller cannot get a plaintext
/// socket to an agent from here.
final class SecureTransportFactory: WebSocketTransportFactory, Sendable {
    private struct Live: @unchecked Sendable {
        weak var connection: (any TerminableTransportConnection)?
    }

    private struct SecureLive: @unchecked Sendable {
        weak var connection: SecureWebSocketConnection?
    }

    private let plain: any WebSocketTransportFactory
    private let keyring: SecureChannelKeyring
    private let device: @Sendable () -> SecureDeviceIdentity
    private let reporter: (any SecureChannelReporting)?
    private let timing: SecureConnectionTiming
    private let sleeper: any Sleeper
    private let now: @Sendable () -> ContinuousClock.Instant
    private let live = OSAllocatedUnfairLock(initialState: [String: [Live]]())
    private let secureLive = OSAllocatedUnfairLock(initialState: [SecureLive]())
    private let keysWereUnreadable = OSAllocatedUnfairLock(initialState: false)

    init(
        plain: any WebSocketTransportFactory = NWWebSocketTransportFactory(),
        keyring: SecureChannelKeyring,
        device: @escaping @Sendable () -> SecureDeviceIdentity,
        reporter: (any SecureChannelReporting)? = nil,
        timing: SecureConnectionTiming = SecureConnectionTiming(),
        sleeper: any Sleeper = ContinuousSleeper(),
        now: @escaping @Sendable () -> ContinuousClock.Instant = { ContinuousClock.now }
    ) {
        self.plain = plain
        self.keyring = keyring
        self.device = device
        self.reporter = reporter
        self.timing = timing
        self.sleeper = sleeper
        self.now = now
    }

    func makeConnection(url: URL) -> any WebSocketTransportConnection {
        let channel: RelayRouting.AgentChannel
        switch RelayRouting.webSocketRoute(of: url) {
        case .relayOwn:
            return plain.makeConnection(url: url)
        case .malformed:
            // Not a route that this app knows. It could be an agent route in
            // a shape that hides the agent, so it never gets a plain socket.
            return RefusedTransportConnection(reason: "secure channel: unknown route")
        case .agent(let known):
            channel = known
        }
        let access = keyring.access(agentId: channel.agentId)
        noteKeys(access)
        switch access {
        case .blocked(.notEnrolled), .blocked(.otherAccount):
            // Only a pin ends these states, and the pin reroutes the connection.
            let connection = AccessWaitConnection()
            remember(connection, agentId: channel.agentId)
            // A pin that came before `remember` found no connection to reroute.
            if case .secure = keyring.access(agentId: channel.agentId) {
                rerouteConnections(agentId: channel.agentId)
            }
            return connection
        case .blocked(let block):
            return RefusedTransportConnection(reason: "secure channel: \(block)")
        case .secure(let deviceKey, let agentKey):
            // Pairing order: while this device holds an approval ticket for
            // the agent, the `requests` connection that carries it completes
            // before any other connection to the agent opens.
            guard channel.purpose == .requests || keyring.heldApprovalTicket(agentId: channel.agentId) == nil else {
                return RefusedTransportConnection(reason: "secure channel: approval ticket first")
            }
            let identity = device()
            let parameters = SecureConnectionParameters(
                agentId: channel.agentId,
                purpose: channel.purpose,
                sessionId: channel.sessionId,
                deviceKey: deviceKey,
                agentKey: agentKey,
                deviceId: identity.id,
                deviceName: identity.name
            )
            return secureConnection(parameters, url: url, reporter: reporter)
        }
    }

    /// The `requests` connection of one agent. With `enrolment`, the key
    /// comes from a pairing code and the open request carries its secret;
    /// else the key is the pinned one, and nil means that none is usable.
    /// While this device holds an approval ticket for the agent, the open
    /// request carries it.
    func makeRequestsConnection(
        agentId: String,
        relayServerURL: String,
        token: String,
        enrolment: (agentKey: Data, deviceKey: X25519KeyPair, pairingSecret: String)? = nil
    ) -> SecureWebSocketConnection? {
        guard let urlString = RelayRouting.agentWebSocketURLString(
            relayServerURL: relayServerURL, channel: .init(agentId: agentId, purpose: .requests), token: token
        ), let url = URL(string: urlString) else { return nil }
        let identity = device()
        var parameters: SecureConnectionParameters
        // A connection that enrols proves the key of a code, not the pinned
        // key: what it learns says nothing about the pinned key.
        var connectionReporter: (any SecureChannelReporting)?
        if let enrolment {
            parameters = SecureConnectionParameters(
                agentId: agentId,
                purpose: .requests,
                deviceKey: enrolment.deviceKey,
                agentKey: enrolment.agentKey,
                deviceId: identity.id,
                deviceName: identity.name
            )
            parameters.pairingSecret = enrolment.pairingSecret
        } else {
            let access = keyring.access(agentId: agentId)
            noteKeys(access)
            guard case .secure(let deviceKey, let agentKey) = access else { return nil }
            parameters = SecureConnectionParameters(
                agentId: agentId,
                purpose: .requests,
                deviceKey: deviceKey,
                agentKey: agentKey,
                deviceId: identity.id,
                deviceName: identity.name
            )
            connectionReporter = reporter
            if let held = keyring.heldApprovalTicket(agentId: agentId) {
                parameters.approvalTicket = held.ticket.ticket
                connectionReporter = TicketOutcomeReporter(
                    keyring: keyring, userId: held.userId, ticket: held.ticket.ticket, inner: reporter
                )
            }
        }
        return secureConnection(parameters, url: url, reporter: connectionReporter)
    }

    /// Ends every realtime connection to one agent that this factory made, as
    /// if the relay had closed it. Each owner reconnects through
    /// `makeConnection`, which reads the pin again. Called after a pin changes.
    func rerouteConnections(agentId: String) {
        let connections = live.withLock { $0.removeValue(forKey: agentId) ?? [] }
        for entry in connections {
            entry.connection?.terminate(code: SecureChannelCloseCode.rerouted)
        }
    }

    private func secureConnection(
        _ parameters: SecureConnectionParameters,
        url: URL,
        reporter: (any SecureChannelReporting)?
    ) -> SecureWebSocketConnection {
        let connection = SecureWebSocketConnection(
            parameters: parameters,
            inner: plain.makeConnection(url: url),
            timing: timing,
            sleeper: sleeper,
            now: now,
            reporter: reporter
        )
        if parameters.purpose != .requests {
            remember(connection, agentId: parameters.agentId)
        }
        secureLive.withLock { live in
            live.removeAll { $0.connection == nil }
            live.append(SecureLive(connection: connection))
        }
        return connection
    }

    /// The app is active again after a suspension. No timer ran while it was
    /// suspended, so each secure connection checks its 90 s limit now.
    func enforceConfirmLimits() {
        let connections = secureLive.withLock { $0.compactMap(\.connection) }
        connections.forEach { $0.enforceConfirmLimit() }
    }

    /// Tells the status when the key store stops or starts to answer.
    private func noteKeys(_ access: SecureChannelAccess) {
        let unreadable: Bool
        switch access {
        case .blocked(.keysUnreadable): unreadable = true
        case .secure, .blocked(.notEnrolled), .blocked(.otherAccount): unreadable = false
        case .blocked: return
        }
        let changed = keysWereUnreadable.withLock { was -> Bool in
            defer { was = unreadable }
            return was != unreadable
        }
        if unreadable {
            reporter?.report(.keysUnreadable)
        } else if changed {
            reporter?.report(.keysReadable)
        }
    }

    private func remember(_ connection: any WebSocketTransportConnection, agentId: String) {
        guard let connection = connection as? any TerminableTransportConnection else { return }
        live.withLock { live in
            var entries = live[agentId, default: []].filter { $0.connection != nil }
            entries.append(Live(connection: connection))
            live[agentId] = entries
        }
    }
}

/// The reporter of a `requests` connection that carries an approval ticket (PROTOCOL.md, "Secure
/// channel approval ticket", "New device"). Only the open results `ok` and `approval_refused`
/// delete the ticket, before the report goes on; every other report (another open result, a failed
/// handshake, a close code) keeps it.
private struct TicketOutcomeReporter: SecureChannelReporting {
    let keyring: SecureChannelKeyring
    let userId: String
    let ticket: String
    let inner: (any SecureChannelReporting)?

    func report(_ report: SecureChannelReport) {
        switch report {
        case .opened(let agentId), .approvalRefused(let agentId, _):
            keyring.removeApprovalTicket(ticket, userId: userId, agentId: agentId)
        default:
            break
        }
        inner?.report(report)
    }
}

/// The connection to a computer that this device has no access to: it opens
/// nothing and tells its owner nothing until `terminate` ends it, when a pin
/// came. So no owner retries in a loop, and each one connects after the pin.
final class AccessWaitConnection: TerminableTransportConnection, Sendable {
    let events: AsyncStream<WebSocketTransportEvent>
    private let sink: AsyncStream<WebSocketTransportEvent>.Continuation

    init() {
        (events, sink) = AsyncStream.makeStream(of: WebSocketTransportEvent.self)
    }

    func start() {}
    func send(text: String) async -> Bool { false }
    func send(binary: Data) async -> Bool { false }
    func close(code: UInt16, reason: String) { sink.finish() }
    func cancel() { sink.finish() }

    func terminate(code: UInt16) {
        sink.yield(.closed(code: code, reason: ""))
        sink.finish()
    }
}

/// A connection that opens nothing and fails at once. The owner's reconnect
/// logic asks the factory again after its backoff.
final class RefusedTransportConnection: WebSocketTransportConnection, Sendable {
    let events: AsyncStream<WebSocketTransportEvent>
    private let sink: AsyncStream<WebSocketTransportEvent>.Continuation
    private let reason: String

    init(reason: String) {
        self.reason = reason
        (events, sink) = AsyncStream.makeStream(of: WebSocketTransportEvent.self)
    }

    func start() {
        sink.yield(.failed(.network(reason)))
        sink.finish()
    }

    func send(text: String) async -> Bool { false }
    func send(binary: Data) async -> Bool { false }
    func close(code: UInt16, reason: String) { sink.finish() }
    func cancel() { sink.finish() }
}
