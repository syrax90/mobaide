import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { listAgents, type Agent } from '../../api/agentRepository';
import { CopyableCode } from '../../components/CopyableCode';
import { Modal } from '../../components/Modal';
import { QrCode } from '../../components/QrCode';
import { queryKeys, wsBackedQueryOptions } from '../../lib/queryKeys';
import {
  APPROVAL_REFUSED_COPY,
  ENCRYPTION_COPY,
  GET_APPROVAL_COPY,
  allQueuedLine,
  approvalNeedsUpdateDetail,
  approvalPendingDetail,
  approvedByTicketLine,
  approvedComputersLine,
  waitingComputersLine,
  expiresInLabel,
  noComputerApprovedLine,
  notIncludedLine,
} from '../../securechannel/encryptionCopy';
import {
  endLink,
  pinLinkedAgents,
  pollLink,
  startLink,
  type KeysUnavailable,
  type PendingLink,
  type PinOutcome,
} from '../../securechannel/linkDevice';
import { supportsSecureChannel, useAgentEncryption } from '../../securechannel/encryptionState';
import { reloadAccountKeys, useSecureChannelStore } from '../../securechannel/runtime';
import { ReplaceKeyDialog, type ReplaceKeyPrompt } from './ReplaceKeyDialog';

/** PROTOCOL.md "Secure channel device approval", new device step 3. */
const POLL_INTERVAL_MS = 2_000;
const LOCAL_EXPIRY_GRACE_SECONDS = 60;

type Step =
  | { kind: 'idle' }
  /** `reloadKeys`: after "cannot read the keys", read them again before the link starts. */
  | { kind: 'starting'; reloadKeys?: true }
  | { kind: 'startFailed'; message: string; reloadKeys?: true }
  | { kind: 'showing'; link: PendingLink }
  | { kind: 'expired' }
  | { kind: 'checking' }
  | { kind: 'checkFailed' }
  | {
      kind: 'done';
      approverName: string;
      outcomes: PinOutcome[];
      names: Map<string, string>;
      /** Computers that could be encrypted, have no pin here, and that the approval did not name. */
      leftOut: Agent[];
    };

function nowSeconds(): number {
  return Math.floor(Date.now() / 1000);
}

function keysMessage(reason: KeysUnavailable): string {
  switch (reason) {
    case 'signedOut':
      return GET_APPROVAL_COPY.signedOut;
    case 'browserUnsupported':
      return ENCRYPTION_COPY.updateBrowser;
    case 'keysUnreadable':
      return `${ENCRYPTION_COPY.keysUnreadable} ${ENCRYPTION_COPY.keysUnreadableDetailWeb}`;
  }
}

function outcomeText(outcome: PinOutcome, approverName: string): string {
  switch (outcome.status) {
    case 'pinned':
    case 'same':
      return outcome.order === 'queued'
        ? `${ENCRYPTION_COPY.approvalPending} ${approvalPendingDetail(approverName)}`
        : GET_APPROVAL_COPY.ready;
    case 'kept':
      return GET_APPROVAL_COPY.keptKey;
    case 'failed':
      return GET_APPROVAL_COPY.pinFailed;
  }
}

/**
 * The result of a computer that this device brings its approval ticket to: the
 * state as it is now, until the computer took the ticket. The colour follows
 * the text.
 */
function TicketOutcome({ agentId, online }: { agentId: string; online: boolean }) {
  const state = useAgentEncryption({ agentId, online, agentProtocolVersion: null });
  switch (state.kind) {
    case 'ticketHeld':
      return (
        <span className="approval-result-waiting">
          {approvedByTicketLine(state.approverName, state.online)}
        </span>
      );
    case 'ticketUnread':
      return (
        <span className="approval-result-waiting">
          {ENCRYPTION_COPY.approvalNeedsUpdate} {approvalNeedsUpdateDetail(state.approverName)}
        </span>
      );
    case 'approvalRefused':
      return (
        <span className="approval-result-refused">
          {APPROVAL_REFUSED_COPY[state.reason]} {ENCRYPTION_COPY.approvalRefusedDetail}
        </span>
      );
    case 'browsersRefused':
      return <span className="approval-result-refused">{ENCRYPTION_COPY.browsersRefused}</span>;
    case 'keyChanged':
      return <span className="approval-result-refused">{ENCRYPTION_COPY.keyChanged}</span>;
    case 'encrypted':
      return <span className="approval-result-ok">{GET_APPROVAL_COPY.ready}</span>;
    default:
      return <span className="approval-result-waiting">{GET_APPROVAL_COPY.checking}</span>;
  }
}

