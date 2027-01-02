package com.mobaide.app.data.securechannel

import com.mobaide.app.testing.ProtocolFixtures
import com.mobaide.app.testing.toFixtureHex
import java.security.MessageDigest
import kotlinx.serialization.Serializable
import okio.ByteString.Companion.decodeHex
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The Android arm of `tests/protocol_fixtures/secure_channel/` (PROTOCOL.md
 * "proto-v8"), shared with the agent, iOS and web. The app is only the device
 * side of a handshake, so `rejected_message_1` does not run here. Every key
 * comes from the fixtures or is made at run time.
 */
class SecureChannelVectorTest {

    @Serializable
    private data class PublicFile(val vectors: List<PublicVector>)

    @Serializable
    private data class PublicVector(
        val name: String,
        val prologue_hex: String,
        val initiator_static_private_hex: String,
        val initiator_ephemeral_private_hex: String,
        val responder_static_public_hex: String,
        val handshake_hash_hex: String? = null,
        val messages: List<PublicMessage>,
    )

    @Serializable
    private data class PublicMessage(val payload_hex: String, val ciphertext_hex: String)

    @Serializable
    private data class HandshakeFile(
        val keys: Map<String, String>,
        val prologues: List<PrologueCase>,
        val handshakes: List<HandshakeCase>,
        val rejected_message_2_handshake: String,
        val rejected_message_2: List<RejectedMessage2>,
        val device_names: List<DeviceNameCase>,
    )

    @Serializable
    private data class DeviceNameCase(val name: String, val raw: String, val clean: String)

    @Serializable
    private data class PrologueCase(
        val name: String,
        val purpose: Int,
        val agent_id: String,
        val session_id: String,
        val prologue_hex: String,
    )

    @Serializable
    private data class Hello(val name: String, val platform: String)

    @Serializable
    private data class HandshakeCase(
        val name: String,
        val purpose: Int,
        val agent_id: String,
        val session_id: String,
        val device_hello: Hello,
        val message_1_hex: String,
        val message_2_hex: String,
        val handshake_hash_hex: String,
        val records: List<HandshakeRecord>,
    )

    @Serializable
    private data class HandshakeRecord(
        val from: String,
        val record_hex: String,
        val message_hex: String? = null,
        val ping: Boolean = false,
        val count: Long? = null,
    )

    @Serializable
    private data class RejectedMessage2(
        val name: String,
        val message_2_hex: String,
        val agent_static_public_hex: String? = null,
    )

    @Serializable
    private data class LowOrderKeysFile(val handshake: String, val keys: List<LowOrderKey>)

    @Serializable
    private data class LowOrderKey(val name: String, val public_key_hex: String, val message_2_hex: String)

    @Serializable
    private data class RecordsFile(
        val limits: Map<String, Int>,
        val key_hex: String,
        val stream: List<StreamCase>,
        val rejected_records: List<RejectedRecords>,
        val blobs: Map<String, String>,
    )

    @Serializable
    private data class StreamCase(
        val name: String,
        val ping: Boolean = false,
        val message_hex: String? = null,
        val message_pattern: String? = null,
        val message_len: Int? = null,
        val records: List<StreamRecord>,
    )

    @Serializable
    private data class StreamRecord(
        val kind: String,
        val body_len: Int,
        val record_hex: String? = null,
        val record_sha256_hex: String? = null,
    )

    @Serializable
    private data class RejectedRecords(
        val name: String,
        val records: List<RecordSource>,
        val accepted_records: Int,
        val max_message_len: Int? = null,
    )

    @Serializable
    private data class RecordSource(
        val hex: String? = null,
        val blob: String? = null,
        val zero_bytes: Int? = null,
    )

    private val handshakeFile: HandshakeFile = ProtocolFixtures.load("secure_channel/handshake.json")
    private val recordsFile: RecordsFile = ProtocolFixtures.load("secure_channel/records.json")

    private fun String.bytes(): ByteArray = decodeHex().toByteArray()

    private fun key(name: String): X25519KeyPair =
        X25519KeyPair.fromPrivateKey(handshakeFile.keys.getValue("${name}_private_hex").bytes())

    private fun prologue(purpose: Int, agentId: String, sessionId: String): ByteArray =
        buildPrologue(Purpose.entries.single { it.value == purpose }, agentId, sessionId)

    private fun device(
        case: HandshakeCase,
        agentPublicKeyHex: String? = null,
        ephemeral: X25519KeyPair? = key("device_ephemeral"),
    ) = DeviceHandshake(
        deviceKey = key("device_static"),
        agentPublicKey = (agentPublicKeyHex ?: handshakeFile.keys.getValue("agent_static_public_hex")).bytes(),
        prologue = prologue(case.purpose, case.agent_id, case.session_id),
        ephemeral = ephemeral,
    )

    private fun HandshakeCase.hello() = DeviceHello(device_hello.name, device_hello.platform)

    /** Both directions use the record key, so one channel can open what another sealed. */
    private fun recordChannel(maxMessageLen: Int = MAX_MESSAGE_LEN): SecureChannel {
        val recordKey = recordsFile.key_hex.bytes()
        return SecureChannel(CipherState(recordKey), CipherState(recordKey), ByteArray(0), maxMessageLen)
    }

