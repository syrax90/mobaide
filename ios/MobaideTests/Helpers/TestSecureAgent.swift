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
