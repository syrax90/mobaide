import CryptoKit
import XCTest
@testable import Mobaide

private struct NoisePublicFile: Decodable {
    let vectors: [Vector]

    struct Vector: Decodable {
        let name: String
        let prologue_hex: String
        let initiator_static_private_hex: String
        let initiator_ephemeral_private_hex: String
        let responder_static_public_hex: String
        let handshake_hash_hex: String?
        let messages: [Message]
    }

    struct Message: Decodable {
        let payload_hex: String
        let ciphertext_hex: String
    }
}

private struct HandshakeVectorFile: Decodable {
    let keys: [String: String]
    let prologues: [PrologueCase]
    let handshakes: [HandshakeCase]
    let rejected_message_2_handshake: String
    let rejected_message_2: [RejectedMessage2]
    let device_names: [DeviceNameCase]

    struct DeviceNameCase: Decodable {
        let name: String
        let raw: String
        let clean: String
    }

    struct PrologueCase: Decodable {
        let name: String
        let purpose: UInt8
        let agent_id: String
        let session_id: String
        let prologue_hex: String
    }

    struct Hello: Decodable {
        let name: String
        let platform: String
    }

    struct HandshakeCase: Decodable {
        let name: String
        let purpose: UInt8
        let agent_id: String
        let session_id: String
        let device_hello: Hello
        let message_1_hex: String
        let message_2_hex: String
        let handshake_hash_hex: String
        let records: [Record]

        var hello: DeviceHello { DeviceHello(name: device_hello.name, platform: device_hello.platform) }
    }

    struct Record: Decodable {
        let from: String
        let record_hex: String
        let message_hex: String?
        let ping: Bool?
        let count: UInt64?
    }

    struct RejectedMessage2: Decodable {
        let name: String
        let message_2_hex: String
        let agent_static_public_hex: String?
    }
}

private struct LowOrderKeysFile: Decodable {
    let handshake: String
    let keys: [Key]

    struct Key: Decodable {
        let name: String
        let public_key_hex: String
        let message_2_hex: String
    }
}

private struct RecordVectorFile: Decodable {
    let limits: [String: Int]
    let key_hex: String
    let stream: [StreamCase]
    let rejected_records: [RejectedCase]
    let blobs: [String: String]

    struct StreamCase: Decodable {
        let name: String
        let ping: Bool?
        let message_hex: String?
        let message_pattern: String?
        let message_len: Int?
        let records: [StreamRecord]
    }

    struct StreamRecord: Decodable {
        let kind: String
        let body_len: Int
        let record_hex: String?
        let record_sha256_hex: String?
    }

    struct RejectedCase: Decodable {
        let name: String
        let records: [RecordSource]
        let accepted_records: Int
        let max_message_len: Int?
    }

    struct RecordSource: Decodable {
        let hex: String?
        let blob: String?
        let zero_bytes: Int?
    }
}

/// The iOS arm of `tests/protocol_fixtures/secure_channel/` (PROTOCOL.md
/// "proto-v8"), shared with the agent, Android and web. The app is only the
/// device side of a handshake, so `rejected_message_1` does not run here.
/// Every key comes from the fixtures or is made at run time.
final class SecureChannelFixtureTests: XCTestCase {
    private func loadHandshakes() throws -> HandshakeVectorFile {
        try FixtureLoader.load(HandshakeVectorFile.self, path: "secure_channel/handshake.json")
    }

    private func loadRecords() throws -> RecordVectorFile {
        try FixtureLoader.load(RecordVectorFile.self, path: "secure_channel/records.json")
    }

    private func bytes(_ hex: String) throws -> Data {
        try XCTUnwrap(Data(hexString: hex), "not a hex string")
    }

    private func key(_ name: String, in file: HandshakeVectorFile) throws -> X25519KeyPair {
        try X25519KeyPair(privateKey: bytes(try XCTUnwrap(file.keys["\(name)_private_hex"])))
    }

    private func prologue(purpose: UInt8, agentId: String, sessionId: String) throws -> Data {
        try SecureChannelWire.prologue(
            purpose: try XCTUnwrap(SecureChannelWire.Purpose(rawValue: purpose)),
            agentId: agentId,
            sessionId: sessionId
        )
    }

