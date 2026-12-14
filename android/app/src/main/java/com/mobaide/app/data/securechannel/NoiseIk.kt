package com.mobaide.app.data.securechannel

import com.google.crypto.tink.subtle.X25519
import java.nio.ByteBuffer
import java.security.GeneralSecurityException
import java.security.MessageDigest
import javax.crypto.Cipher
import javax.crypto.Mac
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec

/*
 * Noise_IK_25519_AESGCM_SHA256, the device side, from revision 34 of the Noise
 * specification. X25519 comes from Tink, because the platform has it only from
 * Android 13. A device never answers a handshake, so there is no responder.
 */

const val DH_LEN = 32
const val TAG_LEN = 16
const val MAX_NOISE_MESSAGE_LEN = 65535

private const val HASH_LEN = 32
private const val MESSAGE_1_MIN_LEN = DH_LEN + DH_LEN + TAG_LEN + TAG_LEN
private const val MESSAGE_2_MIN_LEN = DH_LEN + TAG_LEN
private const val PROTOCOL_NAME = "Noise_IK_25519_AESGCM_SHA256"
private val EMPTY = ByteArray(0)

/** A handshake message or a record failed a check. The connection must close. */
class NoiseException(message: String) : Exception(message)

/** An X25519 key pair as raw 32-byte values. It never prints its private part. */
class X25519KeyPair private constructor(
    private val privateKey: ByteArray,
    val publicKey: ByteArray,
) {
    /** For the key store only. */
    fun privateKeyBytes(): ByteArray = privateKey.copyOf()

    internal fun agree(peerPublicKey: ByteArray): ByteArray {
        if (peerPublicKey.size != DH_LEN) throw NoiseException("public key has a wrong length")
        val shared = try {
            X25519.computeSharedSecret(privateKey, peerPublicKey)
        } catch (e: GeneralSecurityException) {
            throw NoiseException("key agreement failed")
        }
        if (MessageDigest.isEqual(shared, ByteArray(DH_LEN))) throw NoiseException("key agreement failed")
        return shared
    }

    override fun toString(): String = "X25519KeyPair"

    companion object {
        fun generate(): X25519KeyPair = fromPrivateKey(X25519.generatePrivateKey())

        fun fromPrivateKey(privateKey: ByteArray): X25519KeyPair {
            require(privateKey.size == DH_LEN) { "an X25519 private key has 32 bytes" }
            return X25519KeyPair(privateKey.copyOf(), X25519.publicFromPrivate(privateKey))
        }
    }
}

private fun sha256(vararg parts: ByteArray): ByteArray {
    val digest = MessageDigest.getInstance("SHA-256")
    parts.forEach(digest::update)
    return digest.digest()
}

internal fun hmacSha256(key: ByteArray, vararg parts: ByteArray): ByteArray {
    val mac = Mac.getInstance("HmacSHA256")
    mac.init(SecretKeySpec(key, "HmacSHA256"))
    parts.forEach(mac::update)
    return mac.doFinal()
}

private fun hkdf2(chainingKey: ByteArray, inputKeyMaterial: ByteArray): Pair<ByteArray, ByteArray> {
    val tempKey = hmacSha256(chainingKey, inputKeyMaterial)
    val out1 = hmacSha256(tempKey, byteArrayOf(1))
    val out2 = hmacSha256(tempKey, out1, byteArrayOf(2))
    return out1 to out2
}

/**
 * One direction of AES-256-GCM with the Noise counter as the nonce. Not
 * thread-safe: two calls at one time can use one nonce. [SecureChannel] holds
 * a lock for each direction.
 */
internal class CipherState(key: ByteArray? = null) {
    private val key: SecretKeySpec? = key?.let { SecretKeySpec(it, "AES") }
    private val cipher: Cipher? = key?.let { Cipher.getInstance("AES/GCM/NoPadding") }
    private var nonce = 0L

    private fun start(mode: Int, associatedData: ByteArray): Cipher {
        val cipher = cipher ?: throw NoiseException("cipher has no key")
        // The specification reserves the highest nonce value; a Long ends long before it.
        if (nonce == Long.MAX_VALUE) throw NoiseException("nonce space is used up")
        val iv = ByteBuffer.allocate(12).putInt(0).putLong(nonce).array()
        cipher.init(mode, key, GCMParameterSpec(TAG_LEN * 8, iv))
        cipher.updateAAD(associatedData)
        return cipher
    }