    private fun StreamCase.message(): ByteArray = message_hex?.bytes() ?: run {
        assertEquals(name, "index_mod_251", message_pattern)
        ByteArray(message_len!!) { (it % 251).toByte() }
    }

    private fun RecordSource.bytes(): ByteArray = when {
        hex != null -> hex.bytes()
        blob != null -> recordsFile.blobs.getValue("${blob}_hex").bytes()
        else -> ByteArray(zero_bytes!!)
    }

    private fun sha256Hex(bytes: ByteArray): String =
        MessageDigest.getInstance("SHA-256").digest(bytes).toFixtureHex()

    @Test
    fun publicNoiseVectors_passOnTheInitiatorSide() {
        val file: PublicFile = ProtocolFixtures.load("secure_channel/noise_ik_public.json")
        assertTrue(file.vectors.isNotEmpty())
        assertTrue("no vector pins the handshake hash", file.vectors.any { it.handshake_hash_hex != null })
        val noAssociatedData = ByteArray(0)

        for (vector in file.vectors) {
            val handshake = InitiatorHandshake(
                staticKey = X25519KeyPair.fromPrivateKey(vector.initiator_static_private_hex.bytes()),
                remoteStatic = vector.responder_static_public_hex.bytes(),
                prologue = vector.prologue_hex.bytes(),
                ephemeral = X25519KeyPair.fromPrivateKey(vector.initiator_ephemeral_private_hex.bytes()),
            )
            val (first, second) = vector.messages
            val transport = vector.messages.drop(2)
            assertTrue("${vector.name} has no transport messages in both directions", transport.size >= 2)

            val message1 = handshake.writeMessage1(first.payload_hex.bytes())
            assertEquals(vector.name, first.ciphertext_hex, message1.toFixtureHex())
            val payload2 = handshake.readMessage2(second.ciphertext_hex.bytes())
            assertEquals(vector.name, second.payload_hex, payload2.toFixtureHex())
            val ciphers = handshake.transportCiphers()
            vector.handshake_hash_hex?.let { assertEquals(vector.name, it, ciphers.handshakeHash.toFixtureHex()) }

            transport.forEachIndexed { index, message ->
                val label = "${vector.name} transport message $index"
                if (index % 2 == 0) {
                    val sealed = ciphers.send.encrypt(noAssociatedData, message.payload_hex.bytes())
                    assertEquals(label, message.ciphertext_hex, sealed.toFixtureHex())
                } else {
                    val opened = ciphers.receive.decrypt(noAssociatedData, message.ciphertext_hex.bytes())
                    assertEquals(label, message.payload_hex, opened.toFixtureHex())
                }
            }
        }
    }

    @Test
    fun prologueVectors_matchByteForByte() {
        assertTrue(handshakeFile.prologues.isNotEmpty())
        for (case in handshakeFile.prologues) {
            assertEquals(
                case.name,
                case.prologue_hex,
                prologue(case.purpose, case.agent_id, case.session_id).toFixtureHex(),
            )
        }
    }

    @Test
    fun handshakeVectors_giveTheSameMessagesHashAndRecords() {
        assertTrue(handshakeFile.handshakes.isNotEmpty())
        for (case in handshakeFile.handshakes) {
            val device = device(case)

            assertEquals(case.name, case.message_1_hex, device.start(case.hello()).toFixtureHex())
            val channel = device.finish(case.message_2_hex.bytes())
            assertEquals(case.name, case.handshake_hash_hex, channel.handshakeHash.toFixtureHex())

            assertEquals(
                "${case.name} must carry records of both sides",
                setOf("device", "agent"),
                case.records.map { it.from }.toSet(),
            )
            for (record in case.records) {
                when {
                    record.from == "device" && record.ping ->
                        assertEquals(case.name, record.record_hex, channel.ping().toFixtureHex())
                    record.from == "device" -> {
                        val sealed = channel.seal(record.message_hex!!.bytes()).map { it.toFixtureHex() }
                        assertEquals(case.name, listOf(record.record_hex), sealed)
                    }
                    record.ping -> {
                        assertNull(case.name, channel.open(record.record_hex.bytes()))
                        assertEquals(case.name, record.count, channel.recordsAcked)
                    }
                    else -> {
                        val opened = channel.open(record.record_hex.bytes())
                        assertEquals(case.name, record.message_hex, opened?.toFixtureHex())
                    }
                }
            }
            assertEquals(case.name, case.records.count { it.from == "device" }.toLong(), channel.recordsSent)
        }
    }

    @Test
    fun badSecondMessages_areRefused_andTheHandshakeStaysFailed() {
        val base = handshakeFile.handshakes.single { it.name == handshakeFile.rejected_message_2_handshake }
        assertTrue(handshakeFile.rejected_message_2.isNotEmpty())

        for (case in handshakeFile.rejected_message_2) {
            val device = device(base, agentPublicKeyHex = case.agent_static_public_hex)
            device.start(base.hello())

            assertThrows(case.name, NoiseException::class.java) { device.finish(case.message_2_hex.bytes()) }
            assertThrows(case.name, NoiseException::class.java) { device.finish(base.message_2_hex.bytes()) }
        }
    }

