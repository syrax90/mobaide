import Foundation
@testable import Mobaide

/// The agent side of one secure connection, for tests only: the responder of
/// pattern IK, made from the primitives of the app. The app itself never
/// answers a handshake.
struct TestSecureAgent {
    let key = X25519KeyPair()

    struct Accepted {
        let message2: Data
        /// The agent's end of the channel: it opens what the device sealed.
        let channel: SecureChannel
        let hello: Data
        let deviceKey: Data
    }

    func accept(message1: Data, prologue: Data) throws -> Accepted {
        let message1 = Data(message1)
        var state = SymmetricState()
        state.mixHash(prologue)
        state.mixHash(key.publicKey)
        let deviceEphemeral = Data(message1.prefix(Noise.dhLength))
        state.mixHash(deviceEphemeral)
        state.mixKey(try key.agree(with: deviceEphemeral))
        let sealedKeyLength = Noise.dhLength + Noise.tagLength
        let deviceKey = try state.decryptAndHash(Data(message1.dropFirst(Noise.dhLength).prefix(sealedKeyLength)))
        state.mixKey(try key.agree(with: deviceKey))
        let hello = try state.decryptAndHash(Data(message1.dropFirst(Noise.dhLength + sealedKeyLength)))

        let ephemeral = X25519KeyPair()
        state.mixHash(ephemeral.publicKey)
        state.mixKey(try ephemeral.agree(with: deviceEphemeral))
        state.mixKey(try ephemeral.agree(with: deviceKey))
        let message2 = ephemeral.publicKey + (try state.encryptAndHash(Data()))
        let (deviceToAgent, agentToDevice) = state.split()
        return Accepted(
            message2: message2,
            channel: SecureChannel(send: agentToDevice, receive: deviceToAgent, handshakeHash: state.hash),
            hello: hello,
            deviceKey: deviceKey
        )
    }
}

extension TestSecureAgent {
    /// Serves one `requests` connection: the handshake, the open answer
    /// `{"ok":true}`, then for each request the status and body that
    /// `answer` gives. `onOpen` gets the open request of the device.
    func serveRequests(
        on socket: FakeWebSocketConnection,
        agentId: String,
        onOpen: @Sendable (_ request: [String: Any]) -> Void = { _ in },
        answer: @Sendable (_ request: [String: Any]) throws -> (status: Int, body: Any)
    ) async throws {
        socket.emit(.opened)
        try await Self.until { socket.sentBinaries.count >= 1 }
        let accepted = try accept(
            message1: socket.sentBinaries[0],
            prologue: try SecureChannelWire.prologue(purpose: .requests, agentId: agentId, sessionId: "")
        )
        socket.emit(.binary(accepted.message2))
        try await Self.until { socket.sentBinaries.count >= 2 }
        if let open = try accepted.channel.open(socket.sentBinaries[1]),
           let request = try JSONSerialization.jsonObject(with: open) as? [String: Any] {
            onOpen(request)
        }
        socket.emit(.binary(try accepted.channel.seal(Data(#"{"ok":true}"#.utf8))[0]))
        var read = 2
        while true {
            try await Self.until { socket.sentBinaries.count > read }
            let record = socket.sentBinaries[read]
            read += 1
            guard let message = try accepted.channel.open(record),
                  let request = try JSONSerialization.jsonObject(with: message) as? [String: Any],
                  let requestId = request["request_id"] as? String
            else { continue }
            let (status, body) = try answer(request)
            let response = try JSONSerialization.data(
                withJSONObject: ["request_id": requestId, "status": status, "body": body]
            )
            for record in try accepted.channel.seal(response) {
                socket.emit(.binary(record))
            }
        }
    }

    private static func until(_ condition: () -> Bool) async throws {
        while !condition() {
            try await Task.sleep(for: .milliseconds(2))
        }
    }
}
