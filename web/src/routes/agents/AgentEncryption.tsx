import { useCallback, useState, type ReactNode } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router';
import { listAgents, type Agent } from '../../api/agentRepository';
import { queryKeys, wsBackedQueryOptions } from '../../lib/queryKeys';
import {
  APPROVAL_REFUSED_COPY,
  ENCRYPTION_COPY,
  approvalNeedsUpdateDetail,
  approvalPendingDetail,
  approvedByTicketLine,
} from '../../securechannel/encryptionCopy';
import {
  isBlockingEncryption,
  useAgentEncryption,
  type AgentEncryption,
  type EncryptionSubject,
} from '../../securechannel/encryptionState';
import { reloadAccountKeys } from '../../securechannel/runtime';
import { SECURE_PATH } from '../pair/pairPaths';
import { RequestApprovalDialog } from '../pair/RequestApproval';

/** The one line that names the state, the same words on every client. */
export function encryptionLine(state: AgentEncryption): string | null {
  switch (state.kind) {
    case 'loading':
      return null;
    case 'encrypted':
      return ENCRYPTION_COPY.encrypted;
    case 'updateComputer':
      return ENCRYPTION_COPY.updateComputer;
    case 'removed':
      return ENCRYPTION_COPY.removed;
    case 'approvalPending':
      return ENCRYPTION_COPY.approvalPending;
    case 'ticketHeld':
      return approvedByTicketLine(state.approverName, state.online);
    case 'ticketUnread':
      return ENCRYPTION_COPY.approvalNeedsUpdate;
    case 'approvalRefused':
      return APPROVAL_REFUSED_COPY[state.reason];
    case 'browsersRefused':
      return ENCRYPTION_COPY.browsersRefused;
    case 'otherAccount':
      return ENCRYPTION_COPY.otherAccount;
    case 'keyChanged':
      return ENCRYPTION_COPY.keyChanged;
    case 'keysUnreadable':
      return ENCRYPTION_COPY.keysUnreadable;
    case 'browserUnsupported':
      return ENCRYPTION_COPY.updateBrowser;
    case 'notEnrolled':
      return ENCRYPTION_COPY.notEnrolled;
  }
}

function lineTone(state: AgentEncryption): string {
  if (state.kind === 'encrypted') return 'encryption-ok';
  // A held ticket blocks, but it is the expected state after an approval.
  return state.kind === 'ticketHeld' ? 'encryption-open' : 'encryption-blocked';
}

/** The two steps of "Secure this computer" in a browser. */
export function SecureSteps() {
  return (
    <ol className="encryption-steps">
      <li>
        {ENCRYPTION_COPY.secureStepRun} <code>{ENCRYPTION_COPY.secureCommand}</code>
        <br />
        {ENCRYPTION_COPY.secureStepWindows}
      </li>
      <li>{ENCRYPTION_COPY.secureStepPasteWeb}</li>
    </ol>
  );
}

function SecureAction() {
  return (
    <Link className="button" to={SECURE_PATH}>
      {ENCRYPTION_COPY.secureAction}
    </Link>
  );
}

/**
 * The states whose next step is a new code from `mobaide-agent devices add`,
 * or an approval from another device. While an approval is on the way, both
 * stay open, for an approving device that does not come back. A device that
 * holds a ticket needs neither, unless the computer cannot read the ticket.
 */
function needsSecureAction(state: AgentEncryption): boolean {
  return (
    state.kind === 'removed' ||
    state.kind === 'approvalPending' ||
    state.kind === 'ticketUnread' ||
    state.kind === 'approvalRefused' ||
    state.kind === 'otherAccount' ||
    state.kind === 'keyChanged' ||
    state.kind === 'notEnrolled'
  );
}

