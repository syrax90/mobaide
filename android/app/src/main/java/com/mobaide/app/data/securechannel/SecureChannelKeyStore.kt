package com.mobaide.app.data.securechannel

import android.content.Context
import android.content.SharedPreferences
import com.mobaide.app.data.auth.EncryptedPrefsFiles
import com.mobaide.app.data.auth.openEncryptedPrefs
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import okio.ByteString.Companion.decodeHex
import okio.ByteString.Companion.toByteString

/** The store holds a value that it cannot use, or a call would replace a pinned key. */
class SecureChannelKeyStoreException(message: String) : Exception(message)

/**
 * An approval ticket that this device holds for one agent, with the name of
 * the device that made it and the time it was stored (Unix milliseconds). It
 * never prints.
 */
@Serializable
class HeldTicket(val ticket: String, val approved_by: String, val stored_at: Long) {
    override fun toString(): String = "HeldTicket"
}

/**
 * The secure channel keys of this install: one device key for each signed-in
 * account, and the agent public keys pinned for that account. An approval
 * ticket for an agent is stored next to the pin of that agent.
 *
 * No backup holds the file, so a reinstall loses both kinds of key together.
 *
 * A lost key costs the user a new pairing at each computer, so this store never
 * deletes or replaces a key by itself; only [reset] and [deleteUnreadableFile]
 * delete. The constructor throws when the file cannot be opened. An invalid
 * stored value throws [SecureChannelKeyStoreException]: "cannot read" is never
 * "no key".
 */
class SecureChannelKeyStore(context: Context) {

    private val prefs: SharedPreferences =
        openEncryptedPrefs(context, EncryptedPrefsFiles.SECURE_CHANNEL, deleteWhenUnreadable = false)

    fun deviceKey(userId: String): X25519KeyPair? {
        val stored = prefs.getString(deviceKeyName(userId), null) ?: return null
        return X25519KeyPair.fromPrivateKey(decodeKey(stored, "device key"))
    }

    /** The write is synchronous: a key must be on disk before the app uses it. */
    fun getOrCreateDeviceKey(userId: String): X25519KeyPair = synchronized(WRITE_LOCK) {
        deviceKey(userId)?.let { return it }
        val fresh = X25519KeyPair.generate()
        save(deviceKeyName(userId), fresh.privateKeyBytes())
        fresh
    }

    fun pinnedAgentKey(userId: String, agentId: String): ByteArray? =
        prefs.getString(agentKeyName(userId, agentId), null)?.let { decodeKey(it, "pinned agent key") }

    /** Every pinned agent key of one account, by agent ID. */
    fun pinnedAgentKeys(userId: String): Map<String, ByteArray> {
        val prefix = agentKeyPrefix(userId)
        return prefs.all.entries
            .filter { it.key.startsWith(prefix) }
            .associate { (name, stored) ->
                name.removePrefix(prefix) to decodeKey(stored as? String ?: "", "pinned agent key")
            }
    }

    /**
     * Pins the key of a newly paired agent. Throws when a different key is
     * already pinned for it: only [replacePinnedAgentKey] changes a pin.
     * [ticket] is the approval ticket that came with the key: it is stored
     * also when the same key was pinned already.
     */
    fun pinAgentKey(userId: String, agentId: String, publicKey: ByteArray, ticket: HeldTicket? = null): Unit =
        synchronized(WRITE_LOCK) {
            require(publicKey.size == DH_LEN) { "an X25519 public key has 32 bytes" }
            val pinned = pinnedAgentKey(userId, agentId)
            if (pinned != null && !pinned.contentEquals(publicKey)) {
                throw SecureChannelKeyStoreException("a different key is pinned for this agent")
            }
            if (pinned == null || ticket != null) savePin(userId, agentId, publicKey, ticket, dropTicket = false)
        }

    /**
     * Call only after the user confirmed that they pair this computer again.
     * The ticket for the key that goes away is deleted: only [ticket] stays.
     */
    fun replacePinnedAgentKey(userId: String, agentId: String, publicKey: ByteArray, ticket: HeldTicket? = null): Unit =
        synchronized(WRITE_LOCK) {
            require(publicKey.size == DH_LEN) { "an X25519 public key has 32 bytes" }
            savePin(userId, agentId, publicKey, ticket, dropTicket = true)
        }

    fun unpinAgentKey(userId: String, agentId: String): Unit = synchronized(WRITE_LOCK) {
        prefs.edit().remove(agentKeyName(userId, agentId)).remove(ticketName(userId, agentId)).apply()
    }

    /**
     * The approval tickets of one account, by agent ID. A stored value that
     * does not parse counts as no ticket: a ticket is never a reason to block
     * the keys.
     */
    fun approvalTickets(userId: String): Map<String, HeldTicket> {
        val prefix = ticketPrefix(userId)
        return prefs.all.entries
            .filter { it.key.startsWith(prefix) }
            .mapNotNull { (name, stored) -> decodeTicket(stored)?.let { name.removePrefix(prefix) to it } }
            .toMap()
    }

