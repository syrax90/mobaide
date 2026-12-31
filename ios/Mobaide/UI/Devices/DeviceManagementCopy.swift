import Foundation

/// The texts of device approval and of a computer's device list. Android and
/// the web show the same texts for the same cases.
enum DeviceApprovalCopy {
    static let title = "Approve a new device"
    static let scanTitle = "Scan approval code"
    static let invalidCode = "This approval code is not valid. On the new device, make a new code and try again."
    static let notApprovalCode = "This is not an approval code. On the new device, choose "
        + "\"Approve from another device\" to show one."
    static let expired = "This approval code expired. On the new device, make a new code."
    static let ownKey = "This is the approval code of this device. Scan it on another phone that already uses your computers."
    static let confirmTitle = "Approve this device?"
    static let confirmDetail = "It can then use the encrypted computers of your account. Approve only a device that you use."
    static let browserWarningTitle = "This is a browser"
    static let browserWarning = "The Mobaide server sends the code of the web client. So a person who controls "
        + "that server could use this browser to reach your computers. Approve only a browser that you use."
    static let continueAction = "Continue"
    static let approve = "Approve"
    static let approving = "Approving…"
    static let resultsTitle = "Approval sent"
    static let notApprovedTitle = "Not approved"
    static let notFinishedTitle = "Approval not finished"
    static let approved = "Approved"
    static let carried = "Approved. The device connects when this computer is online."
    static let waiting = "Waits until this computer is online. Keep Mobaide on this phone until then: "
        + "this phone sends the approval."
    static let notIncluded = "Not included. This phone does not use this computer with encryption."
    static let noComputers = "This device has no encrypted computer in your account, so it cannot approve "
        + "another device. Secure a computer on this device first."
    static let notDelivered = "The computers took the new device, but the keys did not reach it. "
        + "Make a new code on the new device and approve again."
    static let ticketsNotDelivered = "The approval did not reach the new device. "
        + "Make a new code on the new device and approve again."
    static let linkGone = "The code on the new device expired or was cancelled. Make a new code and try again."
    static let linkUsed = "This code was used already. On the new device, make a new code."
    static let scanAgain = "Scan again"
    static let close = "Close"
    static let done = "Done"
    static let devicesHint = "Encrypted computers accept only the devices they know. A phone that uses them can approve a new device."
    static let nameLabel = "Name"
    static let platformLabel = "Platform"

    static func couldNotLoadComputers(_ reason: String) -> String {
        "Could not load your computers: \(reason)"
    }

    static func refused(_ refusal: SecureDeviceApproval.ComputerResult.Refusal) -> String {
        switch refusal {
        case .browsersRefused: "Not approved: this computer does not accept browsers."
        case .outdated: "Not approved: update Mobaide on this computer."
        case .queueFull: "Not approved: the order was not saved. Too many orders wait for your computers."
        case .browsersCannotApprove: "Not approved: this computer knows this device as a browser, and a browser cannot approve."
        case .orderOutOfDate: "Not approved: the order is out of date. Check the clock of this device and of the computer."
        case .removedLater: "Not approved: this computer removed the device at or after the time of this approval. Try again."
        case .notEnrolledHere: "Not approved: this device cannot reach this computer."
        case .ticketNotMade: "Not approved: this device could not make the approval for this computer."
        case .ticketNotDelivered: "Not approved: the approval did not reach the new device."
        case .other("device_list_full"): "Not approved: the device list of this computer is full."
        case .other: "Not approved: the computer refused the order."
        }
    }

    static func platformName(_ platform: String) -> String {
        switch platform {
        case "android": "Android"
        case "ios": "iOS"
        case "web": "Browser"
        default: platform
        }
    }
}

enum DeviceLinkCopy {
    static let title = SecureChannelCopy.approveFromDevice
    static let introAlternative = "Or let a phone of your account that already uses this computer approve this device."
    static let instructions = "On a phone that already uses your computers, open My devices or a computer's "
        + "settings, choose \"Approve a new device\", and scan this code or paste its text."
    static let codeLabel = "Approval code"
    static let starting = "Getting a code…"
    static let waiting = "Waiting for the approval…"
    static let expired = "This code expired."
    static let newCode = "Make a new code"
    static let applying = "Checking the approval…"
    static let cannotCheck = "The approval could not be checked. Make a new code and try again."
    static let tooManyLinks = "Too many approval codes wait. Cancel one, or wait 10 minutes."
    static let noDeviceKey = "This device has no key for your account. Sign in again, then make a new code."
    static let noRandom = "This device could not make a secret for the code. Try again."
    static let relayAnswerInvalid = "The server sent an answer that is not valid. Try again."
    static let doneTitle = "Device approved"