/** The two ways to let a browser back in that a computer refuses. */
export function BrowsersRefusedSteps() {
  return (
    <ol className="encryption-steps">
      <li>{ENCRYPTION_COPY.browsersRefusedStepPhone}</li>
      <li>
        {ENCRYPTION_COPY.browsersRefusedStepComputer}{' '}
        <code>{ENCRYPTION_COPY.browsersAllowCommand}</code>
      </li>
    </ol>
  );
}

/**
 * The two ways in for a browser that is not enrolled (PROTOCOL.md "Secure
 * channel client rules"): an approval from an enrolled phone, or a code from
 * the computer.
 */
export function NotEnrolledSteps() {
  return (
    <>
      <ol className="encryption-steps">
        <li>{ENCRYPTION_COPY.notEnrolledStepApprove}</li>
        <li>
          {ENCRYPTION_COPY.notEnrolledStepCode} <code>{ENCRYPTION_COPY.secureCommand}</code>.{' '}
          {ENCRYPTION_COPY.notEnrolledStepCodeNext}
        </li>
      </ol>
      <p className="encryption-hint">
        {ENCRYPTION_COPY.notEnrolledBrowsersNote} <code>{ENCRYPTION_COPY.browsersAllowCommand}</code>
      </p>
    </>
  );
}

/**
 * The "Approve from another device" dialog, for a host that stays mounted
 * while the approval runs. The approval pins the computer, and the notice
 * that offered it then goes away: a dialog inside that notice would go with
 * it, and the flow would answer its open questions with "no" and lose its
 * last step.
 */
export function useApprovalDialog(): { open: () => void; dialog: ReactNode } {
  const [isOpen, setOpen] = useState(false);
  const open = useCallback(() => {
    setOpen(true);
  }, []);
  return {
    open,
    dialog: isOpen ? (
      <RequestApprovalDialog
        onClose={() => {
          setOpen(false);
        }}
      />
    ) : null,
  };
}

function ApproveFromOtherDeviceButton({
  onClick,
  primary = false,
}: {
  onClick: () => void;
  primary?: boolean;
}) {
  return (
    <button type="button" className={primary ? 'button button-primary' : 'button'} onClick={onClick}>
      {ENCRYPTION_COPY.approveFromOtherDevice}
    </button>
  );
}

function SecureLink() {
  return (
    <Link className="encryption-link" to={SECURE_PATH}>
      {ENCRYPTION_COPY.secureAction}
    </Link>
  );
}

function TryAgainAction() {
  return (
    <button
      type="button"
      className="button"
      onClick={() => {
        void reloadAccountKeys();
      }}
    >
      {ENCRYPTION_COPY.tryAgain}
    </button>
  );
}

/** The state of one computer as rows of an agent card's `<dl>`. */
export function AgentEncryptionRows({
  agent,
  onApproveFromOtherDevice,
}: {
  agent: Agent;
  /** Opens the approval in a host that outlives this row (see `useApprovalDialog`). */
  onApproveFromOtherDevice: () => void;
}) {
  const state = useAgentEncryption(agent);
  const line = encryptionLine(state);
  if (line === null) return null;
  return (
    <div>
      <dt>Encryption</dt>
      <dd className={`encryption-line ${lineTone(state)}`}>
        <span>{line}</span>
        {state.kind === 'notEnrolled' && (
          <ApproveFromOtherDeviceButton primary onClick={onApproveFromOtherDevice} />
        )}
        {needsSecureAction(state) && <SecureLink />}
        {state.kind === 'keysUnreadable' && <TryAgainAction />}
      </dd>
    </div>
  );
}

