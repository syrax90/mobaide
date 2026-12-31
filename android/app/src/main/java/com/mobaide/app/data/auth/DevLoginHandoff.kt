package com.mobaide.app.data.auth

import android.content.Intent
import com.mobaide.app.BuildConfig
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/**
 * Debug builds only: `tests/e2e/manual_stack.py` launches the app with these
 * extras to sign in to its throwaway stack and to enrol with its computer (iOS
 * reads the same values from launch arguments). The credentials are held in
 * memory until the login screen consumes them, so it works whether that screen
 * exists before or after the launch intent arrives. The enrolment code waits
 * for `DevEnrolment` in the same way.
 * A manual sign-out discards both, so signing out stays signed out even when the
 * app started signed in and the login screen first appears only then.
 */
object DevLoginHandoff {
    const val EXTRA_EMAIL = "com.mobaide.app.extra.DEV_LOGIN_EMAIL"
    const val EXTRA_PASSWORD = "com.mobaide.app.extra.DEV_LOGIN_PASSWORD"
    const val EXTRA_ENROL_CODE = "com.mobaide.app.extra.DEV_ENROL_CODE"

    data class Credentials(val email: String, val password: String)

    private val _pending = MutableStateFlow<Credentials?>(null)
    val pending: StateFlow<Credentials?> = _pending.asStateFlow()

    private val _enrolCode = MutableStateFlow<String?>(null)
    val enrolCode: StateFlow<String?> = _enrolCode.asStateFlow()

    fun offer(intent: Intent?) {
        if (!BuildConfig.DEBUG || intent == null) return
        val email = intent.getStringExtra(EXTRA_EMAIL)?.takeIf { it.isNotBlank() }
        val password = intent.getStringExtra(EXTRA_PASSWORD)?.takeIf { it.isNotEmpty() }
        intent.removeExtra(EXTRA_EMAIL)
        intent.removeExtra(EXTRA_PASSWORD)
        intent.getStringExtra(EXTRA_ENROL_CODE)?.takeIf { it.isNotBlank() }?.let { _enrolCode.value = it }
        intent.removeExtra(EXTRA_ENROL_CODE)
        if (email != null && password != null) _pending.value = Credentials(email, password)
    }

    fun discard() {
        _pending.value = null
        _enrolCode.value = null
    }

    /** Hands the credentials to exactly one caller. */
    fun take(expected: Credentials): Boolean = _pending.compareAndSet(expected, null)

    /** Hands the code to exactly one caller: it works once. */
    fun takeEnrolCode(expected: String): Boolean = _enrolCode.compareAndSet(expected, null)
}
