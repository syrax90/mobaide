/**
 * The pairing screen's state, as a pure module.
 *
 * Mirrors Android's `QrPairingState` (Idle / Confirming / Claiming /
 * WaitingForOnline / WaitTimedOut / Success / Error) and its iOS port. `error`
 * is a refused or unsent claim; `waitTimedOut` is a claim that succeeded whose
 * agent has not connected back yet — it stays paired, and "Keep waiting"
 * re-enters `waitingForOnline` with the next `attempt`. The signed-out case
 * has no state of its own: a deep link can land on a signed-out browser, but
 * `Pair.tsx` redirects to sign-in and renders nothing, so the machine never
 * observes it.
 *
 * Keeping the gate pure is what makes the ordering testable. It matters: the
 * expiry check runs **before** the trust check on both mobile clients (Android
 * pins it in `AgentListViewModelQrPairingTest.skipsTrustKeyCheck`), so a stale
 * code is never compared against the pin store — otherwise a screenshot from
 * before a legitimate key rotation would trip the MITM refusal.
 */
import type {
  ParsedPairingPayload,
  ParsedPairingPayloadV2,
} from '../../protocol/pairingPayload';
import {
  isEnrolmentCode,
  isMoba2,
  parsePairingCode,
  readPairingInput,
} from '../../protocol/pairingPayload';
import type { TrustPinResult } from '../../stores/trustPinStore';
import {
  MALFORMED_PAYLOAD_MESSAGE,
  expiredMessage,
  trustMismatchMessage,
} from './pairCopy';

/**
 * What a `MOBA2` code adds to the claim: the agent key and the one-time secret
 * that enrol this device for the secure channel. It lives only in this state,
 * in memory, until the enrolment connection used it.
 */
export interface EnrolSecret {
  agentKey: string;
  pairingSecret: string;
}

export type PairState =
  | { kind: 'idle' }
  | { kind: 'confirming'; payload: ParsedPairingPayload; enrol?: EnrolSecret }
  | { kind: 'claiming'; payload: ParsedPairingPayload; enrol?: EnrolSecret }
  | {
      kind: 'waitingForOnline';
      agentId: string;
      friendlyName: string;
      wsDelivered: boolean | null;
      /** Bumped by "Keep waiting" so the watcher restarts its clock. */
      attempt: number;
      enrol?: EnrolSecret;
    }
  | {
      kind: 'waitTimedOut';
      agentId: string;
      friendlyName: string;
      wsDelivered: boolean | null;
      attempt: number;
      enrol?: EnrolSecret;
    }
  /** An enrolment code: is its computer in this account, on this server? */
  | { kind: 'checkingEnrolment'; code: ParsedPairingPayloadV2 }
  | {
      kind: 'confirmingEnrolment';
      code: ParsedPairingPayloadV2;
      friendlyName: string;
      /** Of the agent key in the code, to compare with `mobaide-agent key`. */
      fingerprint: string;
    }
  /** The enrolment connection runs. `paired`: a relay claim came before it. */
  | {
      kind: 'enrolling';
      agentId: string;
      friendlyName: string;
      paired: boolean;
    }
  | {
      kind: 'success';
      agentId: string;
      friendlyName: string;
      /** The device is enrolled: traffic to this computer is encrypted. */
      encrypted?: boolean;
      /** The computer is paired, but the enrolment failed for this reason. */
      enrolNotice?: string;
      /** That reason is the open result `browsers_refused`: show the ways to allow browsers. */
      browsersRefused?: true;
      /** The end of a `mobaide-agent devices add` code, which paired nothing. */
      enrolOnly?: true;
    }
  | { kind: 'error'; message: string; enrolOnly?: true; browsersRefused?: true };

/**
 * Turn raw pasted or deep-linked text into the next state.
 *
 * The trust check is injected rather than imported so the ordering above can be
 * asserted without a storage stub. It must be a **read** — this function runs
 * on unconfirmed, attacker-authorable input, so pinning here would let a link
 * write a permanent trust decision (see `checkTrustPin`).
 */
export function evaluatePairingInput(
  raw: string,
  nowSeconds: number,
  checkTrust: (relayUrl: string, fingerprint: string) => TrustPinResult,
): PairState {
  const text = readPairingInput(raw);
  if (text === null) return { kind: 'error', message: MALFORMED_PAYLOAD_MESSAGE };
  const code = parsePairingCode(text);
  if (code === null) return { kind: 'error', message: MALFORMED_PAYLOAD_MESSAGE };
  if (code.expUnix <= nowSeconds) {
    return { kind: 'error', message: expiredMessage(code.expUnix, nowSeconds) };
  }
  const trust = checkTrust(code.relayUrl, code.trustKeyFp);
  if (trust.verdict === 'mismatch') {
    return { kind: 'error', message: trustMismatchMessage(code.relayUrl) };
  }
  if (!isMoba2(code)) return { kind: 'confirming', payload: code };
  // No relay claim: the computer is paired already, and the code enrols this
  // device with it.
  if (isEnrolmentCode(code)) return { kind: 'checkingEnrolment', code };
  // A pairing code: the same claim as MOBA1, then the enrolment.
  return {
    kind: 'confirming',
    payload: {
      version: code.version,
      relayUrl: code.relayUrl,
      nonce: code.nonce,
      trustKeyFp: code.trustKeyFp,
      expUnix: code.expUnix,
    },
    enrol: { agentKey: code.agentKey, pairingSecret: code.pairingSecret },
  };
}
