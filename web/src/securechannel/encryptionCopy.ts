import type { ApprovalRefusalReason } from './runtime';

/**
 * The text of each encryption state of a computer. Android, iOS and web show
 * the same words (PROTOCOL.md "Secure channel client rules").
 */
export const ENCRYPTION_COPY = {
  encrypted: 'Encrypted',
  encryptedDetail: 'Session traffic between this device and this computer is encrypted.',
  secureAction: 'Secure this computer',
  /** Step 1 of "Secure this computer", before the command. */
  secureStepRun: '1. On the computer, run:',
  secureCommand: 'mobaide-agent devices add',
  /** Under the command. The agent's files on Windows need administrator rights. */
  secureStepWindows: 'On Windows, run it in a terminal that you opened as administrator.',
  /**
   * Step 2 in a browser. The mobile clients say "2. Scan the code that it
   * shows.", but a browser has no camera for the code: it takes the text or the link.
   */
  secureStepPasteWeb: '2. Paste the code line that it prints, or open its link.',
  updateComputer: 'Update Mobaide on this computer. Its version is too old for this app.',
  removed: 'This device was removed from this computer.',
  otherAccount: 'This computer is secured by another account on this device.',
  keyChanged: "This computer's key changed.",
  keyChangedDetail:
    'Pair again at the computer: run mobaide-agent devices add (on Windows, as administrator) and scan the code.',
  /** The same step where nothing can scan: a browser takes the text or the link. */
  keyChangedDetailWeb:
    'Pair again at the computer: run mobaide-agent devices add (on Windows, as administrator), then paste the code line under Secure this computer or open the link that the command prints.',
  /** An agent from before "Custom agent types on the agent" keeps no list of its own. */
  customTypesNeedUpdate: 'Update Mobaide on this computer to use custom agent types.',
  keysUnreadable: 'Cannot read the encryption keys on this device.',
  /** A browser that stored a key which it cannot read back needs a new one. */
  keysUnreadableDetailWeb:
    'If Try again does not help, sign out and sign in again. This browser then needs a new approval.',
  tryAgain: 'Try again',
  updateBrowser: 'Update your browser to connect to this computer.',
  fingerprintLabel: 'Key fingerprint',
  /** Under the fingerprint, which stays collapsed until the user opens it. */
  fingerprintHint: 'To check it, run mobaide-agent key on the computer. The text must match.',
  replaceKeyTitle: 'This computer has a new key. Replace the saved key?',
  savedKeyLabel: 'Saved key',
  newKeyLabel: 'New key',
  replaceKeyBody: 'Only continue if you ran the command on your own computer.',
  pairedNotEnrolled: 'is paired, but this browser has no access to it yet',
  pairedNotEnrolledNext:
    'The computer is in your account. To use it in this browser, secure this computer:',
  /** The title when a code from `mobaide-agent devices add` did not work. */
  secureFailed: 'This browser still has no access',
  replaceKeyConfirm: 'Replace key',
  cancel: 'Cancel',
  browsersRefused: 'This computer does not accept browsers.',
  browsersRefusedStepPhone:
    "On a phone that you use with this computer, open the computer's devices and turn on Allow browsers.",
  browsersRefusedStepComputer: 'Or run on the computer:',
  browsersAllowCommand: 'mobaide-agent devices browsers allow',
  approvalPending: 'Waiting for the approval to reach this computer.',
  /** This device holds an approval ticket, and the computer is too old to read one. */
  approvalNeedsUpdate: 'Update Mobaide on this computer.',
  /** Under the reason of a refused approval: the two ways in. */
  approvalRefusedDetail:
    'Approve this browser again from a phone that this computer already accepts, or run mobaide-agent devices add on the computer (on Windows, as administrator). Then paste the code line under Secure this computer, or open its link.',
  approveFromOtherDevice: 'Approve from another device',
  /** The first option of "Secure this computer" in a browser. */
  approveThisBrowser: 'Approve this browser from your phone',
  approveThisBrowserHint:
    'A browser can lose its keys, for example Safari after 7 days without a visit. Then it needs a new approval.',
  secureWithCodeTitle: 'Or use a code from the computer',
  /** A device with no pin for the computer: it is not enrolled there, so it opens nothing. */
  notEnrolled: 'This computer accepts only encrypted devices.',
  notEnrolledStepApprove:
    'Approve this browser from a phone that this computer already accepts.',
  /** Before the command `secureCommand`. */
  notEnrolledStepCode: 'Or run on the computer (on Windows, as administrator):',
  notEnrolledStepCodeNext: 'Then paste the code line under Secure this computer, or open its link.',
  /**
   * A browser that is not enrolled cannot know the browser setting of the
   * computer. Before the command `browsersAllowCommand`.
   */
  notEnrolledBrowsersNote:
    'If this computer refuses browsers, first turn on Allow browsers from a phone, or run on the computer:',
} as const;

