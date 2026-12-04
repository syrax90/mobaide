import CryptoKit
import Foundation

// Noise_IK_25519_AESGCM_SHA256, the device side, from revision 34 of the Noise
// specification. A device never answers a handshake, so there is no responder.

/// A handshake message or a record failed a check. The connection must close.
struct NoiseError: Error, Equatable {
    let reason: String

    init(_ reason: String) {
        self.reason = reason
    }
}

/// The caller passed a value that the secure channel cannot use. Nothing went
/// on the wire, and the connection can stay open.
struct SecureChannelArgumentError: Error, Equatable {
    let reason: String

    init(_ reason: String) {
        self.reason = reason
    }
}

enum Noise {
    static let dhLength = 32
    static let tagLength = 16
    static let maxMessageLength = 65535

    fileprivate static let hashLength = 32
    fileprivate static let message1MinLength = dhLength + dhLength + tagLength + tagLength
    fileprivate static let message2MinLength = dhLength + tagLength
    fileprivate static let protocolName = "Noise_IK_25519_AESGCM_SHA256"

    fileprivate static func sha256(_ parts: Data...) -> Data {
        var hasher = SHA256()
        parts.forEach { hasher.update(data: $0) }
        return Data(hasher.finalize())
    }

    fileprivate static func hmac(key: Data, _ parts: Data...) -> Data {
        var mac = HMAC<SHA256>(key: SymmetricKey(data: key))
        parts.forEach { mac.update(data: $0) }
        return Data(mac.finalize())
    }

    fileprivate static func hkdf2(chainingKey: Data, inputKeyMaterial: Data) -> (Data, Data) {
        let tempKey = hmac(key: chainingKey, inputKeyMaterial)
        let out1 = hmac(key: tempKey, Data([1]))
        let out2 = hmac(key: tempKey, out1, Data([2]))
        return (out1, out2)
    }
}

/// An X25519 key pair. `description` never shows the private part.
struct X25519KeyPair: Sendable, CustomStringConvertible {
    private let privateKey: Curve25519.KeyAgreement.PrivateKey

    var publicKey: Data { privateKey.publicKey.rawRepresentation }

    /// For the key store only.
    var privateKeyBytes: Data { privateKey.rawRepresentation }

    var description: String { "X25519KeyPair" }

    init() {
        privateKey = Curve25519.KeyAgreement.PrivateKey()
    }

    init(privateKey raw: Data) throws {
        guard raw.count == Noise.dhLength,
              let key = try? Curve25519.KeyAgreement.PrivateKey(rawRepresentation: raw)
        else { throw SecureChannelArgumentError("an X25519 private key has 32 bytes") }
        privateKey = key
    }

    /// Internal, not fileprivate, only so that the test target can play the
    /// agent side of a handshake.
    func agree(with peerPublicKey: Data) throws -> Data {
        guard peerPublicKey.count == Noise.dhLength else {
            throw NoiseError("public key has a wrong length")
        }
        guard let peer = try? Curve25519.KeyAgreement.PublicKey(rawRepresentation: peerPublicKey),
              let secret = try? privateKey.sharedSecretFromKeyAgreement(with: peer)
        else { throw NoiseError("key agreement failed") }
        let shared = secret.withUnsafeBytes { Data($0) }
        guard shared.contains(where: { $0 != 0 }) else {
            throw NoiseError("key agreement failed")
        }
        return shared
    }
}

/// One direction of AES-256-GCM with the Noise counter as the nonce.
///
/// A value type: a copy has its own counter, so two copies that both encrypt
/// reuse one nonce. Keep each cipher in one place; `SecureChannel` does.
struct CipherState: Sendable {
    private let key: SymmetricKey?
    private var nonce: UInt64 = 0

    init(key: Data? = nil) {
        self.key = key.map { SymmetricKey(data: $0) }
    }

    private func nextNonce() throws -> AES.GCM.Nonce {
        // The specification reserves the highest nonce value.
        guard nonce < UInt64.max else { throw NoiseError("nonce space is used up") }
        var bytes = Data(count: 4)
        withUnsafeBytes(of: nonce.bigEndian) { bytes.append(contentsOf: $0) }
        return try AES.GCM.Nonce(data: bytes)
    }

    mutating func encrypt(associatedData: Data, plaintext: Data) throws -> Data {
        guard let key else { throw NoiseError("cipher has no key") }
        let box = try AES.GCM.seal(plaintext, using: key, nonce: nextNonce(), authenticating: associatedData)
        nonce += 1
        return box.ciphertext + box.tag
    }

    mutating func decrypt(associatedData: Data, ciphertext: Data) throws -> Data {
        guard let key else { throw NoiseError("cipher has no key") }
        let ciphertext = Data(ciphertext)
        guard ciphertext.count >= Noise.tagLength else {
            throw NoiseError("message failed authentication")
        }
        let split = ciphertext.count - Noise.tagLength
        let nonceValue = try nextNonce()
        guard let box = try? AES.GCM.SealedBox(
            nonce: nonceValue,
            ciphertext: ciphertext.prefix(split),
            tag: ciphertext.suffix(Noise.tagLength)
        ), let plaintext = try? AES.GCM.open(box, using: key, authenticating: associatedData)
        else { throw NoiseError("message failed authentication") }
        nonce += 1
        return plaintext
    }
}

