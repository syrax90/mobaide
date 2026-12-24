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
    case 'canSecure':
      return ENCRYPTION_COPY.notEncrypted;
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
    case 'strictRequired':
      return ENCRYPTION_COPY.strictRequired;
  }
}

function lineTone(state: AgentEncryption): string {
  if (state.kind === 'encrypted') return 'encryption-ok';
  // A held ticket blocks, but it is the expected state after an approval.
  if (state.kind === 'ticketHeld') return 'encryption-open';
  return isBlockingEncryption(state) ? 'encryption-blocked' : 'encryption-open';
}

/**
 * The open lock of a computer that is not encrypted: the shackle is lifted to
 * the right, as in the iOS `lock.open` symbol and the Android icon.
 */
function OpenLockIcon() {
  return (
    <svg className="encryption-icon" viewBox="0 0 16 16" aria-hidden="true" focusable="false">
      <rect x="7" y="1" width="7" height="2" />
      <rect x="7" y="3" width="2" height="5" />
      <rect x="12" y="3" width="2" height="3" />
      <rect x="1" y="8" width="10" height="2" />
      <rect x="1" y="10" width="4" height="3" />
      <rect x="7" y="10" width="4" height="3" />
      <rect x="1" y="13" width="10" height="3" />
    </svg>
  );
}