/**
 * While this device holds an approval ticket for a computer (PROTOCOL.md
 * "Secure channel device approval", new device step 7). The device brings the
 * ticket itself, so nothing here says that Mobaide must stay on the approving
 * device.
 */
export function approvedByTicketLine(approverName: string, online: boolean): string {
  return online
    ? `Approved by ${approverName}. Connecting…`
    : `Approved by ${approverName}. Waiting for this computer to come online.`;
}

/** The reason of the open result `approval_refused`, in plain words (PROTOCOL.md "Secure channel approval ticket"). */
export const APPROVAL_REFUSED_COPY: Readonly<Record<ApprovalRefusalReason, string>> = {
  approver_not_enrolled: "The device that approved this one is no longer on this computer's list.",
  approver_is_browser: 'A browser cannot approve a device.',
  order_out_of_date: 'The approval is too old.',
  device_removed_later: 'This device was removed from this computer after the approval.',
  ticket_invalid: 'This computer did not accept the approval.',
};

/** Under "Update Mobaide on this computer", while this device holds a ticket that the computer cannot read. */
export function approvalNeedsUpdateDetail(approverName: string): string {
  return `${approverName} approved this browser, but this computer runs a Mobaide that cannot read the approval. After the update, this browser connects by itself. Or run mobaide-agent devices add on the computer (on Windows, as administrator). Then paste the code line under Secure this computer, or open its link.`;
}

/** Under "Waiting for the approval to reach this computer". */
export function approvalPendingDetail(approverName: string): string {
  return `It arrives when ${approverName} next connects to this computer while the computer is online. Or run mobaide-agent devices add on the computer (on Windows, as administrator). Then paste the code line under Secure this computer, or open its link.`;
}

/** The device list of one computer (PROTOCOL.md "Secure channel device management"). */
export const DEVICE_LIST_COPY = {
  button: 'Devices',
  thisDevice: 'This device',
  platformLabel: 'Platform',
  addedLabel: 'Added',
  addedByLabel: 'Added by',
  lastSeenLabel: 'Last seen',
  never: 'Never',
  addedByPairing: 'Pairing',
  approvedByUnknown: 'Approved by a device that was removed',
  remove: 'Remove',
  removeTitle: 'Remove this device?',
  allowBrowsers: 'Allow browsers',
  allowBrowsersHint:
    'The Mobaide server sends the code of the web client. Turn this off to let only the phone apps connect to this computer.',
  /** While the computer is not in strict mode: a browser without a key still connects. */
  allowBrowsersHintCompatible:
    'When this is off, browsers cannot connect with encryption. To keep every browser out, also turn on Encrypted devices only.',
  /** A browser cannot send add orders (PROTOCOL.md "Secure channel device management"). */
  browserCannotApprove:
    'A browser cannot approve new devices. Use a phone, or run mobaide-agent devices add on the computer (on Windows, as administrator).',
  browsersOffTitle: 'Turn off browsers?',
  browsersOffConfirm: 'Turn off',
  olderAgent: 'Update Mobaide on this computer to manage its devices here.',
  loading: 'Loading devices…',
  saveFailed: 'The computer did not take the change. Try again.',
  /** PROTOCOL.md "Secure channel strict mode". */
  strictMode: 'Encrypted devices only',
  strictModeHint: 'This computer refuses every connection that is not encrypted end to end.',
  strictModeHintWithPreviews:
    'This computer refuses every connection that is not encrypted end to end, except the previews that you allowed.',
  /** A device can turn strict mode on, but not off. The same words on every client. */
  strictModeOffAtComputer:
    'Only the computer can turn it off: run mobaide-agent mode compatible there.',
  strictOnTitle: 'Turn on encrypted devices only?',
  strictOnConfirm: 'Turn on',
  /** The confirm button while "Also refuse browsers" is checked. */
  strictOnConfirmDisconnect: 'Turn on and disconnect this browser',
  strictOnBrowserLosesAccess: 'This browser loses access too.',
  strictOnNoPhone:
    'No phone is enrolled on this computer. With browsers refused, no device can reach it until you run mobaide-agent devices add on the computer (on Windows, as administrator).',
  strictOnPreviewsStop: 'Previews of dev servers stop working for this computer.',
  strictOnPreviewsNeedConsent:
    'Previews of dev servers stop working for this computer, unless you allow them for encrypted devices only.',
  strictOnNoOthers: 'Every device of your account is on this list.',
  strictOnDevicesLoading: 'Loading the devices of your account…',
  strictOnDevicesFailed: 'Could not read the devices of your account.',
  strictOnRefuseBrowsers: 'Also refuse browsers',
  strictOnRefuseBrowsersHint:
    'A browser runs code that the Mobaide server sends, so "Encrypted devices only" cannot protect it.',
  unnamedDevice: 'Unnamed device',
} as const;

