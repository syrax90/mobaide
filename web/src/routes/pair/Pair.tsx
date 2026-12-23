import { useEffect, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, useLocation, useNavigate } from 'react-router';
import { claimPairing, fetchTrustPin, listAgents } from '../../api/agentRepository';
import { listDevices } from '../../api/deviceRepository';
import { isAuthenticated } from '../../auth/authState';
import { getDeviceId } from '../../auth/deviceIdentity';
import { useSessionStore } from '../../auth/sessionStore';
import { TextAreaField } from '../../components/form/TextAreaField';
import { queryKeys } from '../../lib/queryKeys';
import { decodePairingFragment, type ParsedPairingPayload } from '../../protocol/pairingPayload';
import { readApprovalInput } from '../../securechannel/deviceLink';
import {
  BROWSER_CANNOT_APPROVE,
  ENCRYPTION_COPY,
  PAIRED_OTHER_DEVICES_LINE,
} from '../../securechannel/encryptionCopy';
import { enrolDevice, type EnrolResult } from '../../securechannel/enrol';
import { holdAgentConnections, reloadAccountKeys } from '../../securechannel/runtime';
import { useSelectedAgentStore } from '../../stores/selectedAgentStore';
import { AddAgentGuide } from '../agents/AddAgentGuide';
import {
  AgentBlockNotice,
  BrowsersRefusedSteps,
  SecureSteps,
  useAgentBlock,
  useApprovalDialog,
} from '../agents/AgentEncryption';
import { checkTrustPin, pinTrustKey } from '../../stores/trustPinStore';
import {
  ENROLMENT_KEY_KEPT_MESSAGE,
  WAIT_FOR_ONLINE_TIMEOUT_SECONDS,
  claimErrorMessage,
  enrolFailureMessage,
  expiredMessage,
  expiresInMessage,
} from './pairCopy';
import { checkEnrolmentCode } from './enrolmentCheck';
import {
  clearPairingHandoff,
  readPairingHandoff,
  takeScrubbedPairingCode,
  writePairingHandoff,
} from './pairingHandoff';
import { evaluatePairingInput, type EnrolSecret, type PairState } from './pairMachine';
import { PAIR_PATH, SECURE_PATH, isSecureSearch } from './pairPaths';
import { ReplaceKeyDialog, type ReplaceKeyPrompt } from './ReplaceKeyDialog';
import { RequestApprovalFlow } from './RequestApproval';
import { useWaitForOnline } from './useWaitForOnline';
import { WaitTimedOutPanel } from './WaitTimedOutPanel';

function nowSeconds(): number {
  return Math.floor(Date.now() / 1000);
}

/** The states of a code from `mobaide-agent devices add`, which pairs nothing. */
function isEnrolmentOnly(state: PairState): boolean {
  return (
    state.kind === 'checkingEnrolment' ||
    state.kind === 'confirmingEnrolment' ||
    (state.kind === 'enrolling' && !state.paired) ||
    ((state.kind === 'success' || state.kind === 'error') && state.enrolOnly === true)
  );
}

interface EnrolInput extends EnrolSecret {
  agentId: string;
  friendlyName: string;
  /** A relay claim came before: the computer is paired whatever happens here. */
  paired: boolean;
  /** Recorded only after the agent proved the key of an enrolment code. */
  trust?: { relayUrl: string; trustKeyFp: string };
}

/**
 * Pair an agent from a link, or from a pasted code.
 *
 * **This route is deliberately outside both guards.** `requireAuthMiddleware`
 * would bounce a signed-out visitor before this component ever mounts, and the
 * guard builds its `?next=` from `pathname + search` only — a URL fragment
 * never survives it, and putting the nonce in a query string instead would put
 * it in the relay's access log. So the route is public, captures its own
 * fragment, stashes it, scrubs the URL, and only then sends the visitor to sign
 * in. `RequireAnonymous` is equally wrong here: a signed-in user must be able
 * to open a pairing link.
 */
