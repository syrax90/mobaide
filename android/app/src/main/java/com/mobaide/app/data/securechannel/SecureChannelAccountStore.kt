package com.mobaide.app.data.securechannel

import android.content.Context
import android.content.SharedPreferences
import com.mobaide.app.data.auth.EncryptedPrefsFiles
import com.mobaide.app.data.auth.openEncryptedPrefs
import kotlinx.serialization.Serializable
import kotlinx.serialization.builtins.ListSerializer
import kotlinx.serialization.builtins.MapSerializer
import kotlinx.serialization.builtins.serializer
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement

/**
 * One order that did not reach its agent ("Secure channel order queue" in
 * PROTOCOL.md). [created_at] is in Unix milliseconds. It goes out again with
 * the same [request_id], so an order that the agent ran before its answer was
 * lost gets `409` and leaves the queue.
 */
@Serializable
data class QueuedOrder(
    val agent_id: String,
    val path: String,
    val body: JsonElement,
    val request_id: String,
    val created_at: Long,
)

/**
 * The secure channel state of each account that is not a key: the order
 * queue, the agents that wait for an approval ("Approval on the way") and the
 * reasons of refused approvals. It holds no secret and no ticket, but device
 * keys and device IDs, so it is an encrypted file too.
 *
 * An explicit sign-out and an account deletion delete an account's state
 * together with its keys (see [SecureChannelManager.deleteAccountKeys]).
 */
class SecureChannelAccountStore(open: () -> SharedPreferences) {

    constructor(context: Context) : this({ openEncryptedPrefs(context, EncryptedPrefsFiles.SECURE_CHANNEL_STATE) })

    // Opened at the first use, off the main thread.
    private val prefs by lazy(open)
    private val lock = Any()
    private val json = Json { ignoreUnknownKeys = true }
    private val ordersSerializer = ListSerializer(QueuedOrder.serializer())
    private val marksSerializer = MapSerializer(String.serializer(), String.serializer())

    /** The queue of the account. An entry that does not parse is dropped; the others stay. */
    fun orders(userId: String): List<QueuedOrder> = synchronized(lock) {
        val entries = read(ordersName(userId)) { json.parseToJsonElement(it) as? JsonArray }.orEmpty()
        entries.mapNotNull { entry ->
            try {
                json.decodeFromJsonElement(QueuedOrder.serializer(), entry)
            } catch (e: Exception) {
                null
            }
        }
    }

    /** Synchronous: an order must be on disk before it goes out, or the app can lose it. */
    fun saveOrders(userId: String, orders: List<QueuedOrder>): Unit = synchronized(lock) {
        val name = ordersName(userId)
        val editor = prefs.edit()
        if (orders.isEmpty()) editor.remove(name) else editor.putString(name, json.encodeToString(ordersSerializer, orders))
        if (!editor.commit()) throw IllegalStateException("the order queue could not be written")
    }

    /** Agent ID → the name of the device whose approval has not reached that agent yet. */
    fun approvalMarks(userId: String): Map<String, String> = synchronized(lock) {
        read(marksName(userId)) { json.decodeFromString(marksSerializer, it) }.orEmpty()
    }

    fun saveApprovalMarks(userId: String, marks: Map<String, String>): Unit = synchronized(lock) {
        val name = marksName(userId)
        val editor = prefs.edit()
        if (marks.isEmpty()) editor.remove(name) else editor.putString(name, json.encodeToString(marksSerializer, marks))
        editor.apply()
    }

    /** Agent ID → the reason code of the open result `approval_refused` for the ticket of this device. */
    fun approvalRefusals(userId: String): Map<String, String> = synchronized(lock) {
        read(refusalsName(userId)) { json.decodeFromString(marksSerializer, it) }.orEmpty()
    }

    /** Only the reason code goes to disk, never the ticket. */
    fun saveApprovalRefusals(userId: String, reasons: Map<String, String>): Unit = synchronized(lock) {
        val name = refusalsName(userId)
        val editor = prefs.edit()
        if (reasons.isEmpty()) editor.remove(name) else editor.putString(name, json.encodeToString(marksSerializer, reasons))
        editor.apply()
    }

    /** Synchronous: a sign-out must not leave an account's orders behind. */
    fun deleteAccount(userId: String): Boolean = synchronized(lock) {
        prefs.edit().remove(ordersName(userId)).remove(marksName(userId)).remove(refusalsName(userId)).commit()
    }

    // A value that does not parse is dropped: the queue can lose an order, never block the app.
    private fun <T> read(name: String, decode: (String) -> T): T? {
        val stored = prefs.getString(name, null) ?: return null
        return try {
            decode(stored)
        } catch (e: Exception) {
            null
        }
    }

    private companion object {
        // The line feed keeps the names of one account apart from another's.
        fun ordersName(userId: String) = "orders\n" + checked(userId)
        fun marksName(userId: String) = "approvals\n" + checked(userId)
        fun refusalsName(userId: String) = "refusals\n" + checked(userId)

        fun checked(id: String): String {
            require(id.isNotEmpty() && '\n' !in id) { "an ID is not empty and holds no line feed" }
            return id
        }
    }
}