    private func device(
        for handshake: HandshakeVectorFile.HandshakeCase,
        in file: HandshakeVectorFile,
        agentPublicKeyHex: String? = nil,
        freshEphemeral: Bool = false
    ) throws -> DeviceHandshake {
        try DeviceHandshake(
            deviceKey: key("device_static", in: file),
            agentPublicKey: bytes(try XCTUnwrap(agentPublicKeyHex ?? file.keys["agent_static_public_hex"])),
            prologue: prologue(
                purpose: handshake.purpose, agentId: handshake.agent_id, sessionId: handshake.session_id
            ),
            ephemeral: freshEphemeral ? nil : key("device_ephemeral", in: file)
        )
    }

    /// Both directions use the record key, so one channel can open what another sealed.
    private func recordChannel(
        _ file: RecordVectorFile,
        maxMessageLength: Int = SecureChannelWire.maxMessageLength
    ) throws -> SecureChannel {
        let recordKey = try bytes(file.key_hex)
        return SecureChannel(
            send: CipherState(key: recordKey),
            receive: CipherState(key: recordKey),
            handshakeHash: Data(),
            maxMessageLength: maxMessageLength
        )
    }

    private func message(of streamCase: RecordVectorFile.StreamCase) throws -> Data {
        if let hex = streamCase.message_hex { return try bytes(hex) }
        XCTAssertEqual(streamCase.message_pattern, "index_mod_251", streamCase.name)
        return Data((0..<(try XCTUnwrap(streamCase.message_len))).map { UInt8($0 % 251) })
    }

    private func record(_ source: RecordVectorFile.RecordSource, in file: RecordVectorFile) throws -> Data {
        if let hex = source.hex { return try bytes(hex) }
        if let blob = source.blob { return try bytes(try XCTUnwrap(file.blobs["\(blob)_hex"])) }
        return Data(count: try XCTUnwrap(source.zero_bytes))
    }

    private func assertRefused(
        _ work: @autoclosure () throws -> Any?,
        _ name: String,
        line: UInt = #line
    ) {
        XCTAssertThrowsError(try work(), name, line: line) { error in
            XCTAssertTrue(error is NoiseError, "\(name): \(error)", line: line)
        }
    }

    func testPublicNoiseVectorsPassOnTheInitiatorSide() throws {
        let file = try FixtureLoader.load(NoisePublicFile.self, path: "secure_channel/noise_ik_public.json")
        XCTAssertFalse(file.vectors.isEmpty)
        XCTAssertTrue(file.vectors.contains { $0.handshake_hash_hex != nil }, "no vector pins the handshake hash")

        for vector in file.vectors {
            let handshake = try InitiatorHandshake(
                staticKey: X25519KeyPair(privateKey: bytes(vector.initiator_static_private_hex)),
                remoteStatic: bytes(vector.responder_static_public_hex),
                prologue: bytes(vector.prologue_hex),
                ephemeral: X25519KeyPair(privateKey: bytes(vector.initiator_ephemeral_private_hex))
            )
            let transport = vector.messages.dropFirst(2)
            XCTAssertGreaterThanOrEqual(transport.count, 2, vector.name)

            let first = vector.messages[0]
            XCTAssertEqual(
                try handshake.writeMessage1(payload: bytes(first.payload_hex)).hexString,
                first.ciphertext_hex,
                vector.name
            )
            let second = vector.messages[1]
            XCTAssertEqual(
                try handshake.readMessage2(bytes(second.ciphertext_hex)).hexString,
                second.payload_hex,
                vector.name
            )
            var ciphers = try handshake.takeTransportCiphers()
            XCTAssertThrowsError(try handshake.takeTransportCiphers(), "one handshake must feed one channel only")
            if let expectedHash = vector.handshake_hash_hex {
                XCTAssertEqual(ciphers.handshakeHash.hexString, expectedHash, vector.name)
            }

            for (index, message) in transport.enumerated() {
                let label = "\(vector.name) transport message \(index)"
                if index.isMultiple(of: 2) {
                    let sealed = try ciphers.send.encrypt(associatedData: Data(), plaintext: bytes(message.payload_hex))
                    XCTAssertEqual(sealed.hexString, message.ciphertext_hex, label)
                } else {
                    let opened = try ciphers.receive.decrypt(
                        associatedData: Data(), ciphertext: bytes(message.ciphertext_hex)
                    )
                    XCTAssertEqual(opened.hexString, message.payload_hex, label)
                }
            }
        }
    }

