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

/**
 * True while strict mode on the connected computer refuses this device. A
 * session screen then shows the full notice, and no chip that repeats its line.
 */
@Composable
fun strictModeBlocks(): Boolean = LocalSecureChannelBlock.current == SecureChannelCopy.STRICT_MODE

/** The secure channel texts. The iOS and web clients use the same words where they show the same state. */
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
    const val GET_APPROVAL_ACTION = "Approve from another device"
    const val GET_APPROVAL_HINT = "Or approve this device from a phone that already uses this computer."

    const val UPDATE_COMPUTER = "Not encrypted. Update Mobaide on your computer."

    const val DEVICE_REMOVED = "This device was removed from this computer."

    const val APPROVAL_PENDING = "Waiting for the approval to reach this computer."

    fun approvalPendingDetail(approverName: String) =
        "It arrives when $approverName next connects to this computer while the computer is online."

    const val BROWSERS_REFUSED = "This computer does not accept browsers."
    const val BROWSERS_REFUSED_STEPS =
        "To allow browsers, turn on Allow browsers in this computer's device list on an enrolled phone, " +
            "or run mobaide-agent devices browsers allow on the computer."

    const val KEY_CHANGED = "This computer's key changed."
    const val KEY_CHANGED_STEPS = "Pair again at the computer: run mobaide-agent devices add and scan the code."

    const val KEYS_UNREADABLE = "Cannot read the encryption keys on this device."

    const val OTHER_ACCOUNT = "This computer is secured by another account on this device."

    const val STRICT_MODE = "This computer accepts only encrypted devices."
    const val STRICT_MODE_STEPS = "Approve this device from a phone that already uses this computer, " +
        "or run mobaide-agent devices add on the computer and scan the code."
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
        is AgentSecurityState.ApprovalPending -> APPROVAL_PENDING
        is AgentSecurityState.BrowsersRefused -> BROWSERS_REFUSED
        is AgentSecurityState.KeyChanged -> KEY_CHANGED
        AgentSecurityState.KeysUnreadable -> KEYS_UNREADABLE
        AgentSecurityState.OtherAccount -> OTHER_ACCOUNT
        AgentSecurityState.StrictMode -> STRICT_MODE
    }
}

/**
 * The texts of device management and device approval. The iOS client uses the
 * same words. A browser cannot approve a device, so the web client has no
 * approving side.
 */
object DeviceApprovalCopy {
    // Device list of one computer
    const val DEVICES_TITLE = "Devices"
    const val DEVICES_HINT = "The devices that can use this computer with encryption."
    const val THIS_DEVICE = "This device"
    const val ADDED_BY_PAIRING = "Added by pairing"
    const val UPDATE_COMPUTER = "Update Mobaide on this computer to manage its devices here."
    const val COMPUTER_OFFLINE = "This computer is offline. Its devices show when it is online."
    const val NOT_ENCRYPTED = "Secure this computer to manage its devices here."
    const val LOADING = "Loading devices…"
    const val ALLOW_BROWSERS = "Allow browsers"
    const val ALLOW_BROWSERS_HINT = "When this is off, browsers cannot connect to this computer."
    const val STRICT_MODE = "Encrypted devices only"
    const val STRICT_MODE_HINT = "This computer refuses every connection that is not encrypted end to end."
    const val STRICT_CONFIRM_TITLE = "Turn on encrypted devices only?"
    const val STRICT_CHECKING = "Checking the devices of your account…"
    const val STRICT_LOSE_ACCESS =
        "These devices of your account lose access to this computer until they are enrolled:"
    const val STRICT_ALL_ENROLLED = "Every device of your account is enrolled on this computer."
    const val STRICT_DEVICES_FAILED = "Could not read the devices of your account. A device that is not " +
        "on this list loses access to this computer until it is enrolled."
    const val STRICT_OLD_APPS = "Mobaide apps from before encryption cannot reach this computer."
    const val STRICT_REFUSE_BROWSERS = "Also refuse browsers"
    const val STRICT_REFUSE_BROWSERS_HINT =
        "A browser runs code that the Mobaide server sends, so \"Encrypted devices only\" cannot protect it."
    const val STRICT_BROWSERS_LOSE_ACCESS = "Enrolled browsers lose access to this computer."
    const val STRICT_CONFIRM = "Turn on"
    const val UNNAMED_DEVICE = "Unnamed device"

    /**
     * Each name once, in the order of the list. Reinstalls leave old records
     * with the same name, so a repeated name shows its count.
     */
    fun countedNames(names: List<String>): List<String> =
        names.groupingBy { it }.eachCount().map { (name, count) -> if (count > 1) "$name ($count devices)" else name }

