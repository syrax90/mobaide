import { isAuthenticated } from '../auth/authState';
import { useSessionStore } from '../auth/sessionStore';
import {
  isEnrolmentCode,
  isMoba2,
  parsePairingCode,
  type ParsedPairingPayloadV2,
} from '../protocol/pairingPayload';
import { enrolDevice } from './enrol';
import { markAgentsAsked } from './runtime';

/** The expiry of the last code that enrolled this browser. It holds no secret. */
const DONE_KEY = 'mobaide-dev-enrolled';
const ATTEMPTS = 5;
const RETRY_DELAY_MS = 2_000;

/**
 * Manual-stack convenience: `tests/e2e/manual_stack.py up --web` gives the page
 * one enrolment code, and the page enrols this browser with it after the
 * sign-in, with no dialog. The iOS and Android debug builds do the same.
 *
 * The code comes from the developer's own shell through the dev server, never
 * from a link, so it skips the confirm step of the pairing page. The same two
 * gates as in `devLogin.ts` keep it out of a shipped bundle: `vite build`
 * bakes `__MOBAIDE_DEV_ENROL_CODE__` as null, and `DEV` is false there.
 */
export function devEnrolmentCode(): ParsedPairingPayloadV2 | null {
  if (!import.meta.env.DEV || __MOBAIDE_DEV_ENROL_CODE__ === null) return null;
  const code = parsePairingCode(__MOBAIDE_DEV_ENROL_CODE__);
  return code !== null && isMoba2(code) && isEnrolmentCode(code) ? code : null;
}

export function startDevEnrolment(code = devEnrolmentCode()): void {
  if (code === null || localStorage.getItem(DONE_KEY) === String(code.expUnix)) return;
  if (code.expUnix <= Date.now() / 1000) {
    console.info('[dev] the enrolment code expired; run `manual_stack.py devices add`');
    return;
  }
  let started = false;
  const start = (): void => {
    const { authState, session } = useSessionStore.getState();
    if (started || session === null || !isAuthenticated(authState)) return;
    started = true;
    unsubscribe();
    void enrol(code, session.userId);
  };
  const unsubscribe = useSessionStore.subscribe(start);
  start();
}

async function enrol(code: ParsedPairingPayloadV2, userId: string): Promise<void> {
  for (let attempt = 0; attempt < ATTEMPTS; attempt += 1) {
    if (attempt > 0) await new Promise((resolve) => setTimeout(resolve, RETRY_DELAY_MS));
    // The prompt "Encrypt this device" must not open while this runs.
    await markAgentsAsked(userId, [code.agentId]);
    const result = await enrolDevice({
      agentId: code.agentId,
      agentKey: code.agentKey,
      pairingSecret: code.pairingSecret,
      // A saved key of an earlier stack.
      confirmReplace: () => Promise.resolve(true),
    });
    if (result.kind === 'enrolled') {
      localStorage.setItem(DONE_KEY, String(code.expUnix));
      return;
    }
    // Another browser used the code: a retry cannot help.
    if (result.kind === 'failed' && result.reason === 'pairingRefused') break;
  }
  console.warn('[dev] this browser is not enrolled; run `manual_stack.py devices add`');
}
