/**
 * The text of each encryption state of a computer. Android, iOS and web show
 * the same words (PROTOCOL.md "Secure channel client rules").
 */
export const ENCRYPTION_COPY = {
  encrypted: 'Encrypted',
  encryptedDetail: 'Session traffic between this device and this computer is encrypted.',
  notEncrypted: 'Not encrypted',
  secureAction: 'Secure this computer',
  /** Step 1 of "Secure this computer", before the command. */
  secureStepRun: '1. On the computer, run:',
  secureCommand: 'mobaide-agent devices add',
  /**
   * Step 2 in a browser. The mobile clients say "2. Scan the code that it
   * shows.", but a browser has no camera for the code: it takes the text or the link.
   */
  secureStepPasteWeb: '2. Paste the code line that it prints, or open its link.',
  updateComputer: 'Not encrypted. Update Mobaide on your computer.',
  removed: 'This device was removed from this computer.',
  otherAccount: 'This computer is secured by another account on this device.',
  keyChanged: "This computer's key changed.",
  keyChangedDetail:
    'Pair again at the computer: run mobaide-agent devices add and scan the code.',
  /** The same step where nothing can scan: a browser takes the text or the link. */
  keyChangedDetailWeb:
    'Pair again at the computer: run mobaide-agent devices add, then paste the code line here or open the link that the command prints.',
  customTypeOnEncrypted: 'Custom agent types cannot start on an encrypted computer yet.',
  keysUnreadable: 'Cannot read the encryption keys on this device.',
  tryAgain: 'Try again',
  updateBrowser: 'Update your browser to connect to this computer.',
  fingerprintLabel: 'Key fingerprint',
  /** Under the fingerprint, which stays collapsed until the user opens it. */
  fingerprintHint: 'To check it, run mobaide-agent key on the computer. The text must match.',
  replaceKeyTitle: 'This computer has a new key. Replace the saved key?',
  savedKeyLabel: 'Saved key',
  newKeyLabel: 'New key',
  replaceKeyBody: 'Only continue if you ran the command on your own computer.',
  pairedNotEncrypted: 'is paired, but its traffic is NOT encrypted',
  replaceKeyConfirm: 'Replace key',
  cancel: 'Cancel',
} as const;