/// Internal, not private, only so that the test target can play the agent
/// side of a handshake. Production code uses it through `InitiatorHandshake`.
struct SymmetricState: Sendable {
    private(set) var hash: Data
    private var chainingKey: Data
    private var cipher = CipherState()

    init() {
        var name = Data(Noise.protocolName.utf8)
        name.append(Data(count: Noise.hashLength - name.count))
        hash = name
        chainingKey = name
    }

    mutating func mixKey(_ inputKeyMaterial: Data) {
        let (nextChainingKey, key) = Noise.hkdf2(chainingKey: chainingKey, inputKeyMaterial: inputKeyMaterial)
        chainingKey = nextChainingKey
        cipher = CipherState(key: key)
    }

    mutating func mixHash(_ data: Data) {
        hash = Noise.sha256(hash, data)
    }

    mutating func encryptAndHash(_ plaintext: Data) throws -> Data {
        let ciphertext = try cipher.encrypt(associatedData: hash, plaintext: plaintext)
        mixHash(ciphertext)
        return ciphertext
    }

    mutating func decryptAndHash(_ ciphertext: Data) throws -> Data {
        let plaintext = try cipher.decrypt(associatedData: hash, ciphertext: ciphertext)
        mixHash(ciphertext)
        return plaintext
    }

    func split() -> (CipherState, CipherState) {
        let (key1, key2) = Noise.hkdf2(chainingKey: chainingKey, inputKeyMaterial: Data())
        return (CipherState(key: key1), CipherState(key: key2))
    }
}

/// The ciphers and the channel binding value of a finished handshake.
struct TransportCiphers: Sendable {
    var send: CipherState
    var receive: CipherState
    let handshakeHash: Data
}

/// The initiator of pattern IK. `ephemeral` exists for test vectors only:
/// production code never passes it.
///
/// A class, not a struct: a copy could finish twice and give two channels the
/// same keys. Use one instance from one task.
final class InitiatorHandshake {
    private enum Step { case start, sent, done, failed }

    private let staticKey: X25519KeyPair
    private let remoteStatic: Data
    private let ephemeral: X25519KeyPair
    private var state = SymmetricState()
    private var step = Step.start
    private var ciphers: TransportCiphers?

    init(
        staticKey: X25519KeyPair,
        remoteStatic: Data,
        prologue: Data,
        ephemeral: X25519KeyPair? = nil
    ) throws {
        guard remoteStatic.count == Noise.dhLength else {
            throw SecureChannelArgumentError("an X25519 public key has 32 bytes")
        }
        self.staticKey = staticKey
        self.remoteStatic = Data(remoteStatic)
        self.ephemeral = ephemeral ?? X25519KeyPair()
        state.mixHash(prologue)
        state.mixHash(self.remoteStatic)
    }

    /// A step that fails leaves the handshake unusable: the caller starts again.
    private func enter(_ expected: Step) throws {
        guard step == expected else { throw NoiseError("handshake message out of order") }
        step = .failed
    }

    func writeMessage1(payload: Data = Data()) throws -> Data {
        guard payload.count <= Noise.maxMessageLength - Noise.message1MinLength else {
            throw SecureChannelArgumentError("handshake payload is too long")
        }
        try enter(.start)
        state.mixHash(ephemeral.publicKey)
        state.mixKey(try ephemeral.agree(with: remoteStatic))
        let encryptedStatic = try state.encryptAndHash(staticKey.publicKey)
        state.mixKey(try staticKey.agree(with: remoteStatic))
        let encryptedPayload = try state.encryptAndHash(payload)
        step = .sent
        return ephemeral.publicKey + encryptedStatic + encryptedPayload
    }

    func readMessage2(_ message: Data) throws -> Data {
        try enter(.sent)
        let message = Data(message)
        guard (Noise.message2MinLength...Noise.maxMessageLength).contains(message.count) else {
            throw NoiseError("handshake message has a wrong length")
        }
        let remoteEphemeral = Data(message.prefix(Noise.dhLength))
        state.mixHash(remoteEphemeral)
        state.mixKey(try ephemeral.agree(with: remoteEphemeral))
        state.mixKey(try staticKey.agree(with: remoteEphemeral))
        let payload = try state.decryptAndHash(Data(message.dropFirst(Noise.dhLength)))
        let (send, receive) = state.split()
        ciphers = TransportCiphers(send: send, receive: receive, handshakeHash: state.hash)
        step = .done
        return payload
    }

    /// Hands the ciphers out one time, after the second message. A second call
    /// throws, so one handshake cannot feed two channels.
    func takeTransportCiphers() throws -> TransportCiphers {
        guard let taken = ciphers else { throw NoiseError("handshake is not complete") }
        ciphers = nil
        return taken
    }
}