/** After a device name that more than one record of the account has. */
export function deviceCountNote(count: number): string {
  return `${count} devices`;
}

export function approvedByLabel(approverName: string): string {
  return `Approved by ${approverName}`;
}

export function deviceListTitle(computerName: string): string {
  return `Devices · ${computerName}`;
}

export function deviceListOffline(computerName: string): string {
  return `${computerName} is offline. Its devices show when it is online.`;
}

export function deviceListLoadFailed(computerName: string): string {
  return `Could not read the devices of ${computerName}.`;
}

/** The browser setting is never queued: on a failure it goes back, with the reason. */
export function browsersSaveFailed(computerName: string, reached: boolean): string {
  return reached
    ? `${computerName} refused the change. The setting did not change.`
    : `Could not reach ${computerName}. The setting did not change.`;
}

/** `strict`: the device list of the computer says `strict_mode: true`. */
export function removeDeviceBody(deviceName: string, computerName: string, strict: boolean): string {
  const body = `${deviceName} can no longer connect to ${computerName}. To use it there again, approve it again or pair it at the computer.`;
  return strict
    ? body
    : `${body} This computer still accepts connections that are not encrypted. To block the device fully, also revoke it in My devices, or turn on Encrypted devices only.`;
}

export function strictOnBody(computerName: string): string {
  return `${computerName} will refuse every connection that is not encrypted end to end. Apps from before the secure channel cannot reach it.`;
}

/** Above the account's devices that the computer does not list. */
export function strictOnOthersIntro(computerName: string): string {
  return `These devices of your account lose access to ${computerName} until you approve them or pair them at the computer:`;
}

export function browsersOffBody(computerName: string): string {
  return `This browser loses access to ${computerName}. To undo it, turn browsers on from a phone, or run mobaide-agent devices browsers allow on the computer.`;
}

/** What a remove order did on each computer (PROTOCOL.md "Secure channel order queue"). */
export const REMOVE_COPY = {
  /** The title when every computer removed the device. */
  resultTitleAll: 'Removed from your computers',
  /** The title while any computer has not removed it (queued, not saved, refused, or still sending). */
  resultTitleNotAll: 'Not removed from every computer yet',
  /** The title while the remove orders go out. */
  sendingTitle: 'Removing from your computers…',
  sending: 'Sending the remove order…',
  sent: 'Removed',
  /** The queue lives in this browser only. */
  queued:
    'Waits until the computer is online. This browser sends the order then, so keep Mobaide on it.',
  /** A computer that can use the secure channel, and this browser has no pinned key for it. */
  notPinned:
    'Not removed. This browser has no access to this computer. Remove it in the devices of that computer from a phone that does, or run mobaide-agent devices remove on the computer.',
  notSaved: 'Not saved: too many orders wait. Remove it in the devices of this computer later.',
  refused: 'Not removed. The computer refused the order.',
  olderAgent: 'Not removed. Update Mobaide on this computer.',
  /** Neither the agent list nor the saved keys could be read: no order was sent or saved. */
  failed: 'The remove orders could not be saved. Remove it in the devices of each computer.',
  done: 'Done',
} as const;

/** The encryption entries of the account's devices screen. */
export const ACCOUNT_DEVICES_COPY = {
  title: 'Encrypted computers',
  body: 'To use your encrypted computers in this browser, approve it from a phone where they are set up.',
  approveThis: 'Approve from another device',
} as const;

/**
 * An approval code pasted in a browser. A browser cannot approve devices
 * (PROTOCOL.md "Secure channel device management").
 */
export const BROWSER_CANNOT_APPROVE =
  'A browser cannot approve devices. Open Mobaide on a phone where this computer is already set up, and scan the code there.';

