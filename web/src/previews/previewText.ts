/**
 * The texts of dev-server previews. Android `PreviewCopy` and iOS
 * `PreviewCopy` hold the same text, except `strictOptIn`: a phone can allow
 * previews in strict mode, and a browser cannot.
 */
import { previewErrorCode } from '../api/previewRepository';
import { isApiError } from '../api/errors';

export const PREVIEW_TEXT = {
  menu: 'Preview…',
  title: 'Preview',
  detected: 'Detected in this session',
  noCandidates: 'No dev server found in this session yet.',
  openPreviews: 'Open previews',
  noGrants: 'No previews are open.',
  anotherPort: 'Another port…',
  portLabel: 'Port',
  open: 'Open',
  stop: 'Stop',
  note: 'Preview pages pass the Mobaide relay without end-to-end encryption. Only your account can open them.',
  outdated: 'Update Mobaide on the computer to use previews.',
  strict: 'Previews are off while “Encrypted devices only” is on for this computer.',
  strictOptIn:
    'Previews are off: this computer accepts only encrypted connections, and preview pages are not end-to-end encrypted. A browser cannot allow them. Use the agent settings in the Mobaide app on an enrolled phone, or run “mobaide-agent previews allow” on the computer.',
  off: 'Previews are turned off for this computer.',
  offAction: 'Agent settings',
  secureFirstTitle: 'Secure this device first',
  secureFirst:
    'This computer already has a device with end-to-end encryption, so it opens previews only from encrypted devices. This device is not encrypted yet. Secure it once, then open the preview again.',
  secured: 'This device is encrypted now. Open the preview again.',
  secureFirstSetting:
    'This computer already has a device with end-to-end encryption, so only encrypted devices can change its previews. Choose “Secure this computer” on this screen, then try again.',
  relayUnsupported: 'This server does not offer previews.',
  checking: 'Checking previews…',
  unreachable: 'Couldn’t reach the computer. Is it online?',
  retry: 'Try again',
  portOutOfRange: 'Enter a port from 1024 to 65535.',
  opening: 'Opening…',
  blocked: 'The browser blocked the new tab. Open the preview with this link:',
  blockedLink: 'Open the preview',
  linkTitle: 'Open this link?',
  openPreview: 'Open preview',
  openLink: 'Open link',
  linkHint: (port: number) =>
    `It points at port ${String(port)} on the computer. Open preview shows that page through Mobaide; Open link opens it on this device.`,
  allowLabel: 'Allow previews',
  allowHint: (agentName: string) =>
    `Lets you open a website that runs on ${agentName}, such as a dev server, in a browser tab. Turning this off stops every open preview.`,
  allowSaveFailed: (agentName: string) => `Couldn’t save this setting on ${agentName}. Try again.`,
  settingTitle: 'Previews',
  openHint:
    'A preview stays open after its session closes. It stops by itself after 2 hours without use, and at most 24 hours after you opened it.',
  portName: (port: number) => `Port ${String(port)}`,
  sessionClosed: 'Session closed',
  opened: (when: string) => `Opened ${when.charAt(0).toLowerCase()}${when.slice(1)}`,
  stopLabel: (port: number) => `Stop the preview of port ${String(port)}`,
  stopFailed: (port: number) => `Couldn’t stop the preview of port ${String(port)}. Try again.`,
} as const;

/** The computer has enrolled devices, and this one is not encrypted: the user must secure it first. */
export function isSecureFirst(error: unknown): boolean {
  return previewErrorCode(error) === 'secure_channel_required';
}

/** A Stop that failed; null when the preview was closed already, which is what the user asked for. */
export function previewStopErrorText(error: unknown, port: number): string | null {
  return previewErrorCode(error) === 'grant_not_found' ? null : PREVIEW_TEXT.stopFailed(port);
}

/** The agent is in strict mode, and only a phone or a person at the computer can allow previews there. */
export function isBrowserRefused(error: unknown): boolean {
  return previewErrorCode(error) === 'browsers_cannot_weaken';
}

/** One short text for each refusal of the agent and the relay; the server's own message otherwise. */
export function previewErrorText(error: unknown, port: number | null): string {
  switch (previewErrorCode(error)) {
    case 'no_listener':
      return port === null ? 'Nothing listens on that port.' : `Nothing listens on port ${String(port)}.`;
    case 'port_is_agent':
      return 'That port belongs to the Mobaide agent itself.';
    case 'port_out_of_range':
      return PREVIEW_TEXT.portOutOfRange;
    case 'too_many_grants':
      return '8 previews are open on this computer. Stop one first.';
    case 'secure_channel_required':
      return PREVIEW_TEXT.secureFirst;
    case 'grant_not_found':
      return 'That preview closed. Open it again.';
    case 'agent_offline':
      return 'The computer is offline.';
    case 'preview_disabled':
      return 'Previews are off on this server.';
    case 'rate_limited':
      return 'Too many previews opened in the last minute. Try again shortly.';
    case 'budget_exceeded':
      return 'Today’s preview data is used up. Try again tomorrow.';
    case 'strict_mode':
      return PREVIEW_TEXT.strict;
    case 'previews_off':
      return PREVIEW_TEXT.off;
    case 'relay_unsupported':
      return PREVIEW_TEXT.relayUnsupported;
    default:
      if (isApiError(error) && error.message !== '') return error.message;
      return 'Couldn’t open the preview. Try again.';
  }
}