    static func expiresIn(_ seconds: Int) -> String {
        let left = max(0, seconds)
        return String(format: "Expires in %d:%02d", left / 60, left % 60)
    }

    static func allQueued(_ approvedBy: String) -> String {
        "Approval sent. \(approvedBy) sends it to each computer when the computer is online and "
            + "Mobaide is open on \(approvedBy)."
    }

    /// The approval has not reached these computers yet: they are offline, or did not answer.
    static func stillToReach(_ count: Int, approvedBy: String) -> String {
        (count == 1
            ? "The approval still has to reach 1 computer. "
            : "The approval still has to reach \(count) computers. ")
            + "\(approvedBy) sends it when the computer is online and Mobaide is open on \(approvedBy)."
    }

    static func canUse(_ count: Int) -> String {
        count == 1 ? "This device can now use 1 computer." : "This device can now use \(count) computers."
    }

    static let received = "Approval received."
    static let connectsWhenOnline = "This device connects to a computer when that computer is online."

    static func noComputers(_ approvedBy: String) -> String {
        "\(approvedBy) could not add this device to any computer. \(approvedBy) shows the reason for each computer."
    }

    static func waitingNote(_ names: [String]) -> String {
        "Waiting: \(names.joined(separator: ", "))."
    }

    static func pinFailed(_ names: [String]) -> String {
        "The key of \(names.joined(separator: ", ")) could not be saved on this device."
    }
}

enum SecureDevicesCopy {
    static let header = "Devices"
    static let thisDevice = "This device"
    static let addedByPairing = "Added by pairing"
    static let approvedByUnknown = "Approved by another device"
    static let notSeen = "Not seen yet"
    static let remove = "Remove"
    static let removeTitle = "Remove this device?"
    static let allowBrowsers = "Allow browsers"
    static let allowBrowsersHint = "Browsers of your account can use this computer."
    /// While the computer is not in strict mode.
    static let allowBrowsersHintCompatible = "When this is off, browsers cannot connect with encryption. "
        + "To keep every browser out, also turn on Encrypted devices only."
    static let browserOffTitle = "Turn off browsers?"
    static let browserOffSelf = "This browser loses access to this computer."
    static let turnOff = "Turn off"
    static let approveNew = DeviceApprovalCopy.title
    static let outdated = "Update Mobaide on this computer to manage its devices here."
    static let offline = "This computer is offline."
    static let loading = "Loading devices…"
    static let tryAgain = SecureChannelCopy.tryAgain

    static func approvedBy(_ name: String) -> String { "Approved by \(name)" }
    static func lastSeen(_ when: String) -> String { "Last seen \(when)" }
    static func loadFailed(_ reason: String) -> String { "Could not load the devices: \(reason)" }
    static func removeFailed(_ reason: String) -> String { "Could not remove the device: \(reason)" }
    static let refusedReason = "the computer refused the order."
    static let notSavedReason = "this device could not save the order."
    static let orderNotSaved = "The order was not saved. Too many orders wait for your computers."

    static let removalTitle = "Removed from your computers"
    static let removalPartialTitle = "Not removed from every computer yet"
    static let removalSending = "Sending the remove order…"
    static let removalRemoved = "Removed"
    static let removalWaiting = "Waits until the computer is online. This device sends the order then, "
        + "so keep Mobaide on it."
    static let removalNotPinned = "Not removed. This device does not use this computer with encryption. "
        + "Remove it in the devices of that computer from a phone that does, "
        + "or run mobaide-agent devices remove on the computer."
    static let removalNotSaved = "Not saved: too many orders wait for your computers."
    static let removalNotSent = "Not sent: this device could not save the order."
    static let removalOutdated = "Not removed: update Mobaide on this computer."
    static let removalRefused = "Not removed: the computer refused the order."

    static func removalDetail(_ device: String) -> String {
        "Your encrypted computers were told to forget \(device)."
    }

    static func removalPendingDetail(_ device: String) -> String {
        "Each computer forgets \(device) when the order reaches it."
    }

    static func settingFailed(_ reason: String) -> String { "Could not change the setting: \(reason)" }
    static let changeNotTaken = "The computer did not take the change. Try again."

    static let strictMode = "Encrypted devices only"
    static let strictModeHint = "This computer refuses every connection that is not encrypted end to end."
    static let strictModeHintWithPreviews =
        "This computer refuses every connection that is not encrypted end to end, "
        + "except the previews that you allowed."
    static let strictOnTitle = "Turn on encrypted devices only?"
    /// The name of an account device without one, as on the Devices screen.
    static let unnamedDevice = "Unnamed device"
    static let strictOffTitle = "Turn off encrypted devices only?"
    static func strictOffMessage(computer: String) -> String {
        "\(computer) will again accept connections that are not encrypted. "
            + "The Mobaide server can read them and can send this computer its own requests."
    }
    static let turnOn = "Turn on"
    static let turnOnKeepBrowsers = "Turn on, keep browsers"
    static let checkingDevices = "Checking the devices of your account…"