/** The state with its explanation, steps and actions, for the details of one computer. */
export function AgentEncryptionDetails({
  agent,
  onApproveFromOtherDevice,
}: {
  agent: EncryptionSubject;
  /** A host that outlives this section opens the approval; else it holds its own. */
  onApproveFromOtherDevice?: () => void;
}) {
  const state = useAgentEncryption(agent);
  const own = useApprovalDialog();
  const line = encryptionLine(state);
  if (line === null) return own.dialog;
  const blocking = isBlockingEncryption(state);
  return (
    <section
      className={`encryption-details ${lineTone(state)}`}
      role={state.kind === 'ticketHeld' ? 'status' : blocking ? 'alert' : undefined}
      aria-label="Encryption"
    >
      <p className="encryption-title">{line}</p>
      {state.kind === 'encrypted' && <p>{ENCRYPTION_COPY.encryptedDetail}</p>}
      {state.kind === 'keyChanged' && <p>{ENCRYPTION_COPY.keyChangedDetailWeb}</p>}
      {state.kind === 'keysUnreadable' && <p>{ENCRYPTION_COPY.keysUnreadableDetailWeb}</p>}
      {state.kind === 'approvalPending' && <p>{approvalPendingDetail(state.approverName)}</p>}
      {state.kind === 'ticketUnread' && <p>{approvalNeedsUpdateDetail(state.approverName)}</p>}
      {state.kind === 'approvalRefused' && <p>{ENCRYPTION_COPY.approvalRefusedDetail}</p>}
      {state.kind === 'browsersRefused' && <BrowsersRefusedSteps />}
      {state.kind === 'notEnrolled' && <NotEnrolledSteps />}
      {(state.kind === 'removed' || state.kind === 'otherAccount') && <SecureSteps />}
      {'fingerprint' in state && state.fingerprint !== undefined && (
        // Collapsed: 64 hex digits take much room, and the scanned code already
        // proved the key. It is for a check against `mobaide-agent key`.
        <details className="advanced encryption-fingerprint">
          <summary>{ENCRYPTION_COPY.fingerprintLabel}</summary>
          <p className="encryption-hint">{ENCRYPTION_COPY.fingerprintHint}</p>
          <code className="device-id">{state.fingerprint}</code>
        </details>
      )}
      {needsSecureAction(state) && (
        <div className="button-row">
          <ApproveFromOtherDeviceButton
            primary={state.kind === 'notEnrolled'}
            onClick={onApproveFromOtherDevice ?? own.open}
          />
          <SecureAction />
        </div>
      )}
      {state.kind === 'keysUnreadable' && (
        <div className="button-row">
          <TryAgainAction />
        </div>
      )}
      {own.dialog}
    </section>
  );
}

/**
 * Above the sessions or the git changes of a computer: why this browser cannot
 * reach it and what to do, in place of the connection error of the list. An
 * encrypted computer shows nothing here.
 */
export function AgentSecurityNotice({ agent }: { agent: EncryptionSubject }) {
  // Held here: the notice below goes away once an approval pins the computer.
  const approval = useApprovalDialog();
  return (
    <>
      <SecurityNoticeBody agent={agent} onApproveFromOtherDevice={approval.open} />
      {approval.dialog}
    </>
  );
}

function SecurityNoticeBody({
  agent,
  onApproveFromOtherDevice,
}: {
  agent: EncryptionSubject;
  onApproveFromOtherDevice: () => void;
}) {
  const state = useAgentEncryption(agent);
  if (state.kind === 'loading' || state.kind === 'encrypted') return null;
  return <AgentEncryptionDetails agent={agent} onApproveFromOtherDevice={onApproveFromOtherDevice} />;
}

export interface AgentBlock {
  message: string;
  /** The next step is an approval or a new code from `mobaide-agent devices add`. */
  needsCode: boolean;
  /** A line under the message. */
  detail?: string;
  /** The computer refuses browsers: show the two ways to allow them. */
  browsersRefused?: boolean;
  /** This browser is not enrolled with the computer: show the two ways in. */
  notEnrolled?: boolean;
  /** The computer does not list this browser: show the steps of a new code. */
  codeSteps?: boolean;
  /** This device holds an approval and brings it itself: a wait, not an error. */
  waiting?: boolean;
  /** Present when trying again can help without a step at the computer. */
  retry?: () => void;
}