    func testPrologueVectorsMatchByteForByte() throws {
        let file = try loadHandshakes()
        XCTAssertFalse(file.prologues.isEmpty)
        for prologueCase in file.prologues {
            let built = try prologue(
                purpose: prologueCase.purpose, agentId: prologueCase.agent_id, sessionId: prologueCase.session_id
            )
            XCTAssertEqual(built.hexString, prologueCase.prologue_hex, prologueCase.name)
        }
    }

    func testHandshakeVectorsGiveTheSameMessagesHashAndRecords() throws {
        let file = try loadHandshakes()
        XCTAssertFalse(file.handshakes.isEmpty)

        for handshake in file.handshakes {
            let device = try device(for: handshake, in: file)

            XCTAssertEqual(try device.start(hello: handshake.hello).hexString, handshake.message_1_hex, handshake.name)
            let message2 = try bytes(handshake.message_2_hex)
            let channel = try device.finish(message2: message2)
            assertRefused(try device.finish(message2: message2), "\(handshake.name): a second finish")
            XCTAssertEqual(channel.handshakeHash.hexString, handshake.handshake_hash_hex, handshake.name)

            XCTAssertEqual(Set(handshake.records.map(\.from)), ["device", "agent"], handshake.name)
            for record in handshake.records {
                let isPing = record.ping == true
                if record.from == "device", isPing {
                    XCTAssertEqual(try channel.ping().hexString, record.record_hex, handshake.name)
                } else if record.from == "device" {
                    let sealed = try channel.seal(bytes(try XCTUnwrap(record.message_hex)))
                    XCTAssertEqual(sealed.map(\.hexString), [record.record_hex], handshake.name)
                } else if isPing {
                    XCTAssertNil(try channel.open(bytes(record.record_hex)), handshake.name)
                    XCTAssertEqual(channel.recordsAcked, record.count, handshake.name)
                } else {
                    let opened = try channel.open(bytes(record.record_hex))
                    XCTAssertEqual(opened?.hexString, record.message_hex, handshake.name)
                }
            }
            XCTAssertEqual(
                channel.recordsSent, UInt64(handshake.records.filter { $0.from == "device" }.count), handshake.name
            )
        }
    }

    func testBadSecondMessagesAreRefusedAndTheHandshakeStaysFailed() throws {
        let file = try loadHandshakes()
        let base = try XCTUnwrap(file.handshakes.first { $0.name == file.rejected_message_2_handshake })
        XCTAssertFalse(file.rejected_message_2.isEmpty)

        for rejected in file.rejected_message_2 {
            let device = try device(for: base, in: file, agentPublicKeyHex: rejected.agent_static_public_hex)
            _ = try device.start(hello: base.hello)
            let bad = try bytes(rejected.message_2_hex)
            let good = try bytes(base.message_2_hex)

            assertRefused(try device.finish(message2: bad), rejected.name)
            assertRefused(try device.finish(message2: good), rejected.name)
        }
    }

    func testAKeyThatGivesTheAllZeroSecretIsRefusedInTheAnswerAndAsThePinnedKey() throws {
        let file = try loadHandshakes()
        let lowOrder = try FixtureLoader.load(LowOrderKeysFile.self, path: "secure_channel/low_order_keys.json")
        let base = try XCTUnwrap(file.handshakes.first { $0.name == lowOrder.handshake })
        XCTAssertFalse(lowOrder.keys.isEmpty)

        for key in lowOrder.keys {
            let answered = try device(for: base, in: file)
            _ = try answered.start(hello: base.hello)
            let answer = try bytes(key.message_2_hex)
            assertRefused(try answered.finish(message2: answer), key.name)

            let pinned = try device(for: base, in: file, agentPublicKeyHex: key.public_key_hex)
            assertRefused(try pinned.start(hello: base.hello), key.name)
        }
    }

    func testEachHandshakeUsesAFreshEphemeralKeyAndRefusesAnAnswerMadeForAnotherOne() throws {
        let file = try loadHandshakes()
        let handshake = try XCTUnwrap(file.handshakes.first)
        let first = try device(for: handshake, in: file, freshEphemeral: true)
        let second = try device(for: handshake, in: file, freshEphemeral: true)

        let firstMessage = try first.start(hello: handshake.hello).hexString

        XCTAssertNotEqual(try second.start(hello: handshake.hello).hexString, firstMessage)
        XCTAssertNotEqual(firstMessage, handshake.message_1_hex)
        let answerForAnotherKey = try bytes(handshake.message_2_hex)
        assertRefused(try first.finish(message2: answerForAnotherKey), handshake.name)
    }