export function Pair() {
  const location = useLocation();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const authenticated = useSessionStore((state) => isAuthenticated(state.authState));
  const [state, setState] = useState<PairState>({ kind: 'idle' });
  const [pasted, setPasted] = useState('');
  // A browser cannot approve devices: an approval code in the paste box only
  // gets this note, and the code is not kept.
  const [pasteError, setPasteError] = useState<string | null>(null);
  // Bumped to put "Approve this browser" back to its first step.
  const [requestKey, setRequestKey] = useState(0);

  // The stash's in-memory arm. The scrub below takes the fragment away whether
  // or not the `sessionStorage` write landed, so where storage is denied — a
  // private window, a partitioned context — the payload would otherwise be
  // destroyed outright and leave the visitor on an empty paste box with a
  // single-use nonce they can no longer produce. A ref rather than module
  // state: capture and consume are two effects on one mounted component, which
  // is exactly the lifetime this needs, and nothing leaks between instances.
  const handoffRef = useRef<string | null>(null);
  // Counts the codes that arrived, so a link that opens while the page shows
  // the empty paste box is read too.
  const [arrivals, setArrivals] = useState(0);
  // Runs for every fragment, not only the first: a second link that opens
  // while this page is mounted must leave the address bar and the history too.
  // StrictMode runs it twice on mount; the second pass finds the same fragment
  // and does the same work again.
  useEffect(() => {
    if (location.hash === '') return;
    const payload = decodePairingFragment(location.hash);
    if (payload !== null) {
      handoffRef.current = payload;
      // The copy that `main.tsx` took from the same fragment is not needed now.
      takeScrubbedPairingCode();
      // On disk only for the trip through sign-in. A signed-in visitor uses
      // the code from memory in this same pass.
      if (!authenticated) writePairingHandoff(payload);
      setArrivals((count) => count + 1);
      // A new link replaces what the page shows, unless a claim or an
      // enrolment runs: then it waits until that ends.
      setState((current) =>
        current.kind === 'claiming' ||
        current.kind === 'waitingForOnline' ||
        current.kind === 'enrolling' ||
        current.kind === 'idle'
          ? current
          : { kind: 'idle' },
      );
    }
    // `navigate` with `replace`, never `location.hash = ''`: assigning to
    // `location.hash` *pushes* a history entry, so Back would put the nonce
    // right back in the address bar. `replace` is a `replaceState` and keeps
    // the router's own location in sync, which a bare `history.replaceState`
    // would not.
    void navigate(
      { pathname: location.pathname, search: location.search, hash: '' },
      { replace: true },
    );
  }, [location.hash, location.pathname, location.search, navigate, authenticated]);

  // The query of the first visit keeps the "Secure this computer" mode across
  // the sign-in. A ref: the redirect itself changes the query.
  const entrySearchRef = useRef(location.search);
  useEffect(() => {
    if (authenticated) return;
    const next = isSecureSearch(entrySearchRef.current) ? SECURE_PATH : PAIR_PATH;
    void navigate(`/login?next=${encodeURIComponent(next)}`, { replace: true });
  }, [authenticated, navigate]);

  useEffect(() => {
    if (!authenticated || state.kind !== 'idle') return;
    // `main.tsx` took the fragment out of the address bar before the session
    // loaded. The code it found waits in memory, and in `sessionStorage` for a
    // visitor who had to sign in first.
    const early = takeScrubbedPairingCode();
    const stored = handoffRef.current ?? early ?? readPairingHandoff();
    if (stored === null) return;
    // Consumed on read, every arm: a nonce is single-use, so a failed attempt
    // must not be silently retried on the next mount with copy that no longer
    // matches. This also takes the code out of `sessionStorage`.
    handoffRef.current = null;
    clearPairingHandoff();
    setState(evaluatePairingInput(stored, nowSeconds(), checkTrustPin));
  }, [authenticated, state.kind, arrivals]);

  const [replacePrompt, setReplacePrompt] = useState<ReplaceKeyPrompt | null>(null);
  // A page that goes away answers the question with "keep the saved key", so
  // the enrolment settles and nothing waits for an answer that cannot come.
  const replaceAnswerRef = useRef<((replace: boolean) => void) | null>(null);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      replaceAnswerRef.current?.(false);
    };
  }, []);

  const enrol = useMutation({
    mutationFn: (input: EnrolInput): Promise<EnrolResult> =>
      enrolDevice({
        agentId: input.agentId,
        agentKey: input.agentKey,
        pairingSecret: input.pairingSecret,
        confirmReplace: (pinnedFingerprint, newFingerprint) =>
          new Promise<boolean>((resolve) => {
            if (!mountedRef.current) {
              resolve(false);
              return;
            }
            const answer = (replace: boolean) => {
              if (replaceAnswerRef.current !== answer) return;
              replaceAnswerRef.current = null;
              setReplacePrompt(null);
              resolve(replace);
            };
            replaceAnswerRef.current = answer;
            setReplacePrompt({
              friendlyName: input.friendlyName,
              pinnedFingerprint,
              newFingerprint,
              answer,
            });
          }),
      }),
    onSuccess: (result, input) => {
      const { agentId, friendlyName } = input;
      if (result.kind === 'enrolled') {
        if (input.trust !== undefined) pinTrustKey(input.trust.relayUrl, input.trust.trustKeyFp);
        useSelectedAgentStore.getState().setSelectedAgent(agentId);
        setState({
          kind: 'success',
          agentId,
          friendlyName,
          encrypted: true,
          ...(input.paired ? {} : { enrolOnly: true }),
        });
        return;
      }
      // The next code then works with a new read of the keys.
      if (result.kind === 'failed' && result.reason === 'keysUnreadable') void reloadAccountKeys();
      const message =
        result.kind === 'cancelled'
          ? ENROLMENT_KEY_KEPT_MESSAGE
          : enrolFailureMessage(result.reason);
      const refused =
        result.kind === 'failed' && result.reason === 'browsersRefused'
          ? { browsersRefused: true as const }
          : {};
      if (input.paired) {
        useSelectedAgentStore.getState().setSelectedAgent(agentId);
        setState({ kind: 'success', agentId, friendlyName, enrolNotice: message, ...refused });
      } else {
        setState({ kind: 'error', message, enrolOnly: true, ...refused });
      }
    },
    onError: (_error: unknown, input) => {
      const message = enrolFailureMessage('unreachable');
      setState(
        input.paired
          ? {
              kind: 'success',
              agentId: input.agentId,
              friendlyName: input.friendlyName,
              enrolNotice: message,
            }
          : { kind: 'error', message, enrolOnly: true },
      );
    },
  });
  const startEnrol = enrol.mutate;

  // "Secure this computer" on a result opens this same page in the other mode.
  const secureMode = isSecureSearch(location.search);
  useEffect(() => {
    setState((current) => (current.kind === 'success' ? { kind: 'idle' } : current));
  }, [secureMode]);

  // Pairing order: from the claim until the enrolment connection is complete,
  // no other connection to that computer opens.
  const heldAgentId =
    (state.kind === 'waitingForOnline' && state.enrol !== undefined) || state.kind === 'enrolling'
      ? state.agentId
      : null;
  useEffect(() => {
    if (heldAgentId === null) return;
    return holdAgentConnections(heldAgentId);
  }, [heldAgentId]);

  const checkingCode = state.kind === 'checkingEnrolment' ? state.code : null;
  useEffect(() => {
    if (checkingCode === null) return;
    let stale = false;
    void (async () => {
      let next: PairState;
      try {
        const [agents, serverRelayUrl] = await Promise.all([
          queryClient.fetchQuery({ queryKey: queryKeys.agents(), queryFn: listAgents, staleTime: 0 }),
          fetchTrustPin().then(
            (pin) => pin.relayUrl,
            () => null,
          ),
        ]);
        next = await checkEnrolmentCode(checkingCode, agents, serverRelayUrl);
      } catch (error) {
        next = { kind: 'error', message: claimErrorMessage(error) };
      }
      if (!stale) setState(next.kind === 'error' ? { ...next, enrolOnly: true } : next);
    })();
    return () => {
      stale = true;
    };
  }, [checkingCode, queryClient]);

  const claim = useMutation({
    mutationFn: (variables: { payload: ParsedPairingPayload; enrol?: EnrolSecret }) =>
      claimPairing(variables.payload.nonce, variables.payload.trustKeyFp),
    onSuccess: async (result, variables) => {
      // Best-effort, iOS's `try?` rather than Android's throwing refresh: the
      // claim has already succeeded, and failing it here would tell the user
      // pairing broke when only a list refresh did.
      try {
        await queryClient.refetchQueries({ queryKey: queryKeys.agents() });
      } catch {
        // The watcher refreshes again and the WS event invalidates besides.
      }
      setState({
        kind: 'waitingForOnline',
        agentId: result.agentId,
        friendlyName: result.agentFriendlyName,
        wsDelivered: result.wsDelivered,
        attempt: 0,
        ...(variables.enrol === undefined ? {} : { enrol: variables.enrol }),
      });
    },
    onError: (error: unknown) => {
      setState({ kind: 'error', message: claimErrorMessage(error) });
    },
  });

  const wait = useWaitForOnline(
    state.kind === 'waitingForOnline' ? state.agentId : null,
    state.kind === 'waitingForOnline' ? state.attempt : 0,
  );

  // A new computer that a pairing code pinned: the other devices of the
  // account do not get it by themselves. A read that fails or is slow shows
  // no line, and the result never waits for it.
  const pairedNewComputer =
    state.kind === 'success' &&
    state.encrypted === true &&
    state.enrolOnly !== true &&
    state.enrolNotice === undefined;
  const accountDevices = useQuery({
    queryKey: queryKeys.devices(),
    queryFn: listDevices,
    enabled: pairedNewComputer,
    staleTime: 0,
    retry: false,
    meta: { silent: true },
  });
  const otherDevices =
    pairedNewComputer &&
    accountDevices.data !== undefined &&
    accountDevices.data.some(
      (device) => device.deviceId.toLowerCase() !== getDeviceId().toLowerCase(),
    );

  useEffect(() => {
    if (state.kind !== 'waitingForOnline') return;
    if (wait.online) {
      // Point the sessions list at what was just paired, so "Open sessions"
      // lands on the new agent rather than whichever one was sticky before.
      useSelectedAgentStore.getState().setSelectedAgent(state.agentId);
      if (state.enrol !== undefined) {
        // The state leaves `waitingForOnline` in this same pass, so this runs
        // one time for one claim: the secret is good for one connection.
        setState({
          kind: 'enrolling',
          agentId: state.agentId,
          friendlyName: state.friendlyName,
          paired: true,
        });
        startEnrol({
          ...state.enrol,
          agentId: state.agentId,
          friendlyName: state.friendlyName,
          paired: true,
        });
        return;
      }
      setState({
        kind: 'success',
        agentId: state.agentId,
        friendlyName: state.friendlyName,
      });
      return;
    }
    if (wait.timedOut) {
      setState({
        kind: 'waitTimedOut',
        agentId: state.agentId,
        friendlyName: state.friendlyName,
        wsDelivered: state.wsDelivered,
        attempt: state.attempt,
        ...(state.enrol === undefined ? {} : { enrol: state.enrol }),
      });
    }
  }, [state, wait.online, wait.timedOut, startEnrol]);

  if (!authenticated) return null;

  // A pasted pairing code still pairs in the secure mode: then the page says so.
  const securing =
    isEnrolmentOnly(state) ||
    (secureMode && (state.kind === 'idle' || state.kind === 'error'));

  const reset = () => {
    setPasted('');
    setState({ kind: 'idle' });
  };

  const adding = !secureMode && state.kind === 'idle';
  const pasteForm = (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        if (readApprovalInput(pasted) !== null) {
          setPasted('');
          setPasteError(BROWSER_CANNOT_APPROVE);
          return;
        }
        setState(evaluatePairingInput(pasted, nowSeconds(), checkTrustPin));
      }}
    >
      <TextAreaField
        label={secureMode ? 'Code' : 'Pairing code or link'}
        value={pasted}
        onChange={(value) => {
          setPasted(value);
          setPasteError(null);
        }}
        error={pasteError ?? undefined}
        placeholder="MOBA2|https://…"
        hint="Line breaks from a wrapped terminal are fine — they are stripped before the code is read."
        className="pair-input"
        autoCapitalize="off"
        autoCorrect="off"
      />
      <div className="button-row">
        <button
          type="submit"
          className="button button-primary"
          disabled={pasted.trim() === ''}
        >
          Continue
        </button>
        <Link className="button" to="/agents">
          All agents
        </Link>
      </div>
    </form>
  );

  return (
    <section className="auth-card pair-card">
      <h1 className="auth-title">
        {securing ? ENCRYPTION_COPY.secureAction : adding ? 'Add an agent' : 'Pair an agent'}
      </h1>

      {adding && <AddAgentGuide stepHeading="h2" pasteForm={pasteForm} />}

      {state.kind === 'idle' && secureMode && (
        <>
          {/*
            First: a browser that lost its keys (Safari deletes the storage
            of a site after 7 days without a visit) gets them back from a
            phone, with no step at each computer.
          */}
          <section className="secure-option" aria-labelledby="secure-approve-title">
            <h2 id="secure-approve-title">{ENCRYPTION_COPY.approveThisBrowser}</h2>
            <p className="page-note">{ENCRYPTION_COPY.approveThisBrowserHint}</p>
            <RequestApprovalFlow
              key={requestKey}
              untitled
              onDone={() => {
                setRequestKey((current) => current + 1);
              }}
              onFinished={() => {
                void navigate('/agents');
              }}
            />
          </section>
          <h2 className="secure-option-title">{ENCRYPTION_COPY.secureWithCodeTitle}</h2>
          <SecureSteps />
          {pasteForm}
        </>
      )}

      {state.kind === 'confirming' && (
        <div role="dialog" aria-labelledby="pair-confirm-title">
          <h2 id="pair-confirm-title">Pair this agent?</h2>
          <dl className="device-meta">
            <div>
              <dt>Relay</dt>
              <dd>{state.payload.relayUrl}</dd>
            </div>
            <div>
              <dt>Code on the agent host</dt>
              <dd className="device-id">{state.payload.nonce.slice(0, 8)}…</dd>
            </div>
            <div>
              <dt>Expires</dt>
              <dd>{expiresInMessage(state.payload.expUnix, nowSeconds())}</dd>
            </div>
          </dl>
          {/*
            RFC 8628 §5.4's remote-phishing mitigation, and the reason this
            confirm step exists at all. A pairing link works for whoever opens
            it: an attacker can run `pair-qr` against the real relay on their
            own machine and mail the link on, and every field above would look
            correct, because the relay really is ours. Only the code the user
            can read off their own terminal distinguishes the two.
          */}
          <p className="page-note">
            Check those first characters match the code printed on the machine you are
            pairing. If someone sent you this link, do not continue — pairing gives them
            a session on your account.
          </p>
          <div className="button-row">
            <button
              type="button"
              className="button button-primary"
              onClick={() => {
                const { payload } = state;
                // Trust-on-first-use is recorded here, not during validation:
                // this click is the first moment the user has actually vouched
                // for the payload, and a pin written earlier could be planted
                // by any link they merely opened.
                pinTrustKey(payload.relayUrl, payload.trustKeyFp);
                const secret = state.enrol === undefined ? {} : { enrol: state.enrol };
                setState({ kind: 'claiming', payload, ...secret });
                claim.mutate({ payload, ...secret });
              }}
            >
              Pair
            </button>
            <button type="button" className="button" onClick={reset}>
              Cancel
            </button>
          </div>
        </div>
      )}

      {state.kind === 'checkingEnrolment' && (
        <p className="page-note" role="status" aria-live="polite">
          Checking the code…
        </p>
      )}

      {state.kind === 'confirmingEnrolment' && (
        <div role="dialog" aria-labelledby="pair-enrol-title">
          <h2 id="pair-enrol-title">Secure &lsquo;{state.friendlyName}&rsquo;?</h2>
          <dl className="device-meta">
            <div>
              <dt>Computer</dt>
              <dd>{state.friendlyName}</dd>
            </div>
            <div>
              <dt>{ENCRYPTION_COPY.fingerprintLabel}</dt>
              <dd className="device-id">{state.fingerprint}</dd>
            </div>
            <div>
              <dt>Expires</dt>
              <dd>{expiresInMessage(state.code.expUnix, nowSeconds())}</dd>
            </div>
          </dl>
          {/*
            The same remote-phishing rule as the pairing confirm above: a link
            works for whoever opens it. The fingerprint is what the user can
            read off their own terminal.
          */}
          <p className="page-note">
            {ENCRYPTION_COPY.replaceKeyBody} The fingerprint must match the output of{' '}
            <code>mobaide-agent key</code> on that computer.
          </p>
          <div className="button-row">
            <button
              type="button"
              className="button button-primary"
              onClick={() => {
                const { code, friendlyName } = state;
                if (code.expUnix <= nowSeconds()) {
                  setState({
                    kind: 'error',
                    message: expiredMessage(code.expUnix, nowSeconds()),
                    enrolOnly: true,
                  });
                  return;
                }
                setState({ kind: 'enrolling', agentId: code.agentId, friendlyName, paired: false });
                startEnrol({
                  agentId: code.agentId,
                  friendlyName,
                  agentKey: code.agentKey,
                  pairingSecret: code.pairingSecret,
                  paired: false,
                  trust: { relayUrl: code.relayUrl, trustKeyFp: code.trustKeyFp },
                });
              }}
            >
              {ENCRYPTION_COPY.secureAction}
            </button>
            <button type="button" className="button" onClick={reset}>
              Cancel
            </button>
          </div>
        </div>
      )}

      {state.kind === 'enrolling' && (
        <p className="page-note" role="status" aria-live="polite">
          Securing the connection to &lsquo;{state.friendlyName}&rsquo;…
        </p>
      )}

      {replacePrompt !== null && <ReplaceKeyDialog prompt={replacePrompt} />}

      {state.kind === 'claiming' && (
        <p className="page-note" role="status" aria-live="polite">
          Claiming the pairing code…
        </p>
      )}

      {state.kind === 'waitingForOnline' && (
        <div role="status" aria-live="polite">
          <h2>Waiting for &lsquo;{state.friendlyName}&rsquo; to come online…</h2>
          <p className="page-note">
            The relay has the pairing request. The agent still has to pick up its
            credentials and connect back.
          </p>
          <p className="page-note">
            Elapsed {wait.elapsedSeconds}s / {WAIT_FOR_ONLINE_TIMEOUT_SECONDS}s
          </p>
          <div className="button-row">
            <button type="button" className="button" onClick={reset}>
              Stop waiting
            </button>
          </div>
        </div>
      )}

      {state.kind === 'waitTimedOut' && (
        <WaitTimedOutPanel
          friendlyName={state.friendlyName}
          wsDelivered={state.wsDelivered}
          onKeepWaiting={() => {
            setState({
              kind: 'waitingForOnline',
              agentId: state.agentId,
              friendlyName: state.friendlyName,
              wsDelivered: state.wsDelivered,
              attempt: state.attempt + 1,
              ...(state.enrol === undefined ? {} : { enrol: state.enrol }),
            });
          }}
        />
      )}

      {state.kind === 'success' && state.enrolNotice !== undefined && (
        // The pairing stays: the relay claim worked. But the enrolment did not,
        // so this is no success message. It says what is true and what to do.
        <div role="alert">
          <h2>
            &lsquo;{state.friendlyName}&rsquo; {ENCRYPTION_COPY.pairedNotEnrolled}
          </h2>
          <p className="auth-error">{state.enrolNotice}</p>
          {state.browsersRefused === true && <BrowsersRefusedSteps />}
          <p className="page-note">{ENCRYPTION_COPY.pairedNotEnrolledNext}</p>
          <SecureSteps />
          <div className="button-row">
            <Link className="button button-primary" to={SECURE_PATH} onClick={reset}>
              {ENCRYPTION_COPY.secureAction}
            </Link>
            <Link className="button" to="/agents">
              All agents
            </Link>
          </div>
        </div>
      )}

      {state.kind === 'success' && state.enrolNotice === undefined && state.encrypted !== true && (
        <PairedWithoutCode agentId={state.agentId} friendlyName={state.friendlyName} />
      )}

      {state.kind === 'success' && state.encrypted === true && (
        <div role="status" aria-live="polite">
          <h2>&lsquo;{state.friendlyName}&rsquo; is secured</h2>
          <p className="page-note">{ENCRYPTION_COPY.encryptedDetail}</p>
          {otherDevices && <p className="page-note">{PAIRED_OTHER_DEVICES_LINE}</p>}
          <div className="button-row">
            <Link className="button button-primary" to="/">
              Open sessions
            </Link>
            <Link className="button" to="/agents">
              All agents
            </Link>
          </div>
        </div>
      )}

      {state.kind === 'error' && (
        <div role="alert">
          <h2>{securing ? ENCRYPTION_COPY.secureFailed : 'Pairing failed'}</h2>
          <p className="auth-error">{state.message}</p>
          {state.browsersRefused === true && <BrowsersRefusedSteps />}
          <div className="button-row">
            <button type="button" className="button button-primary" onClick={reset}>
              Try again
            </button>
            <Link className="button" to="/agents">
              All agents
            </Link>
          </div>
        </div>
      )}
    </section>
  );
}

/**
 * The result of a `MOBA1` code, which pairs a computer but enrols no device:
 * what still blocks this browser, or nothing when it held a key already.
 */
function PairedWithoutCode({ agentId, friendlyName }: { agentId: string; friendlyName: string }) {
  const block = useAgentBlock(agentId);
  // Outside the block notice: an approval pins the computer and the notice goes.
  const approval = useApprovalDialog();
  return (
    <div role="status" aria-live="polite">
      <h2>
        &lsquo;{friendlyName}&rsquo;{' '}
        {block === null ? 'paired and online' : ENCRYPTION_COPY.pairedNotEnrolled}
      </h2>
      {block !== null && (
        <AgentBlockNotice block={block} onApproveFromOtherDevice={approval.open} />
      )}
      {approval.dialog}
      <div className="button-row">
        {block === null && (
          <Link className="button button-primary" to="/">
            Open sessions
          </Link>
        )}
        <Link className="button" to="/agents">
          All agents
        </Link>
      </div>
    </div>
  );
}