    @Test
    fun aKeyThatGivesTheAllZeroSecret_isRefusedInTheAnswer_andAsThePinnedKey() {
        val file: LowOrderKeysFile = ProtocolFixtures.load("secure_channel/low_order_keys.json")
        val base = handshakeFile.handshakes.single { it.name == file.handshake }
        assertTrue(file.keys.isNotEmpty())

        for (case in file.keys) {
            val device = device(base)
            device.start(base.hello())
            assertThrows(case.name, NoiseException::class.java) { device.finish(case.message_2_hex.bytes()) }

            val pinned = device(base, agentPublicKeyHex = case.public_key_hex)
            assertThrows(case.name, NoiseException::class.java) { pinned.start(base.hello()) }
        }
    }

    @Test
    fun eachHandshake_usesAFreshEphemeralKey_andRefusesAnAnswerMadeForAnotherOne() {
        val case = handshakeFile.handshakes.first()
        val first = device(case, ephemeral = null)
        val second = device(case, ephemeral = null)

        val firstMessage = first.start(case.hello()).toFixtureHex()

        assertNotEquals(firstMessage, second.start(case.hello()).toFixtureHex())
        assertNotEquals(case.message_1_hex, firstMessage)
        assertThrows(NoiseException::class.java) { first.finish(case.message_2_hex.bytes()) }
    }

    @Test
    fun recordStream_sealsToTheVectorRecords_andOpensBackInOrder() {
        val sender = recordChannel()
        val receiver = recordChannel()
        assertTrue(recordsFile.stream.isNotEmpty())

        for (case in recordsFile.stream) {
            if (case.ping) {
                assertEquals(case.name, listOf("ping" to 8), case.records.map { it.kind to it.body_len })
                val ping = sender.ping()
                assertEquals(case.name, case.records.single().record_hex, ping.toFixtureHex())
                assertNull(case.name, receiver.open(ping))
                continue
            }
            val message = case.message()
            assertEquals(
                case.name,
                case.records.map { it.kind to it.body_len },
                fragmentMessage(message).map { (if (it[0].toInt() == 0) "final" else "more") to it.size - 1 },
            )

            val sealed = sender.seal(message)
            assertEquals(case.name, case.records.size, sealed.size)
            sealed.zip(case.records).forEach { (record, expected) ->
                if (expected.record_hex != null) {
                    assertEquals(case.name, expected.record_hex, record.toFixtureHex())
                } else {
                    assertEquals(case.name, expected.record_sha256_hex, sha256Hex(record))
                }
            }

            val opened = sealed.map { receiver.open(it) }
            assertTrue(case.name, opened.dropLast(1).all { it == null })
            assertArrayEquals(case.name, message, opened.last())
        }
    }

    @Test
    fun sharedLimits_equalTheConstants() {
        assertEquals(
            mapOf(
                "max_record_len" to MAX_RECORD_LEN,
                "max_fragment_body_len" to MAX_FRAGMENT_BODY_LEN,
                "max_message_len" to MAX_MESSAGE_LEN,
            ),
            recordsFile.limits,
        )
    }

    @Test
    fun theFirstRecordOfAChannel_isOneCompleteMessage() {
        val channel = recordChannel()

        assertThrows(IllegalArgumentException::class.java) { channel.ping() }
        assertThrows(IllegalArgumentException::class.java) { channel.seal(ByteArray(MAX_FRAGMENT_BODY_LEN + 1)) }

        // Neither refusal used a nonce or closed the channel.
        val first = recordsFile.stream.first()
        assertEquals(
            listOf(first.records.single().record_hex),
            channel.seal(first.message()).map { it.toFixtureHex() },
        )
    }

    @Test
    fun deviceNameVectors_cleanToANameTheHelloAccepts() {
        assertTrue(handshakeFile.device_names.isNotEmpty())
        for (case in handshakeFile.device_names) {
            val clean = cleanDeviceName(case.raw)

            assertEquals(case.name, case.clean, clean)
            DeviceHello(clean).encode()
        }
    }

    @Test
    fun badRecords_areRefused_andTheChannelStaysClosed() {
        // The record a new channel takes first. Where a refusal left the counter
        // at zero, only the failed state of the channel refuses it.
        val validFirstRecord = recordsFile.rejected_records.single { it.name == "replayed" }.records.first().bytes()
        assertTrue(recordsFile.rejected_records.isNotEmpty())

        for (case in recordsFile.rejected_records) {
            val channel = recordChannel(case.max_message_len ?: MAX_MESSAGE_LEN)
            val wire = case.records.map { it.bytes() }
            assertTrue(case.name, case.accepted_records < wire.size)

            wire.take(case.accepted_records).forEach { channel.open(it) }

            assertThrows(case.name, NoiseException::class.java) { channel.open(wire[case.accepted_records]) }
            assertThrows(case.name, NoiseException::class.java) { channel.open(validFirstRecord) }
            assertThrows(case.name, NoiseException::class.java) { channel.seal(ByteArray(0)) }
        }
    }
}