/** The encryption subject of a computer that a screen knows only by its ID. */
export function useEncryptionSubject(agentId: string): EncryptionSubject {
  // The shared list. A screen that was opened by its address has none yet.
  const agents = useQuery({
    queryKey: queryKeys.agents(),
    queryFn: listAgents,
    ...wsBackedQueryOptions,
  });
  const row = agents.data?.find((agent) => agent.agentId === agentId);
  return {
    agentId,
    // A handshake fails only when the agent's tunnel is up, so an unknown
    // state counts as online.
    online: row?.online ?? true,
    agentProtocolVersion: row?.agentProtocolVersion ?? null,
  };
}

/**
 * The blocking state of a computer, for a screen that shows a connection
 * error of it. `null` when the secure channel does not block the connection.
 */
export function useAgentBlock(agentId: string): AgentBlock | null {
  const state = useAgentEncryption(useEncryptionSubject(agentId));
  if (!isBlockingEncryption(state)) return null;
  const message = encryptionLine(state) ?? '';
  if (state.kind === 'keysUnreadable') {
    return {
      message,
      needsCode: false,
      detail: ENCRYPTION_COPY.keysUnreadableDetailWeb,
      retry: () => {
        void reloadAccountKeys();
      },
    };
  }
  if (state.kind === 'browsersRefused') return { message, needsCode: false, browsersRefused: true };
  if (state.kind === 'notEnrolled') {
    return { message, needsCode: true, notEnrolled: true };
  }
  if (state.kind === 'approvalPending') {
    return { message, needsCode: true, detail: approvalPendingDetail(state.approverName) };
  }
  if (state.kind === 'ticketHeld') return { message, needsCode: false, waiting: true };
  if (state.kind === 'ticketUnread') {
    return { message, needsCode: true, detail: approvalNeedsUpdateDetail(state.approverName) };
  }
  if (state.kind === 'approvalRefused') {
    return { message, needsCode: true, detail: ENCRYPTION_COPY.approvalRefusedDetail };
  }
  if (state.kind === 'removed' || state.kind === 'otherAccount') {
    return { message, needsCode: true, codeSteps: true };
  }
  return { message, needsCode: needsSecureAction(state) };
}

/**
 * The notice of an open session whose connection is down: every state that
 * waits for the user. A held approval connects by itself, so it stays a line
 * over the session.
 */
export function openSessionBlock(block: AgentBlock | null): AgentBlock | null {
  return block?.waiting === true ? null : block;
}

/**
 * In place of a "failed to load" with a Retry, on a screen whose call the
 * secure channel refused: the reason, and the step that helps.
 */
export function AgentBlockNotice({
  block,
  onApproveFromOtherDevice,
}: {
  block: AgentBlock;
  /** Opens the approval in a host that outlives this notice (see `useApprovalDialog`). */
  onApproveFromOtherDevice: () => void;
}) {
  const { retry } = block;
  if (block.waiting === true) {
    return (
      <div className="notice-banner" role="status">
        <p className="notice-banner-body">{block.message}</p>
      </div>
    );
  }
  return (
    <div className="page-error" role="alert">
      <p>{block.message}</p>
      {block.detail !== undefined && <p>{block.detail}</p>}
      {block.browsersRefused === true && <BrowsersRefusedSteps />}
      {block.notEnrolled === true && <NotEnrolledSteps />}
      {block.codeSteps === true && <SecureSteps />}
      {block.needsCode && (
        <div className="button-row">
          <ApproveFromOtherDeviceButton
            primary={block.notEnrolled === true}
            onClick={onApproveFromOtherDevice}
          />
          <SecureAction />
        </div>
      )}
      {retry !== undefined && (
        <button type="button" className="button" onClick={retry}>
          {ENCRYPTION_COPY.tryAgain}
        </button>
      )}
    </div>
  );
}
