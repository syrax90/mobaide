/**
 * Copy of cloud voice input, shared by the chooser, the settings and the
 * dictation dialog. Android `CloudVoiceCopy` and iOS `CloudVoiceCopy` hold
 * the same text.
 */
import type { CloudVoice } from '../protocol/dto/cloudVoice';
import { formatAllowance } from './voiceEngine';

export const CLOUD_VOICE_NAME = 'Mobaide Cloud';
export const LOCAL_VOICE_NAME = 'On this computer';

export const CLOUD_VOICE_SUMMARY = 'Works right away. Nothing to install on your computer.';

/** Shown wherever Mobaide Cloud can be chosen, so before the first cloud recording. */
export const CLOUD_VOICE_ENCRYPTION_NOTE =
  'Mobaide Cloud audio is not end-to-end encrypted: Mobaide’s speech service receives it and turns it into text.';

export const LOCAL_VOICE_ENCRYPTION_NOTE =
  'Audio for voice input on this computer is end-to-end encrypted.';

export const CLOUD_VOICE_RETENTION =
  'The audio is not kept. The text is kept for a short time to prevent abuse.';

export function cloudVoiceDetails(cloud: CloudVoice): string {
  const perDay = hasDailyLimit(cloud)
    ? ` and ${formatAllowance(cloud.usage.limit_seconds)} per day`
    : '';
  return (
    `${CLOUD_VOICE_ENCRYPTION_NOTE} ${CLOUD_VOICE_RETENTION} ` +
    `Up to ${formatAllowance(cloud.limits.max_seconds)} per recording${perDay}.`
  );
}

/** A `limit_seconds` of 0 means the server sets no daily limit. */
export function hasDailyLimit(cloud: CloudVoice): boolean {
  return cloud.usage.limit_seconds > 0;
}

export function localVoiceSummary(agentName: string): string {
  return `Private: ${agentName} turns your speech into text itself.`;
}

export function localVoiceAudioNote(agentName: string): string {
  return `The audio goes to ${agentName} end-to-end encrypted and is never stored.`;
}

export const VOICE_REVIEW_NOTE =
  'The text appears for you to review and is never sent on its own.';