    /// Each name once, in the order of the list. Reinstalls leave old
    /// records with the same name, so a repeated name shows its count.
    static func countedNames(_ names: [String]) -> [String] {
        var counts: [String: Int] = [:]
        var order: [String] = []
        for name in names {
            if counts[name] == nil { order.append(name) }
            counts[name, default: 0] += 1
        }
        return order.map { name in
            let count = counts[name] ?? 1
            return count > 1 ? "\(name) (\(count) devices)" : name
        }
    }

    /// The question before strict mode turns on: who loses access, and that
    /// apps from before the secure channel cannot reach the computer.
    static func strictOnMessage(outsiders: [String]?, computer: String) -> String {
        let oldApps = "Apps from before the secure channel cannot reach it."
        guard let outsiders else {
            return "Could not load the devices of your account. Devices that are not on this list lose access "
                + "to \(computer) until they are enrolled. \(oldApps)"
        }
        guard !outsiders.isEmpty else {
            return "Every device of your account is on this list. \(computer) then accepts only these devices. \(oldApps)"
        }
        return "These devices of your account are not on this list: \(countedNames(outsiders).joined(separator: ", ")). "
            + "They lose access to \(computer) until they are enrolled. \(oldApps)"
    }

    /// Added to the question while the computer allows browsers: "Turn on"
    /// refuses them too.
    static func strictOnBrowsers(enrolled: Bool) -> String {
        "Browsers are refused too. A browser runs code that the Mobaide server sends, "
            + "so \"Encrypted devices only\" cannot protect it."
            + (enrolled ? " Enrolled browsers lose access to this computer." : "")
    }

    /// `strict`: the computer is in strict mode. Else a removed device can
    /// still reach the plaintext paths.
    static func removeMessage(device: String, computer: String, strict: Bool) -> String {
        "\(device) can no longer use \(computer). To use it again, it needs a new approval or a new pairing."
            + (strict ? "" : " This computer still accepts connections that are not encrypted. "
                + "To block the device fully, also revoke it in My devices, or turn on Encrypted devices only.")
    }
}

/// The prompt that a device with no key shows once for each computer of the
/// account, and the line of a pairing result for the other devices.
enum EnrolmentPromptCopy {
    static let title = "Encrypt this device"
    static let notEncryptedIntro = "This device reaches these computers without encryption:"
    static let strictIntro = "These computers accept only encrypted devices and refuse this device:"
    static let hint = "One approval from your phone covers every computer that the phone uses, "
        + "also a computer that is offline."
    static let approve = "Approve from your phone"
    static let code = "Use a code from the computer"
    static let notNow = "Not now"
    static let pairingOtherDevices = "Your other devices need an approval for this computer. "
        + "On each one, open Mobaide and choose Approve from your phone."

    static func message(notEncrypted: [String], strict: [String]) -> String {
        var parts: [String] = []
        if !notEncrypted.isEmpty {
            parts.append(notEncryptedIntro + "\n" + notEncrypted.joined(separator: ", "))
        }
        if !strict.isEmpty {
            parts.append(strictIntro + "\n" + strict.joined(separator: ", "))
        }
        parts.append(hint)
        return parts.joined(separator: "\n\n")
    }
}

/// The orders of the order queue on the account Devices screen, and what the
/// sign-out question says about them.
enum WaitingOrdersCopy {
    static let title = "Waiting orders"
    static let unnamedDevice = "a device"
    static let unknownComputer = "Unknown computer"
    static let note = "This device sends it when the computer is online and Mobaide is open here."
    static let signOutOtherWay = "To remove a device another way, open the devices of that computer on another "
        + "phone, or run mobaide-agent devices remove on the computer."

    static func remove(_ device: String) -> String { "Remove \(device)" }
    static func approve(_ device: String) -> String { "Approve \(device)" }
    static func since(_ time: String) -> String { "Since \(time)" }

    static func signOutOrders(_ count: Int) -> String {
        count == 1
            ? "1 order has not reached your computers. This device sends it only after you log in to this account "
                + "here again."
            : "\(count) orders have not reached your computers. This device sends them only after you log in to this "
                + "account here again."
    }

    /// What the sign-out question says while orders wait; nil with none.
    static func signOutAddition(_ count: Int) -> String? {
        count > 0 ? signOutOrders(count) + " " + signOutOtherWay : nil
    }
}