    func testRecordStreamSealsToTheVectorRecordsAndOpensBackInOrder() throws {
        let file = try loadRecords()
        let sender = try recordChannel(file)
        let receiver = try recordChannel(file)
        XCTAssertFalse(file.stream.isEmpty)

        for streamCase in file.stream {
            if streamCase.ping == true {
                XCTAssertEqual(streamCase.records.map(\.kind), ["ping"], streamCase.name)
                let ping = try sender.ping()
                XCTAssertEqual(ping.hexString, streamCase.records.first?.record_hex, streamCase.name)
                XCTAssertNil(try receiver.open(ping), streamCase.name)
                continue
            }
            let message = try message(of: streamCase)
            let fragments = try SecureChannelWire.fragments(of: message)
            XCTAssertEqual(
                fragments.map { $0.first == 0 ? "final" : "more" }, streamCase.records.map(\.kind), streamCase.name
            )
            XCTAssertEqual(fragments.map { $0.count - 1 }, streamCase.records.map(\.body_len), streamCase.name)

            let sealed = try sender.seal(message)
            XCTAssertEqual(sealed.count, streamCase.records.count, streamCase.name)
            for (record, expected) in zip(sealed, streamCase.records) {
                if let hex = expected.record_hex {
                    XCTAssertEqual(record.hexString, hex, streamCase.name)
                } else {
                    let digest = Data(SHA256.hash(data: record)).hexString
                    XCTAssertEqual(digest, expected.record_sha256_hex, streamCase.name)
                }
            }

            let opened = try sealed.map { try receiver.open($0) }
            XCTAssertTrue(opened.dropLast().allSatisfy { $0 == nil }, streamCase.name)
            XCTAssertEqual(opened.last, message, streamCase.name)
        }
    }

    func testSharedLimitsEqualTheConstants() throws {
        XCTAssertEqual(try loadRecords().limits, [
            "max_record_len": SecureChannelWire.maxRecordLength,
            "max_fragment_body_len": SecureChannelWire.maxFragmentBodyLength,
            "max_message_len": SecureChannelWire.maxMessageLength,
        ])
    }

    func testTheFirstRecordOfAChannelIsOneCompleteMessage() throws {
        let file = try loadRecords()
        let channel = try recordChannel(file)
        let tooLongForOneRecord = Data(count: SecureChannelWire.maxFragmentBodyLength + 1)

        XCTAssertThrowsError(try channel.ping()) { XCTAssertTrue($0 is SecureChannelArgumentError) }
        XCTAssertThrowsError(try channel.seal(tooLongForOneRecord)) {
            XCTAssertTrue($0 is SecureChannelArgumentError)
        }

        // Neither refusal used a nonce or closed the channel.
        let first = try XCTUnwrap(file.stream.first)
        XCTAssertEqual(try channel.seal(try message(of: first)).map(\.hexString), [first.records.first?.record_hex])
    }

    func testDeviceNameVectorsCleanToANameTheHelloAccepts() throws {
        let file = try loadHandshakes()
        XCTAssertFalse(file.device_names.isEmpty)
        for nameCase in file.device_names {
            let clean = DeviceHello.cleanName(nameCase.raw)

            XCTAssertEqual(clean, nameCase.clean, nameCase.name)
            XCTAssertNoThrow(try DeviceHello(name: clean).encoded(), nameCase.name)
        }
    }

    func testBadRecordsAreRefusedAndTheChannelStaysClosed() throws {
        let file = try loadRecords()
        XCTAssertFalse(file.rejected_records.isEmpty)
        // The record a new channel takes first. Where a refusal left the counter
        // at zero, only the failed state of the channel refuses it.
        let replayed = try XCTUnwrap(file.rejected_records.first { $0.name == "replayed" })
        let validFirstRecord = try record(try XCTUnwrap(replayed.records.first), in: file)

        for rejected in file.rejected_records {
            let channel = try recordChannel(
                file, maxMessageLength: rejected.max_message_len ?? SecureChannelWire.maxMessageLength
            )
            let wire = try rejected.records.map { try record($0, in: file) }
            XCTAssertLessThan(rejected.accepted_records, wire.count, rejected.name)

            for accepted in wire.prefix(rejected.accepted_records) {
                _ = try channel.open(accepted)
            }

            assertRefused(try channel.open(wire[rejected.accepted_records]), rejected.name)
            assertRefused(try channel.open(validFirstRecord), rejected.name)
            assertRefused(try channel.seal(Data()), rejected.name)
        }
    }
}
