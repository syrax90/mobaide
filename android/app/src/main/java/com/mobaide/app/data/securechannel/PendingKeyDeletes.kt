package com.mobaide.app.data.securechannel

import android.content.Context

/**
 * The accounts whose keys an account deletion must still delete. The marker is
 * written before the delete and removed after it, so a delete that failed or
 * was cut short finishes at the next start, before any key is made or used.
 */
interface PendingKeyDeletes {
    fun pending(): Set<String>

    /** False when the marker could not be written. */
    fun add(userId: String): Boolean

    /** False when the marker could not be removed. */
    fun remove(userId: String): Boolean
}

class InMemoryPendingKeyDeletes : PendingKeyDeletes {
    private val users = HashSet<String>()

    override fun pending(): Set<String> = synchronized(users) { users.toSet() }

    override fun add(userId: String): Boolean = synchronized(users) { users.add(userId); true }

    override fun remove(userId: String): Boolean = synchronized(users) { users.remove(userId); true }
}

/**
 * Plain preferences, apart from the key file: the marker must be writable
 * when the key file cannot be opened. It holds user IDs and no key.
 */
class PrefsPendingKeyDeletes(context: Context) : PendingKeyDeletes {
    private val prefs = context.getSharedPreferences(FILE_NAME, Context.MODE_PRIVATE)

    override fun pending(): Set<String> = prefs.getStringSet(KEY_USERS, emptySet()).orEmpty().toSet()

    override fun add(userId: String): Boolean =
        prefs.edit().putStringSet(KEY_USERS, pending() + userId).commit()

    override fun remove(userId: String): Boolean =
        prefs.edit().putStringSet(KEY_USERS, pending() - userId).commit()

    companion object {
        const val FILE_NAME = "mobaide_secure_channel_deletes"
        private const val KEY_USERS = "users"
    }
}
