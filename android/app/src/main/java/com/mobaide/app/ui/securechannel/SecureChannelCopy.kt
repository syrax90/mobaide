package com.mobaide.app.ui.securechannel

import androidx.compose.runtime.Composable
import androidx.compose.runtime.compositionLocalOf
import com.mobaide.app.data.securechannel.AgentSecurityState

/**
 * The line of the secure channel state that blocks the connection to the
 * connected computer, or null. The activity provides it; a "no connection"
 * chip shows it in place of its own text.
 */
val LocalSecureChannelBlock = compositionLocalOf<String?> { null }

/** The text of a "no connection" chip: the blocking state when there is one. */
@Composable
fun reconnectingText(fallback: String = "Reconnecting…"): String = LocalSecureChannelBlock.current ?: fallback

/** The secure channel texts. The iOS and web clients show the same words. */
object SecureChannelCopy {
    const val SECTION_TITLE = "Encryption"

    const val ENCRYPTED = "Encrypted"
    const val ENCRYPTED_DETAIL = "Session traffic between this device and this computer is encrypted."
    const val FINGERPRINT_LABEL = "Key fingerprint"
    const val FINGERPRINT_HINT = "To check it, run mobaide-agent key on the computer. The text must match."

    const val NOT_ENCRYPTED = "Not encrypted"
    const val SECURE_ACTION = "Secure this computer"
    const val STEP_RUN = "1. On the computer, run: mobaide-agent devices add"
    const val STEP_SCAN = "2. Scan the code that it shows."
    const val SCAN_ACTION = "Scan code"

    const val UPDATE_COMPUTER = "Not encrypted. Update Mobaide on your computer."

    const val DEVICE_REMOVED = "This device was removed from this computer."

    const val KEY_CHANGED = "This computer's key changed."
    const val KEY_CHANGED_STEPS = "Pair again at the computer: run mobaide-agent devices add and scan the code."

    const val KEYS_UNREADABLE = "Cannot read the encryption keys on this device."

    const val OTHER_ACCOUNT = "This computer is secured by another account on this device."
    const val TRY_AGAIN = "Try again"

    const val REPLACE_TITLE = "This computer has a new key. Replace the saved key?"
    const val REPLACE_TEXT = "Only continue if you ran the command on your own computer."

    fun savedKey(fingerprint: String) = "Saved key: $fingerprint"

    fun newKey(fingerprint: String) = "New key: $fingerprint"
    const val REPLACE_CONFIRM = "Replace key"
    const val CANCEL = "Cancel"

    const val WORKING_TITLE = "Securing this computer…"
    const val FAILED_TITLE = "Not encrypted"
    const val PAIRING_CODE_HERE = "This code pairs a new computer. Scan it in My Agents."
    const val SCAN_FAILED = "The code could not be scanned."

    fun pairedDone(agentName: String) = "$agentName is paired. $ENCRYPTED_DETAIL"

    fun pairedNotEncrypted(reason: String) =
        "The computer is paired, but it is not encrypted. $reason"

    fun line(state: AgentSecurityState): String = when (state) {
        is AgentSecurityState.Encrypted -> ENCRYPTED
        AgentSecurityState.NotEncrypted -> NOT_ENCRYPTED
        AgentSecurityState.UpdateComputer -> UPDATE_COMPUTER
        is AgentSecurityState.DeviceRemoved -> DEVICE_REMOVED
        is AgentSecurityState.KeyChanged -> KEY_CHANGED
        AgentSecurityState.KeysUnreadable -> KEYS_UNREADABLE
        AgentSecurityState.OtherAccount -> OTHER_ACCOUNT
    }
}