/** The new device (PROTOCOL.md "Secure channel device approval"). */
export const GET_APPROVAL_COPY = {
  title: 'Approve from another device',
  stepOpen:
    '1. On a phone that already connects to your encrypted computers, choose "Approve a new device".',
  stepScan: '2. Scan this code there, or copy the code line and paste it there.',
  secretNote: 'The code works once. Show it only to your own devices.',
  showCode: 'Show the approval code',
  codeLabel: 'Approval code',
  qrLabel: 'Approval code as a QR code',
  waiting: 'Waiting for the approval…',
  starting: 'Making a code…',
  expired: 'This code expired.',
  newCode: 'Make a new code',
  checkFailed: 'The approval could not be checked. Make a new code and try again.',
  tooMany: 'Too many approval codes wait. Cancel them on your other screens, or wait 10 minutes.',
  startFailed: 'Could not make a code. Check your connection, then try again.',
  cancel: 'Cancel',
  done: 'Done',
  keptKey: 'Saved key kept',
  pinFailed: 'Could not save the key',
  ready: 'Ready',
  checking: 'Checking the approval…',
  /** The title when this device brings every approval itself: each row shows how far it is. */
  received: 'Approval received.',
  signedOut: 'Sign in again, then try again.',
} as const;

/** Every computer of the approval waits in the queue of the approving device. */
export function allQueuedLine(approverName: string): string {
  return `Approval sent. ${approverName} sends it to each computer when the computer is online and Mobaide is open on ${approverName}.`;
}

export function expiresInLabel(secondsLeft: number): string {
  const left = Math.max(0, secondsLeft);
  const minutes = Math.floor(left / 60);
  const seconds = String(left % 60).padStart(2, '0');
  return `Expires in ${String(minutes)}:${seconds}`;
}

export function approvedComputersLine(count: number): string {
  return count === 1
    ? 'This device can now use 1 computer.'
    : `This device can now use ${String(count)} computers.`;
}

/** The approval has not reached these computers yet: they are offline, or did not answer. */
export function waitingComputersLine(count: number, approverName: string): string {
  const reach =
    count === 1
      ? 'The approval still has to reach 1 computer.'
      : `The approval still has to reach ${String(count)} computers.`;
  return `${reach} ${approverName} sends it when the computer is online and Mobaide is open on ${approverName}.`;
}

/** A computer that could be encrypted, has no pin here, and that the approval did not name. */
export function notIncludedLine(computerName: string, approverName: string): string {
  return `Not included: ${computerName}. ${approverName} has no access to it, or could not add this browser there.`;
}

/** Before a sign-out while orders of this account wait. */
export const SIGN_OUT_COPY = {
  title: 'Sign out?',
  confirm: 'Sign out',
  cancel: 'Cancel',
  /** After the count of the orders that wait (PROTOCOL.md "Secure channel order queue", Sign-out). */
  ordersOtherWay:
    'To remove a device another way, open the devices of that computer on another phone, or run mobaide-agent devices remove on the computer.',
} as const;

/** The queue stays with the keys, but nothing goes out while signed out. */
export function signOutOrdersLine(count: number): string {
  return count === 1
    ? '1 order has not reached your computers. This browser sends it only after you sign in to this account here again.'
    : `${String(count)} orders have not reached your computers. This browser sends them only after you sign in to this account here again.`;
}

/**
 * The prompt of a browser that has no key for some computers (PROTOCOL.md
 * "Secure channel client rules"). The mobile clients say "device" where a
 * browser says "browser".
 */
export const ENROLMENT_PROMPT_COPY = {
  title: 'Encrypt this browser',
  intro: 'These computers accept only encrypted devices, and this browser has no access to them yet:',
  hint: 'One approval from your phone covers every computer that the phone uses, also a computer that is offline.',
  approve: ENCRYPTION_COPY.approveFromOtherDevice,
  code: 'Use a code from the computer',
  notNow: 'Not now',
} as const;

/**
 * The pairing result of a new computer while the account has other devices.
 * A browser cannot approve, so it names the code from the computer.
 */
export const PAIRED_OTHER_DEVICES_LINE =
  'Your other devices need a code for this computer. Run mobaide-agent devices add on the computer (on Windows, as administrator), then scan or paste the code on each device.';

/** The orders that wait in the queue of this browser (PROTOCOL.md "Secure channel order queue"). */
export const WAITING_ORDERS_COPY = {
  title: 'Waiting orders',
  unnamedDevice: 'a device',
  unknownComputer: 'Unknown computer',
  note: 'This browser sends it when the computer is online and Mobaide is open here.',
} as const;

export function waitingRemoveTitle(deviceName: string): string {
  return `Remove ${deviceName}`;
}

export function waitingApproveTitle(deviceName: string): string {
  return `Approve ${deviceName}`;
}

export function waitingSinceLine(time: string): string {
  return `Since ${time}`;
}

export function noComputerApprovedLine(approverName: string): string {
  return `${approverName} could not add this device to any computer. ${approverName} shows the reason for each computer.`;
}
