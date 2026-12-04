import {
  normalizeRelayUrl,
  type ParsedPairingPayloadV2,
} from '../../protocol/pairingPayload';
import { keyFingerprint, keyFromHex } from '../../securechannel/keyFingerprint';
import {
  ENROLMENT_OTHER_SERVER_MESSAGE,
  ENROLMENT_UNKNOWN_AGENT_MESSAGE,
  MALFORMED_PAYLOAD_MESSAGE,
} from './pairCopy';
import type { PairState } from './pairMachine';

/**
 * An enrolment code skips the relay claim. The one check is that its computer
 * belongs to the signed-in account; the handshake then fails for a wrong
 * agent key before any secret is readable.
 *
 * The relay URL of the code is not checked: the URL that the computer knows
 * for the relay often differs from the one this browser uses for the same
 * relay (a dev proxy, a host alias, a separate web origin). It only selects
 * the error text for a computer that is not in the account. "A different
 * server" needs a server URL that is known and that differs: `serverRelayUrl`
 * is `null` when the lookup failed, and then that text is never shown.
 */
export async function checkEnrolmentCode(
  code: ParsedPairingPayloadV2,
  agents: readonly { agentId: string; name: string }[],
  serverRelayUrl: string | null,
  pageOrigin: string = window.location.origin,
): Promise<PairState> {
  const agent = agents.find((row) => row.agentId === code.agentId);
  if (agent === undefined) {
    const codeRelay = normalizeRelayUrl(code.relayUrl);
    const otherServer =
      serverRelayUrl !== null &&
      normalizeRelayUrl(serverRelayUrl) !== codeRelay &&
      normalizeRelayUrl(pageOrigin) !== codeRelay;
    return {
      kind: 'error',
      message: otherServer ? ENROLMENT_OTHER_SERVER_MESSAGE : ENROLMENT_UNKNOWN_AGENT_MESSAGE,
    };
  }
  const agentKey = keyFromHex(code.agentKey);
  if (agentKey === null) return { kind: 'error', message: MALFORMED_PAYLOAD_MESSAGE };
  return {
    kind: 'confirmingEnrolment',
    code,
    friendlyName: agent.name,
    fingerprint: await keyFingerprint(agentKey),
  };
}