/** The line of a state, with the open lock when the state is "not encrypted". */
function EncryptionLabel({ state, text }: { state: AgentEncryption; text: string }) {
  return (
    <span className="encryption-label">
      {lineTone(state) === 'encryption-open' && state.kind !== 'ticketHeld' && <OpenLockIcon />}
      {text}
    </span>
  );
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

function SecureAction({ primary = false }: { primary?: boolean }) {
  return (
    <Link className={primary ? 'button button-primary' : 'button'} to={SECURE_PATH}>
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
    state.kind === 'canSecure' ||
    state.kind === 'removed' ||
    state.kind === 'approvalPending' ||
    state.kind === 'ticketUnread' ||
    state.kind === 'approvalRefused' ||
    state.kind === 'otherAccount' ||
    state.kind === 'keyChanged' ||
    state.kind === 'strictRequired'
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
 * The two ways in to a computer in strict mode (PROTOCOL.md "Secure channel
 * strict mode"): an approval from an enrolled phone, or a code from the computer.
 */
export function StrictRequiredSteps() {
  return (
    <>
      <ol className="encryption-steps">
        <li>{ENCRYPTION_COPY.strictRequiredStepApprove}</li>
        <li>{ENCRYPTION_COPY.strictRequiredStepCode}</li>
      </ol>
      <p className="encryption-hint">{ENCRYPTION_COPY.strictRequiredBrowsersNote}</p>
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

function ApproveFromOtherDeviceButton({ onClick }: { onClick: () => void }) {
  return (
    <button type="button" className="button" onClick={onClick}>
      {ENCRYPTION_COPY.approveFromOtherDevice}
    </button>
  );
}

/** "Approve from another device", next to "Secure this computer", with its own dialog. */
function ApproveFromOtherDeviceAction() {
  const approval = useApprovalDialog();
  return (
    <>
      <ApproveFromOtherDeviceButton onClick={approval.open} />
      {approval.dialog}
    </>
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
export function AgentEncryptionRows({ agent }: { agent: Agent }) {
  const state = useAgentEncryption(agent);
  const line = encryptionLine(state);
  if (line === null) return null;
  return (
    <>
      <div>
        <dt>Encryption</dt>
        <dd className={`encryption-line ${lineTone(state)}`}>
          <EncryptionLabel state={state} text={line} />
          {needsSecureAction(state) && <SecureLink />}
          {state.kind === 'keysUnreadable' && <TryAgainAction />}
        </dd>
      </div>
    </>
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
      <p className="encryption-title">
        <EncryptionLabel state={state} text={line} />
      </p>
      {state.kind === 'encrypted' && <p>{ENCRYPTION_COPY.encryptedDetail}</p>}
      {state.kind === 'keyChanged' && <p>{ENCRYPTION_COPY.keyChangedDetailWeb}</p>}
      {state.kind === 'approvalPending' && <p>{approvalPendingDetail(state.approverName)}</p>}
      {state.kind === 'ticketUnread' && <p>{approvalNeedsUpdateDetail(state.approverName)}</p>}
      {state.kind === 'approvalRefused' && <p>{ENCRYPTION_COPY.approvalRefusedDetail}</p>}
      {state.kind === 'browsersRefused' && <BrowsersRefusedSteps />}
      {state.kind === 'strictRequired' && <StrictRequiredSteps />}
      {(state.kind === 'canSecure' || state.kind === 'removed' || state.kind === 'otherAccount') && (
        <SecureSteps />
      )}
      {'fingerprint' in state && (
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
          <SecureAction primary={state.kind === 'canSecure'} />
          <ApproveFromOtherDeviceButton onClick={onApproveFromOtherDevice ?? own.open} />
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
 * Above the sessions of a computer. Only a blocking state gets the full
 * block: it replaces the connection error that the list would show. "Not
 * encrypted" is one line with the link, as a reminder until the device is
 * enrolled. An encrypted computer shows nothing here.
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
  if (state.kind === 'updateComputer') {
    return (
      <p className="page-note encryption-open" role="status">
        <EncryptionLabel state={state} text={ENCRYPTION_COPY.updateComputer} />
      </p>
    );
  }
  if (state.kind === 'canSecure') {
    return (
      <p className="page-note encryption-reminder encryption-open" role="status">
        <EncryptionLabel state={state} text={ENCRYPTION_COPY.notEncrypted} />
        <SecureLink />
      </p>
    );
  }
  return <AgentEncryptionDetails agent={agent} onApproveFromOtherDevice={onApproveFromOtherDevice} />;
}

export interface AgentBlock {
  message: string;
  /** The next step is a new code from `mobaide-agent devices add`. */
  needsCode: boolean;
  /** A line under the message. */
  detail?: string;
  /** The computer refuses browsers: show the two ways to allow them. */
  browsersRefused?: boolean;
  /** The computer is in strict mode: show the two ways in. */
  strictRequired?: boolean;
  /** The computer refused the approval: offer a new approval next to the code. */
  approvalRefused?: boolean;
  /** This device holds an approval and brings it itself: a wait, not an error. */
  waiting?: boolean;
  /** Present when trying again can help without a step at the computer. */
  retry?: () => void;
}

/** The encryption subject of a computer that a screen knows only by its ID. */
export function useEncryptionSubject(agentId: string): EncryptionSubject {
  // Reads the list that the sessions screen keeps; it asks for nothing itself.
  const agents = useQuery({
    queryKey: queryKeys.agents(),
    queryFn: listAgents,
    ...wsBackedQueryOptions,
    enabled: false,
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
      retry: () => {
        void reloadAccountKeys();
      },
    };
  }
  if (state.kind === 'browsersRefused') return { message, needsCode: false, browsersRefused: true };
  if (state.kind === 'strictRequired') return { message, needsCode: true, strictRequired: true };
  if (state.kind === 'approvalPending') {
    return { message, needsCode: true, detail: approvalPendingDetail(state.approverName) };
  }
  if (state.kind === 'ticketHeld') return { message, needsCode: false, waiting: true };
  if (state.kind === 'ticketUnread') {
    return { message, needsCode: true, detail: approvalNeedsUpdateDetail(state.approverName) };
  }
  if (state.kind === 'approvalRefused') {
    return {
      message,
      needsCode: true,
      detail: ENCRYPTION_COPY.approvalRefusedDetail,
      approvalRefused: true,
    };
  }
  return { message, needsCode: needsSecureAction(state) };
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
  /**
   * Opens the approval in a host that outlives this notice (see
   * `useApprovalDialog`). Without it, the notice holds its own dialog.
   */
  onApproveFromOtherDevice?: () => void;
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
      {block.strictRequired === true && <StrictRequiredSteps />}
      {block.strictRequired === true || block.approvalRefused === true ? (
        <div className="button-row">
          {onApproveFromOtherDevice !== undefined ? (
            <ApproveFromOtherDeviceButton onClick={onApproveFromOtherDevice} />
          ) : (
            <ApproveFromOtherDeviceAction />
          )}
          <Link className="button" to={SECURE_PATH}>
            {ENCRYPTION_COPY.secureAction}
          </Link>
        </div>
      ) : (
        block.needsCode && (
          <Link className="button" to={SECURE_PATH}>
            {ENCRYPTION_COPY.secureAction}
          </Link>
        )
      )}
      {retry !== undefined && (
        <button type="button" className="button" onClick={retry}>
          {ENCRYPTION_COPY.tryAgain}
        </button>
      )}
    </div>
  );
}
