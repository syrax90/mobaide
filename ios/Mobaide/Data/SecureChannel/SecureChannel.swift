import Foundation
import os

// The Mobaide layer over the Noise handshake: prologue, device hello, records.
// A failed check on wire data throws NoiseError: close the connection. A caller
// value that cannot be used throws SecureChannelArgumentError.

enum SecureChannelWire {
    static let label = "MobaideSecureChannel"
    static let version: UInt8 = 1

    static let maxRecordLength = Noise.maxMessageLength
    static let maxFragmentBodyLength = maxRecordLength - Noise.tagLength - 1
    static let maxMessageLength = 16 * 1024 * 1024

    /// PROTOCOL.md, "Secure channel flow control". Sizes are whole records
    /// as they are on the wire. A side sends no record that carries a message
    /// while `flowWindow` bytes or more are unconfirmed, and it sends a ping at
    /// once when it received `flowAckStep` bytes since its last ping.
    static let flowWindow = 524_288
    static let flowAckStep = 131_072

    fileprivate static let maxDeviceHelloLength = 1024
    fileprivate static let maxDeviceNameScalars = 100
    fileprivate static let maxIdLength = 255
    fileprivate static let kindFinal: UInt8 = 0x00
    fileprivate static let kindMore: UInt8 = 0x01
    fileprivate static let kindPing: UInt8 = 0x02
    fileprivate static let pingBodyLength = 8

    /// What one connection carries. The first four values match the tunnel channels.
    enum Purpose: UInt8, Sendable {
        case sessionIO = 0x01
        case sessionsList = 0x02
        case events = 0x03
        case autoscan = 0x04
        case requests = 0x05
    }

    /// The handshake prologue. Both sides build it from what they know themselves.
    static func prologue(purpose: Purpose, agentId: String, sessionId: String = "") throws -> Data {
        let agent = Data(agentId.utf8)
        let session = Data(sessionId.utf8)
        guard (1...maxIdLength).contains(agent.count), session.count <= maxIdLength,
              (purpose == .sessionIO) == !session.isEmpty
        else { throw SecureChannelArgumentError("the prologue values are not valid") }
        var out = Data(label.utf8)
        out.append(contentsOf: [version, purpose.rawValue, UInt8(agent.count)])
        out.append(agent)
        out.append(UInt8(session.count))
        out.append(session)
        return out
    }

    /// Split one message into record plaintexts, each with its kind byte.
    static func fragments(of message: Data) throws -> [Data] {
        guard message.count <= maxMessageLength else {
            throw SecureChannelArgumentError("message is too long")
        }
        let message = Data(message)
        var fragments: [Data] = []
        var offset = 0
        while message.count - offset > maxFragmentBodyLength {
            fragments.append(Data([kindMore]) + message.subdata(in: offset..<offset + maxFragmentBodyLength))
            offset += maxFragmentBodyLength
        }
        fragments.append(Data([kindFinal]) + message.subdata(in: offset..<message.count))
        return fragments
    }
}

/// The payload of the first handshake message. Make `name` with `cleanName`.
struct DeviceHello: Sendable, Equatable {
    static let platformIOS = "ios"
    static let fallbackName = "Unknown device"
    private static let platforms: Set<String> = ["android", platformIOS, "web"]

    let name: String
    var platform = DeviceHello.platformIOS

    private static func isForbiddenInAName(_ scalar: Unicode.Scalar) -> Bool {
        switch scalar.properties.generalCategory {
        case .control, .format, .surrogate, .lineSeparator, .paragraphSeparator: true
        default: false
        }
    }

    /// Make a device name that the agent accepts from any text. The agent shows
    /// the name in a terminal and in prompts, so it must hold no control or
    /// format character.
    static func cleanName(_ raw: String) -> String {
        var kept = String.UnicodeScalarView()
        kept.append(contentsOf: raw.unicodeScalars.filter { !isForbiddenInAName($0) })
        let trimmed = Array(kept.drop { $0 == " " })
        var cut = trimmed.prefix(SecureChannelWire.maxDeviceNameScalars)
        while cut.last == " " { cut.removeLast() }
        var name = String.UnicodeScalarView()
        name.append(contentsOf: cut)
        return name.isEmpty ? fallbackName : String(name)
    }

    /// The name rule of the hello: 1 to 100 code points, and none of the five
    /// forbidden categories. The approval code and the sealed value use it too.
    static func isValidName(_ name: String) -> Bool {
        (1...SecureChannelWire.maxDeviceNameScalars).contains(name.unicodeScalars.count)
            && !name.unicodeScalars.contains(where: isForbiddenInAName)
    }