    fun encrypt(associatedData: ByteArray, plaintext: ByteArray): ByteArray {
        val ciphertext = start(Cipher.ENCRYPT_MODE, associatedData).doFinal(plaintext)
        nonce++
        return ciphertext
    }

    fun decrypt(associatedData: ByteArray, ciphertext: ByteArray): ByteArray {
        val plaintext = try {
            start(Cipher.DECRYPT_MODE, associatedData).doFinal(ciphertext)
        } catch (e: GeneralSecurityException) {
            throw NoiseException("message failed authentication")
        }
        nonce++
        return plaintext
    }
}

private class SymmetricState {
    var hash: ByteArray = PROTOCOL_NAME.toByteArray(Charsets.US_ASCII).copyOf(HASH_LEN)
        private set
    private var chainingKey: ByteArray = hash
    private var cipher = CipherState()

    fun mixKey(inputKeyMaterial: ByteArray) {
        val (nextChainingKey, key) = hkdf2(chainingKey, inputKeyMaterial)
        chainingKey = nextChainingKey
        cipher = CipherState(key)
    }

    fun mixHash(data: ByteArray) {
        hash = sha256(hash, data)
    }

    fun encryptAndHash(plaintext: ByteArray): ByteArray =
        cipher.encrypt(hash, plaintext).also(::mixHash)

    fun decryptAndHash(ciphertext: ByteArray): ByteArray =
        cipher.decrypt(hash, ciphertext).also { mixHash(ciphertext) }

    fun split(): Pair<CipherState, CipherState> {
        val (key1, key2) = hkdf2(chainingKey, EMPTY)
        return CipherState(key1) to CipherState(key2)
    }
}

/** The ciphers and the channel binding value of a finished handshake. */
internal class TransportCiphers(
    val send: CipherState,
    val receive: CipherState,
    val handshakeHash: ByteArray,
)

/**
 * The initiator of pattern IK. [ephemeral] exists for test vectors only:
 * production code never passes it. Not thread-safe.
 */
internal class InitiatorHandshake(
    private val staticKey: X25519KeyPair,
    private val remoteStatic: ByteArray,
    prologue: ByteArray,
    ephemeral: X25519KeyPair? = null,
) {
    private enum class Step { START, SENT, DONE, FAILED }

    private val state = SymmetricState()
    private val ephemeral = ephemeral ?: X25519KeyPair.generate()
    private var step = Step.START
    private var ciphers: TransportCiphers? = null

    init {
        require(remoteStatic.size == DH_LEN) { "an X25519 public key has 32 bytes" }
        state.mixHash(prologue)
        state.mixHash(remoteStatic)
    }

    /** A step that fails leaves the handshake unusable: the caller starts again. */
    private fun enter(expected: Step) {
        if (step != expected) throw NoiseException("handshake message out of order")
        step = Step.FAILED
    }

    fun writeMessage1(payload: ByteArray = EMPTY): ByteArray {
        require(payload.size <= MAX_NOISE_MESSAGE_LEN - MESSAGE_1_MIN_LEN) { "handshake payload is too long" }
        enter(Step.START)
        state.mixHash(ephemeral.publicKey)
        state.mixKey(ephemeral.agree(remoteStatic))
        val encryptedStatic = state.encryptAndHash(staticKey.publicKey)
        state.mixKey(staticKey.agree(remoteStatic))
        val encryptedPayload = state.encryptAndHash(payload)
        step = Step.SENT
        return ephemeral.publicKey + encryptedStatic + encryptedPayload
    }

    fun readMessage2(message: ByteArray): ByteArray {
        enter(Step.SENT)
        if (message.size !in MESSAGE_2_MIN_LEN..MAX_NOISE_MESSAGE_LEN) {
            throw NoiseException("handshake message has a wrong length")
        }
        val remoteEphemeral = message.copyOfRange(0, DH_LEN)
        state.mixHash(remoteEphemeral)
        state.mixKey(ephemeral.agree(remoteEphemeral))
        state.mixKey(staticKey.agree(remoteEphemeral))
        val payload = state.decryptAndHash(message.copyOfRange(DH_LEN, message.size))
        val (send, receive) = state.split()
        ciphers = TransportCiphers(send, receive, state.hash)
        step = Step.DONE
        return payload
    }

    /** Valid after the second message. */
    fun transportCiphers(): TransportCiphers =
        ciphers ?: throw NoiseException("handshake is not complete")
}
