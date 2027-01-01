package com.mobaide.app.ui.securechannel

import android.util.Log
import com.mobaide.app.BuildConfig
import com.mobaide.app.data.auth.DevLoginHandoff
import com.mobaide.app.data.auth.SessionManager
import com.mobaide.app.data.securechannel.EnrolResult
import com.mobaide.app.data.securechannel.EnrolmentPrompt
import com.mobaide.app.data.securechannel.SecureChannelEnrolment
import com.mobaide.app.ui.agents.ParsedQrPairingPayload
import com.mobaide.app.ui.agents.parsePairingCode
import javax.inject.Inject
import javax.inject.Named
import javax.inject.Singleton
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.filter
import kotlinx.coroutines.flow.filterNotNull
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch

/**
 * Debug builds only: enrols this device with the code that
 * `tests/e2e/manual_stack.py` passes at launch, with no dialog, as soon as the
 * app is signed in. The code comes from the developer's own shell, so a saved
 * key of an earlier stack is replaced without a question.
 */
@Singleton
class DevEnrolment @Inject constructor(
    private val enrolment: SecureChannelEnrolment,
    private val prompt: EnrolmentPrompt,
    private val sessionManager: SessionManager,
    @Named("secureChannel") private val scope: CoroutineScope,
) {
    private var started = false

    fun start() {
        if (!BuildConfig.DEBUG || started) return
        started = true
        scope.launch {
            DevLoginHandoff.enrolCode.filterNotNull().collect { raw ->
                sessionManager.authState.first(::isSignedIn)
                if (!DevLoginHandoff.takeEnrolCode(raw)) return@collect
                val code = parsePairingCode(raw)
                if (code == null || !code.isEnrolmentCode) {
                    Log.w(TAG, "the launch code is not an enrolment code")
                } else {
                    enrol(code)
                }
            }
        }
    }

    private suspend fun enrol(code: ParsedQrPairingPayload) = coroutineScope {
        // The prompt "Encrypt this device" must not open while this runs. For
        // each sign-in: the app can start with a session that a new stack
        // refuses, and then sign in to another account.
        val quietPrompt = launch {
            sessionManager.authState.filter(::isSignedIn).collect { prompt.markAsked(listOf(code.agentId)) }
        }
        for (attempt in 0 until ATTEMPTS) {
            if (attempt > 0) delay(RETRY_DELAY_MS)
            val result = enrolment.enrol(code.agentId, code.agentKey, code.pairingSecret, replace = true)
            if (result == EnrolResult.Enrolled) {
                Log.i(TAG, "enrolled with the manual stack's computer")
                break
            }
            if (result is EnrolResult.Failed) Log.w(TAG, "enrolment failed: ${result.message}")
        }
        quietPrompt.cancel()
    }

    private fun isSignedIn(state: SessionManager.AuthState): Boolean =
        state is SessionManager.AuthState.UserOnly || state is SessionManager.AuthState.FullyConnected

    private companion object {
        const val TAG = "DevEnrolment"
        const val ATTEMPTS = 5
        const val RETRY_DELAY_MS = 2_000L
    }
}