    func encoded() throws -> Data {
        guard Self.isValidName(name), Self.platforms.contains(platform) else {
            throw SecureChannelArgumentError("the device hello is not valid")
        }
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys, .withoutEscapingSlashes]
        let payload = try encoder.encode(["name": name, "platform": platform])
        guard payload.count <= SecureChannelWire.maxDeviceHelloLength else {
            throw SecureChannelArgumentError("the device hello is too long")
        }
        return payload
    }
}

/// Joins record plaintexts back into messages.
struct Reassembler: Sendable {
    private let maxMessageLength: Int
    private var pending = Data()
    private var fragments = 0

    init(maxMessageLength: Int = SecureChannelWire.maxMessageLength) {
        self.maxMessageLength = maxMessageLength
    }

    /// The message when `plaintext` completes one, else nil.
    mutating func feed(_ plaintext: Data) throws -> Data? {
        let plaintext = Data(plaintext)
        guard let kind = plaintext.first else { throw NoiseError("record has no kind byte") }
        let body = plaintext.dropFirst()
        switch kind {
        case SecureChannelWire.kindMore:
            guard body.count == SecureChannelWire.maxFragmentBodyLength else {
                throw NoiseError("fragment is not full")
            }
        case SecureChannelWire.kindFinal:
            guard fragments == 0 || !body.isEmpty else { throw NoiseError("last fragment is empty") }
        default:
            throw NoiseError("unknown record kind")
        }
        guard pending.count + body.count <= maxMessageLength else {
            throw NoiseError("message is too long")
        }
        if kind == SecureChannelWire.kindFinal, fragments == 0 {
            return Data(body)
        }
        pending.append(body)
        if kind == SecureChannelWire.kindMore {
            fragments += 1
            return nil
        }
        let message = pending
        pending = Data()
        fragments = 0
        return message
    }
}

/// The two record ciphers of one connection. Each direction has its own lock; a
/// failed record poisons the channel, and every later call throws. Send the
/// records of one `seal` call together and in order, a ping included, through
/// one writer. The channel has no timer: the caller pings and checks `recordsAcked`.
final class SecureChannel: Sendable {
    private struct Counts: Sendable {
        var sent: UInt64 = 0
        var received: UInt64 = 0
        var acked: UInt64 = 0
    }

    private struct Sender: Sendable {
        var cipher: CipherState
        var sentFirst = false
    }

    private struct Receiver: Sendable {
        var cipher: CipherState
        var reassembler: Reassembler
        var receivedFirst = false
    }

    let handshakeHash: Data
    private let sender: OSAllocatedUnfairLock<Sender>
    private let receiver: OSAllocatedUnfairLock<Receiver>
    private let failed = OSAllocatedUnfairLock(initialState: false)
    // Taken only for one read or one update, never around another lock.
    private let counts = OSAllocatedUnfairLock(initialState: Counts())

    /// How many records this side made. Record i is the i-th, from 0.
    var recordsSent: UInt64 { counts.withLock { $0.sent } }

    /// The other side confirmed every record with a number below this value.
    var recordsAcked: UInt64 { counts.withLock { $0.acked } }

    init(
        send: CipherState,
        receive: CipherState,
        handshakeHash: Data,
        maxMessageLength: Int = SecureChannelWire.maxMessageLength
    ) {
        self.handshakeHash = handshakeHash
        sender = OSAllocatedUnfairLock(initialState: Sender(cipher: send))
        receiver = OSAllocatedUnfairLock(
            initialState: Receiver(cipher: receive, reassembler: Reassembler(maxMessageLength: maxMessageLength))
        )
    }

    /// Encrypt one message into records. The first message of a connection must fit in one record.
    func seal(_ message: Data) throws -> [Data] {
        let fragments = try SecureChannelWire.fragments(of: message)
        return try sender.withLock { state in
            guard state.sentFirst || fragments.count == 1 else {
                throw SecureChannelArgumentError("the first message must fit in one record")
            }
            let records = try encrypt(fragments, with: &state.cipher)
            state.sentFirst = true
            return records
        }
    }

    /// Encrypts one message one record at a time, so that a ping can take the
    /// next counter between two fragments of a long message. Put each record
    /// on the wire before the next call of `next`, `seal` or `ping`.
    func sealEach(_ message: Data) throws -> RecordSealer {
        guard message.count <= SecureChannelWire.maxMessageLength else {
            throw SecureChannelArgumentError("message is too long")
        }
        guard message.count <= SecureChannelWire.maxFragmentBodyLength || sender.withLock({ $0.sentFirst }) else {
            throw SecureChannelArgumentError("the first message must fit in one record")
        }
        return RecordSealer(channel: self, message: Data(message))
    }

