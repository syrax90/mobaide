package com.mobaide.app.data.auth

import android.content.Intent
import com.mobaide.app.BuildConfig
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import java.util.concurrent.atomic.AtomicReference

/**
 * Debug builds only: launch extras that sign in to a local test stack and enrol
 * with its agent. Held until the login screen and the agent list take them, so
 * the launch intent can arrive first. A manual sign-out discards them.
 */
object DevLoginHandoff {
    const val EXTRA_EMAIL = "com.mobaide.app.extra.DEV_LOGIN_EMAIL"
    const val EXTRA_PASSWORD = "com.mobaide.app.extra.DEV_LOGIN_PASSWORD"
    const val EXTRA_PAIRING_CODE = "com.mobaide.app.extra.DEV_PAIRING_CODE"

    data class Credentials(val email: String, val password: String)

    private val _pending = MutableStateFlow<Credentials?>(null)
    val pending: StateFlow<Credentials?> = _pending.asStateFlow()

    private val pendingPairingCode = AtomicReference<String?>(null)

    fun offer(intent: Intent?) {
        if (!BuildConfig.DEBUG || intent == null) return
        val email = intent.getStringExtra(EXTRA_EMAIL)?.takeIf { it.isNotBlank() }
        val password = intent.getStringExtra(EXTRA_PASSWORD)?.takeIf { it.isNotEmpty() }
        val pairingCode = intent.getStringExtra(EXTRA_PAIRING_CODE)?.takeIf { it.isNotBlank() }
        intent.removeExtra(EXTRA_EMAIL)
        intent.removeExtra(EXTRA_PASSWORD)
        intent.removeExtra(EXTRA_PAIRING_CODE)
        if (email != null && password != null) _pending.value = Credentials(email, password)
        if (pairingCode != null) pendingPairingCode.set(pairingCode)
    }

    fun discard() {
        _pending.value = null
        pendingPairingCode.set(null)
    }

    /** Hands the credentials to exactly one caller. */
    fun take(expected: Credentials): Boolean = _pending.compareAndSet(expected, null)

    /** The code that replaces a camera scan on an emulator, for exactly one caller. */
    fun takePairingCode(): String? = pendingPairingCode.getAndSet(null)
}