    const val REMOVE = "Remove"
    const val REMOVE_TEXT = "This device can then no longer connect to this computer with encryption."
    const val REMOVE_WAITING = "The device will be removed when the computer is back online."
    const val REMOVE_REFUSED = "The computer did not remove the device."
    const val RETRY = "Try again"
    const val CANCEL = "Cancel"
    const val CLOSE = "Close"
    const val OK = "OK"

    fun approvedBy(name: String) = "Approved by $name"
    const val APPROVED_BY_UNKNOWN = "Approved by another device"
    fun lastSeen(time: String) = "Last seen $time"
    const val NEVER_SEEN = "Not seen yet"
    fun removeTitle(name: String) = "Remove $name?"

    fun platformLabel(platform: String) = when (platform) {
        "android" -> "Android"
        "ios" -> "iOS"
        "web" -> "Browser"
        else -> platform
    }

    const val ACCOUNT_DEVICES_HINT = "Approve a new phone or browser so that it can use your encrypted " +
        "computers, or get the approval for this device from a phone that already uses them."

    // Approving device
    const val APPROVE_ACTION = "Approve a new device"
    const val APPROVE_TITLE = "Approve a new device"
    const val APPROVE_STEPS = "On the new device, choose Approve from another device. " +
        "Then scan the code that it shows, or paste the code here."
    const val SCAN_CODE = "Scan code"
    const val PASTE_LABEL = "Approval code"
    const val PASTE_ACTION = "Use code"
    const val CONFIRM_TITLE = "Approve this device?"
    fun confirmText(name: String, platform: String) =
        "$name (${platformLabel(platform)}) can then use every computer that this device uses with encryption."
    const val APPROVE = "Approve"
    const val BROWSER_WARNING_TITLE = "This is a browser"
    const val BROWSER_WARNING_TEXT = "The Mobaide server sends the code of the web client. So a person who " +
        "controls that server could use this browser to reach your computers. Approve only a browser that you use."
    const val CONTINUE = "Continue"
    const val APPROVING = "Approving…"
    const val CHECKING_CODE = "Checking the code…"
    const val RESULT_TITLE = "Approval sent"
    const val NO_COMPUTERS = "This device has no encrypted computer in this account, so it cannot approve another device."
    const val STATUS_APPROVED = "Approved"
    const val STATUS_WAITING = "Waits until the computer is online"
    const val STATUS_BROWSERS_REFUSED = "Not approved. This computer does not accept browsers."
    const val STATUS_UPDATE_COMPUTER = "Not approved. Update Mobaide on this computer."
    fun statusFailed(detail: String?) = if (detail.isNullOrBlank()) "Not approved." else "Not approved. $detail"

    // Account device removal: the remove order for each computer
    const val REMOVAL_TITLE = "Removed from your computers"
    const val REMOVAL_TITLE_PARTIAL = "Not removed from every computer yet"
    const val REMOVAL_SENDING = "Sending the remove order…"
    const val REMOVAL_SENT = "Removed"
    const val REMOVAL_QUEUED = "Waits until the computer is online"
    fun removalNotSaved(detail: String?) = if (detail.isNullOrBlank()) "Not saved." else "Not saved. $detail"
    fun removalRefused(detail: String?) = if (detail.isNullOrBlank()) "Not removed. $REMOVE_REFUSED" else "Not removed. $detail"
    const val FAILED_TITLE = "Not approved"

    // New device
    const val GET_TITLE = "Approve from another device"
    const val GET_STEPS = "On a phone that already uses your computers, open My devices and choose " +
        "Approve a new device. Then scan this code, or copy it and paste it there."
    const val CODE_LABEL = "Approval code"
    const val WAITING = "Waiting for the approval…"
    fun expiresIn(seconds: Long) = "The code expires in %d:%02d.".format(seconds / 60, seconds % 60)
    const val EXPIRED = "This code expired."
    const val NEW_CODE = "Make a new code"
    const val STARTING = "Making a code…"
    const val CHECKING = "Checking the approval…"
    fun doneTitle(count: Int) = if (count == 1) "This device can now use 1 computer" else "This device can now use $count computers"
    fun doneNone(approverName: String) = "$approverName shared no encrypted computer with this device."
    const val DONE_ALL_QUEUED = "Approval sent. This device can use your computers when they are online."
    fun doneWaiting(count: Int) = if (count == 1) {
        "The approval still has to reach 1 computer. It arrives when that computer is online."
    } else {
        "The approval still has to reach $count computers. It arrives when they are online."
    }
    const val DONE_ACTION = "Done"
    const val QR_DESCRIPTION = "QR code of the approval code"
}