    /// The records of one message, each encrypted when it is asked for.
    struct RecordSealer: Sendable {
        private let channel: SecureChannel
        private let message: Data
        private var offset = 0
        private(set) var isDone = false

        fileprivate init(channel: SecureChannel, message: Data) {
            self.channel = channel
            self.message = message
        }

        /// The next record, or nil after the last one.
        mutating func next() throws -> Data? {
            guard !isDone else { return nil }
            let rest = message.count - offset
            let isLast = rest <= SecureChannelWire.maxFragmentBodyLength
            let length = isLast ? rest : SecureChannelWire.maxFragmentBodyLength
            var fragment = Data([isLast ? SecureChannelWire.kindFinal : SecureChannelWire.kindMore])
            fragment.append(message.subdata(in: offset..<offset + length))
            let record = try channel.sealRecord(fragment)
            offset += length
            isDone = isLast
            return record
        }
    }

    private func sealRecord(_ fragment: Data) throws -> Data {
        try sender.withLock { state in
            let record = try encrypt([fragment], with: &state.cipher)[0]
            state.sentFirst = true
            return record
        }
    }

    /// A record with no message. It confirms the records received so far.
    func ping() throws -> Data {
        try sender.withLock { state in
            guard state.sentFirst else {
                throw SecureChannelArgumentError("a ping cannot be the first record")
            }
            var plaintext = Data([SecureChannelWire.kindPing])
            withUnsafeBytes(of: counts.withLock { $0.received }.bigEndian) { plaintext.append(contentsOf: $0) }
            return try encrypt([plaintext], with: &state.cipher)[0]
        }
    }

    /// Decrypt the next record. The message it completes, else nil.
    func open(_ record: Data) throws -> Data? {
        try receiver.withLock { state in
            try poisoningOnFailure { () throws -> Data? in
                guard record.count > Noise.tagLength, record.count <= SecureChannelWire.maxRecordLength else {
                    throw NoiseError("record has a wrong length")
                }
                let plaintext = try state.cipher.decrypt(associatedData: Data(), ciphertext: record)
                counts.withLock { $0.received += 1 }
                let kind = plaintext.first
                if !state.receivedFirst {
                    guard kind == SecureChannelWire.kindFinal else {
                        throw NoiseError("the first record must hold a complete message")
                    }
                    state.receivedFirst = true
                }
                guard kind == SecureChannelWire.kindPing else {
                    return try state.reassembler.feed(plaintext)
                }
                guard plaintext.count == 1 + SecureChannelWire.pingBodyLength else {
                    throw NoiseError("a ping has a wrong length")
                }
                let count = plaintext.dropFirst().reduce(UInt64(0)) { $0 << 8 | UInt64($1) }
                let inRange = counts.withLock { state -> Bool in
                    guard count >= state.acked, count <= state.sent else { return false }
                    state.acked = count
                    return true
                }
                guard inRange else { throw NoiseError("a ping has a wrong count") }
                return nil
            }
        }
    }

    private func encrypt(_ plaintexts: [Data], with cipher: inout CipherState) throws -> [Data] {
        let records = try poisoningOnFailure {
            try plaintexts.map { try cipher.encrypt(associatedData: Data(), plaintext: $0) }
        }
        counts.withLock { $0.sent += UInt64(records.count) }
        return records
    }

    private func poisoningOnFailure<T>(_ work: () throws -> T) throws -> T {
        guard !failed.withLock({ $0 }) else { throw NoiseError("the channel failed earlier") }
        do {
            return try work()
        } catch {
            failed.withLock { $0 = true }
            throw error
        }
    }
}

/// The device side of one connection. `ephemeral` exists for test vectors
/// only: production code never passes it. Use one instance from one task.
final class DeviceHandshake {
    private let noise: InitiatorHandshake

    init(
        deviceKey: X25519KeyPair,
        agentPublicKey: Data,
        prologue: Data,
        ephemeral: X25519KeyPair? = nil
    ) throws {
        noise = try InitiatorHandshake(
            staticKey: deviceKey,
            remoteStatic: agentPublicKey,
            prologue: prologue,
            ephemeral: ephemeral
        )
    }

    /// The first handshake message.
    func start(hello: DeviceHello) throws -> Data {
        try noise.writeMessage1(payload: hello.encoded())
    }

    func finish(message2: Data) throws -> SecureChannel {
        guard try noise.readMessage2(message2).isEmpty else {
            throw NoiseError("the second handshake message must carry no payload")
        }
        let ciphers = try noise.takeTransportCiphers()
        return SecureChannel(send: ciphers.send, receive: ciphers.receive, handshakeHash: ciphers.handshakeHash)
    }
}
