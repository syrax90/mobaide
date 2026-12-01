package com.mobaide.app.data.securechannel

import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec
import java.security.MessageDigest

/**
 * The agent side of a secure connection, for tests only. The app is only the
 * device side, so the tests of the connection classes need this to answer a
 * handshake. [TestAgentTest] checks it against the shared handshake vectors.
 */
internal class TestAgent(val staticKey: X25519KeyPair = X25519KeyPair.generate()) {

    val publicKey: ByteArray get() = staticKey.publicKey

    /** The agent's end of the channel, after [answer]. */
    lateinit var channel: SecureChannel
        private set

    /** The device public key that the first handshake message proved. */
    lateinit var deviceKey: ByteArray
        private set

    /** The second handshake message for [message1]. Throws [NoiseException] when the message is not for this agent. */
    fun answer(
        message1: ByteArray,
        prologue: ByteArray,
        ephemeral: X25519KeyPair = X25519KeyPair.generate(),
    ): ByteArray {
        if (message1.size < 96) throw NoiseException("the first handshake message is too short")
        var hash = "Noise_IK_25519_AESGCM_SHA256".toByteArray(Charsets.US_ASCII).copyOf(32)
        var chainingKey = hash
        var key = ByteArray(0)
        fun mixHash(data: ByteArray) {
            hash = sha256(hash + data)
        }
        fun mixKey(input: ByteArray) {
            val (next, cipherKey) = hkdf2(chainingKey, input)
            chainingKey = next
            key = cipherKey
        }
        fun decryptAndHash(ciphertext: ByteArray): ByteArray =
            CipherState(key).decrypt(hash, ciphertext).also { mixHash(ciphertext) }

        mixHash(prologue)
        mixHash(staticKey.publicKey)
        val deviceEphemeral = message1.copyOfRange(0, 32)
        mixHash(deviceEphemeral)
        mixKey(staticKey.agree(deviceEphemeral))
        val deviceStatic = decryptAndHash(message1.copyOfRange(32, 80))
        mixKey(staticKey.agree(deviceStatic))
        decryptAndHash(message1.copyOfRange(80, message1.size))

        mixHash(ephemeral.publicKey)
        mixKey(ephemeral.agree(deviceEphemeral))
        mixKey(ephemeral.agree(deviceStatic))
        val tag = CipherState(key).encrypt(hash, ByteArray(0))
        mixHash(tag)

        val (deviceSends, agentSends) = hkdf2(chainingKey, ByteArray(0))
        channel = SecureChannel(CipherState(agentSends), CipherState(deviceSends), hash)
        deviceKey = deviceStatic
        return ephemeral.publicKey + tag
    }

    /** The records of one message from the agent. */
    fun seal(message: String): List<ByteArray> = channel.seal(message.toByteArray(Charsets.UTF_8))

    /** The message that a record of the device completes, as text; null for a ping or a fragment. */
    fun open(record: ByteArray): String? = channel.open(record)?.toString(Charsets.UTF_8)

    private fun sha256(data: ByteArray): ByteArray = MessageDigest.getInstance("SHA-256").digest(data)

    private fun hmac(key: ByteArray, data: ByteArray): ByteArray =
        Mac.getInstance("HmacSHA256").apply { init(SecretKeySpec(key, "HmacSHA256")) }.doFinal(data)

    private fun hkdf2(chainingKey: ByteArray, input: ByteArray): Pair<ByteArray, ByteArray> {
        val tempKey = hmac(chainingKey, input)
        val first = hmac(tempKey, byteArrayOf(1))
        return first to hmac(tempKey, first + byteArrayOf(2))
    }
}