interface RequestApprovalFlowProps {
  /** Make the code at once: the user chose this way already. */
  autoStart?: boolean;
  /** The id of the step title. */
  titleId?: string;
  /** Hides the title: the page that holds the flow names it. */
  untitled?: boolean;
  /** Cancel, and Done when `onFinished` is not given. */
  onDone?: () => void;
  /** Only the Done button after a success; `onDone` when not given. */
  onFinished?: () => void;
}

/**
 * The new device (PROTOCOL.md "Secure channel device approval"): a code that
 * an enrolled device approves, shown as a QR code and as text. The link secret
 * lives in this component's state only, and goes when the flow ends.
 */
export function RequestApprovalFlow({
  autoStart = false,
  titleId,
  untitled = false,
  onDone,
  onFinished,
}: RequestApprovalFlowProps) {
  const queryClient = useQueryClient();
  // Reads the list that the flow fetched, as the online notices keep it; it
  // asks for nothing itself.
  const agentList = useQuery({
    queryKey: queryKeys.agents(),
    queryFn: listAgents,
    ...wsBackedQueryOptions,
    enabled: false,
  });
  const [step, setStep] = useState<Step>(autoStart ? { kind: 'starting' } : { kind: 'idle' });
  const [now, setNow] = useState(nowSeconds);
  const [replacePrompt, setReplacePrompt] = useState<ReplaceKeyPrompt | null>(null);
  const replaceAnswerRef = useRef<((replace: boolean) => void) | null>(null);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      replaceAnswerRef.current?.(false);
    };
  }, []);

  const starting = step.kind === 'starting';
  const reloadKeys = step.kind === 'starting' && step.reloadKeys === true;
  useEffect(() => {
    if (!starting) return;
    let stale = false;
    void (reloadKeys ? reloadAccountKeys() : Promise.resolve()).then(startLink).then(
      (result) => {
        if (stale) {
          if (result.kind === 'started') endLink(result.link);
          return;
        }
        switch (result.kind) {
          case 'started':
            setNow(nowSeconds());
            setStep({ kind: 'showing', link: result.link });
            return;
          case 'keysUnavailable':
            setStep({
              kind: 'startFailed',
              message: keysMessage(result.reason),
              ...(result.reason === 'keysUnreadable' ? { reloadKeys: true as const } : {}),
            });
            return;
          case 'tooMany':
            setStep({ kind: 'startFailed', message: GET_APPROVAL_COPY.tooMany });
            return;
          case 'failed':
            setStep({ kind: 'startFailed', message: GET_APPROVAL_COPY.startFailed });
        }
      },
      () => {
        if (!stale) setStep({ kind: 'startFailed', message: GET_APPROVAL_COPY.startFailed });
      },
    );
    return () => {
      stale = true;
    };
  }, [starting, reloadKeys]);

  const link = step.kind === 'showing' ? step.link : null;

  // A link that the screen no longer shows is deleted: on cancel, on a new
  // code, and when the screen goes away.
  useEffect(() => {
    if (link === null) return;
    return () => {
      endLink(link);
    };
  }, [link]);

  const confirmReplace = useCallback(
    (names: Map<string, string>) =>
      (agentId: string, pinnedFingerprint: string, newFingerprint: string) =>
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
            friendlyName: names.get(agentId) ?? agentId,
            pinnedFingerprint,
            newFingerprint,
            answer,
          });
        }),
    [],
  );

  // The countdown, and the ask every 2 s.
  useEffect(() => {
    if (link === null) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    // The relay's `404` ends the link. The clock of this device ends it only
    // a grace period later, in case it runs ahead of the relay's, or the asks
    // keep failing.
    const tick = setInterval(() => {
      const current = nowSeconds();
      setNow(current);
      if (current >= link.expiresAt + LOCAL_EXPIRY_GRACE_SECONDS) {
        stopped = true;
        setStep({ kind: 'expired' });
      }
    }, 1_000);
    const ask = async () => {
      if (stopped) return;
      const poll = await pollLink(link);
      if (stopped) return;
      switch (poll.kind) {
        case 'waiting':
        case 'error':
          timer = setTimeout(() => void ask(), POLL_INTERVAL_MS);
          return;
        case 'expired':
          stopped = true;
          setStep({ kind: 'expired' });
          return;
        // Leaving the "showing" step deletes the link (the effect above).
        case 'invalid':
          stopped = true;
          setStep({ kind: 'checkFailed' });
          return;
        case 'ready': {
          stopped = true;
          setStep({ kind: 'checking' });
          let agents: Agent[] = [];
          try {
            agents = await queryClient.fetchQuery({
              queryKey: queryKeys.agents(),
              queryFn: listAgents,
              staleTime: 0,
            });
          } catch {
            // Names only: the agent ID stands in for a missing one.
          }
          const names = new Map(agents.map((agent) => [agent.agentId, agent.name]));
          const pinned = await pinLinkedAgents(link, poll.linked, confirmReplace(names));
          if (!mountedRef.current) return;
          if (pinned.kind === 'failed') {
            setStep({ kind: 'checkFailed' });
            return;
          }
          await queryClient.invalidateQueries({ queryKey: queryKeys.agents() });
          if (!mountedRef.current) return;
          const included = new Set(pinned.outcomes.map((outcome) => outcome.agentId));
          const pinnedNow = useSecureChannelStore.getState().pinned;
          setStep({
            kind: 'done',
            approverName: pinned.approverName,
            outcomes: pinned.outcomes,
            names,
            leftOut: agents.filter(
              (agent) =>
                !included.has(agent.agentId) &&
                !pinnedNow.has(agent.agentId) &&
                supportsSecureChannel(agent.agentProtocolVersion),
            ),
          });
        }
      }
    };
    timer = setTimeout(() => void ask(), POLL_INTERVAL_MS);
    return () => {
      stopped = true;
      clearInterval(tick);
      if (timer !== undefined) clearTimeout(timer);
    };
  }, [link, queryClient, confirmReplace]);

  const newCode = () => {
    setStep({ kind: 'starting' });
  };

  const title = untitled ? null : <h2 id={titleId}>{GET_APPROVAL_COPY.title}</h2>;
  const cancel = onDone === undefined ? null : (
    <button type="button" className="button" onClick={onDone}>
      {GET_APPROVAL_COPY.cancel}
    </button>
  );

  const finish = onFinished ?? onDone;
  let body;
  switch (step.kind) {
    case 'idle':
      body = (
        <div className="button-row">
          <button type="button" className="button button-primary" onClick={newCode}>
            {GET_APPROVAL_COPY.showCode}
          </button>
        </div>
      );
      break;
    case 'starting':
      body = (
        <p className="page-note" role="status" aria-live="polite">
          {GET_APPROVAL_COPY.starting}
        </p>
      );
      break;
    case 'startFailed': {
      const again: Step =
        step.reloadKeys === true ? { kind: 'starting', reloadKeys: true } : { kind: 'starting' };
      body = (
        <div role="alert">
          <p className="auth-error">{step.message}</p>
          <div className="button-row">
            <button
              type="button"
              className="button button-primary"
              onClick={() => {
                setStep(again);
              }}
            >
              {ENCRYPTION_COPY.tryAgain}
            </button>
            {cancel}
          </div>
        </div>
      );
      break;
    }
    case 'showing':
      body = (
        <>
          <ol className="encryption-steps">
            <li>{GET_APPROVAL_COPY.stepOpen}</li>
            <li>{GET_APPROVAL_COPY.stepScan}</li>
          </ol>
          <div className="approval-code">
            <QrCode value={step.link.code} label={GET_APPROVAL_COPY.qrLabel} />
          </div>
          <CopyableCode label={GET_APPROVAL_COPY.codeLabel} value={step.link.code} />
          <p className="encryption-hint">{GET_APPROVAL_COPY.secretNote}</p>
          <p className="page-note" role="status" aria-live="off">
            {GET_APPROVAL_COPY.waiting} {expiresInLabel(step.link.expiresAt - now)}
          </p>
          {cancel !== null && <div className="button-row">{cancel}</div>}
        </>
      );
      break;
    case 'expired':
      body = (
        <div role="alert">
          <p className="auth-error">{GET_APPROVAL_COPY.expired}</p>
          <div className="button-row">
            <button type="button" className="button button-primary" onClick={newCode}>
              {GET_APPROVAL_COPY.newCode}
            </button>
            {cancel}
          </div>
        </div>
      );
      break;
    case 'checking':
      body = (
        <p className="page-note" role="status" aria-live="polite">
          {GET_APPROVAL_COPY.checking}
        </p>
      );
      break;
    case 'checkFailed':
      body = (
        <div role="alert">
          <p className="auth-error">{GET_APPROVAL_COPY.checkFailed}</p>
          <div className="button-row">
            <button type="button" className="button button-primary" onClick={newCode}>
              {GET_APPROVAL_COPY.newCode}
            </button>
            {cancel}
          </div>
        </div>
      );
      break;
    case 'done': {
      // Usable now: pinned, and the agent took the order. A queued one waits
      // until the approving device reaches that computer. A computer that
      // this device brings a ticket to can still refuse it: its row shows the
      // state as it is now, so the title makes no promise for it.
      const approved = step.outcomes.filter(
        (outcome) => outcome.status === 'pinned' || outcome.status === 'same',
      );
      const waiting = approved.filter((outcome) => outcome.order === 'queued').length;
      const carried = approved.filter((outcome) => outcome.order === 'ticket').length;
      const usableNow = approved.length - waiting - carried;
      // With no usable computer, the reason is the result.
      const resultTitle =
        usableNow > 0
          ? approvedComputersLine(usableNow)
          : carried > 0
            ? GET_APPROVAL_COPY.received
            : waiting > 0
              ? allQueuedLine(step.approverName)
              : step.outcomes.length === 0
                ? noComputerApprovedLine(step.approverName)
                : step.outcomes.every((outcome) => outcome.status === 'kept')
                  ? GET_APPROVAL_COPY.keptKey
                  : GET_APPROVAL_COPY.pinFailed;
      body = (
        <div role="status">
          <p className="encryption-title">{resultTitle}</p>
          {usableNow > 0 && waiting > 0 && (
            <p className="page-note approval-result-waiting">
              {waitingComputersLine(waiting, step.approverName)}
            </p>
          )}
          {step.outcomes.length > 0 && (
            <ul className="approval-results">
              {step.outcomes.map((outcome) => (
                <li key={outcome.agentId}>
                  <span className="approval-result-name">
                    {step.names.get(outcome.agentId) ?? outcome.agentId}
                  </span>
                  {outcome.order === 'ticket' &&
                  (outcome.status === 'pinned' || outcome.status === 'same') ? (
                    <TicketOutcome
                      agentId={outcome.agentId}
                      online={
                        agentList.data?.some(
                          (agent) => agent.agentId === outcome.agentId && agent.online,
                        ) === true
                      }
                    />
                  ) : (
                    <span
                      className={
                        outcome.status === 'pinned' || outcome.status === 'same'
                          ? outcome.order === 'queued'
                            ? 'approval-result-waiting'
                            : 'approval-result-ok'
                          : 'approval-result-refused'
                      }
                    >
                      {outcomeText(outcome, step.approverName)}
                    </span>
                  )}
                </li>
              ))}
            </ul>
          )}
          {step.leftOut.map((agent) => (
            <p key={agent.agentId} className="page-note">
              {notIncludedLine(agent.name, step.approverName)}
            </p>
          ))}
          {finish !== undefined && (
            <div className="button-row">
              <button type="button" className="button button-primary" onClick={finish}>
                {GET_APPROVAL_COPY.done}
              </button>
            </div>
          )}
        </div>
      );
      break;
    }
  }

  return (
    <>
      {title}
      {body}
      {replacePrompt !== null && <ReplaceKeyDialog prompt={replacePrompt} />}
    </>
  );
}

/** The new-device flow in its own dialog: from a computer's encryption state, and from the account's devices. */
export function RequestApprovalDialog({ onClose }: { onClose: () => void }) {
  const titleId = useId();
  return (
    <Modal labelledBy={titleId} onClose={onClose}>
      <RequestApprovalFlow autoStart titleId={titleId} onDone={onClose} />
    </Modal>
  );
}