    fun deleteApprovalTicket(userId: String, agentId: String): Unit = synchronized(WRITE_LOCK) {
        prefs.edit().remove(ticketName(userId, agentId)).apply()
    }

    /**
     * The IDs of the agents that have a pinned key under any account of this
     * install. The relay chooses the user ID of a sign-in, so "no pin for this
     * account" must never mean "plaintext is allowed" on its own.
     */
    fun agentIdsPinnedByAnyAccount(): Set<String> =
        prefs.all.keys
            .filter { it.startsWith(AGENT_KEY_NAME_START) }
            .mapTo(HashSet()) { it.substringAfterLast('\n') }

    /**
     * The key that each account of this install has pinned for one agent, by
     * user ID. A device keeps one key for an agent ID: a different key under
     * any account needs the user's answer before a pairing uses a new one.
     */
    fun pinnedKeysForAgent(agentId: String): Map<String, ByteArray> {
        val end = "\n" + checked(agentId)
        return prefs.all.entries
            .filter { it.key.startsWith(AGENT_KEY_NAME_START) && it.key.endsWith(end) }
            .associate { (name, stored) ->
                name.removePrefix(AGENT_KEY_NAME_START).removeSuffix(end) to
                    decodeKey(stored as? String ?: "", "pinned agent key")
            }
    }

    /**
     * Deletes the device key, every pinned agent key and every approval
     * ticket of one account. The write is synchronous and checked: an account
     * deletion must not leave keys behind.
     */
    fun deleteAccount(userId: String): Unit = synchronized(WRITE_LOCK) {
        val agentKeys = agentKeyPrefix(userId)
        val tickets = ticketPrefix(userId)
        val editor = prefs.edit().remove(deviceKeyName(userId))
        prefs.all.keys.filter { it.startsWith(agentKeys) || it.startsWith(tickets) }.forEach(editor::remove)
        if (!editor.commit()) throw SecureChannelKeyStoreException("the keys could not be deleted")
    }

    /**
     * Deletes every key of every account on this install. The device must then
     * be enrolled again at each computer. Call it only when the user asked for
     * it.
     */
    fun reset(): Unit = synchronized(WRITE_LOCK) {
        if (!prefs.edit().clear().commit()) throw SecureChannelKeyStoreException("the keys could not be deleted")
    }

    private fun save(name: String, key: ByteArray) {
        val saved = prefs.edit().putString(name, key.toByteString().hex()).commit()
        if (!saved) throw SecureChannelKeyStoreException("the key could not be saved")
    }

    // One write for both: a ticket is on disk only with the pin of its agent.
    private fun savePin(userId: String, agentId: String, key: ByteArray, ticket: HeldTicket?, dropTicket: Boolean) {
        val editor = prefs.edit().putString(agentKeyName(userId, agentId), key.toByteString().hex())
        when {
            ticket != null ->
                editor.putString(ticketName(userId, agentId), TICKET_JSON.encodeToString(HeldTicket.serializer(), ticket))
            dropTicket -> editor.remove(ticketName(userId, agentId))
        }
        if (!editor.commit()) throw SecureChannelKeyStoreException("the key could not be saved")
    }

    companion object {
        // One lock for the process: two store instances share one file.
        private val WRITE_LOCK = Any()

        /**
         * Deletes the key file when the constructor cannot open it and the user
         * asked to start again. A live instance would write its keys back: use
         * [reset] on it instead.
         */
        fun deleteUnreadableFile(context: Context): Unit = synchronized(WRITE_LOCK) {
            context.deleteSharedPreferences(EncryptedPrefsFiles.SECURE_CHANNEL)
        }

        // The line feed keeps the names of one account apart from another's.
        private const val AGENT_KEY_NAME_START = "agent_key\n"

        private fun deviceKeyName(userId: String) = "device_key\n${checked(userId)}"
        private fun agentKeyPrefix(userId: String) = "$AGENT_KEY_NAME_START${checked(userId)}\n"
        private fun agentKeyName(userId: String, agentId: String) = agentKeyPrefix(userId) + checked(agentId)
        private fun ticketPrefix(userId: String) = "ticket\n${checked(userId)}\n"
        private fun ticketName(userId: String, agentId: String) = ticketPrefix(userId) + checked(agentId)

        private val TICKET_JSON = Json { ignoreUnknownKeys = true }

        private fun decodeTicket(stored: Any?): HeldTicket? = try {
            TICKET_JSON.decodeFromString(HeldTicket.serializer(), stored as String)
        } catch (e: Exception) {
            null
        }

        private fun checked(id: String): String {
            require(id.isNotEmpty() && '\n' !in id) { "an ID is not empty and holds no line feed" }
            return id
        }

        private fun decodeKey(stored: String, what: String): ByteArray {
            val bytes = try {
                stored.decodeHex().toByteArray()
            } catch (e: IllegalArgumentException) {
                null
            }
            if (bytes?.size != DH_LEN) throw SecureChannelKeyStoreException("the stored $what is not valid")
            return bytes
        }
    }
}
