import { useEffect, useId, useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useLocation, useNavigate } from 'react-router';
import { listAgents } from '../../api/agentRepository';
import { useSessionStore } from '../../auth/sessionStore';
import { Modal, useAnyModalOpen } from '../../components/Modal';
import { queryKeys, wsBackedQueryOptions } from '../../lib/queryKeys';
import { ENROLMENT_PROMPT_COPY } from '../../securechannel/encryptionCopy';
import { useEncryptionFacts } from '../../securechannel/encryptionState';
import {
  enrolmentCandidates,
  regroupCandidates,
  type EnrolmentCandidate,
} from '../../securechannel/enrolmentPrompt';
import { markAgentsAsked, readAskedAgents } from '../../securechannel/runtime';
import { SECURE_PATH } from '../pair/pairPaths';
import { useApprovalDialog } from './AgentEncryption';

/** The screens after sign-in that the prompt opens on: the sessions list and the agents list. */
const HOME_PATHS: ReadonlySet<string> = new Set(['/', '/agents']);

const NONE: ReadonlySet<string> = new Set();

/** The computers that the prompt named or found asked already, for one account. */
interface Asked {
  userId: string | null;
  agentIds: ReadonlySet<string>;
  /** The set could not be read or written: no prompt for this account on this page. */
  failed: boolean;
}

interface OpenPrompt {
  userId: string;
  candidates: EnrolmentCandidate[];
}

function CandidateList({ candidates }: { candidates: readonly EnrolmentCandidate[] }) {
  return (
    <ul className="approval-results">
      {candidates.map((candidate) => (
        <li key={candidate.agentId}>
          <span className="approval-result-name">{candidate.name}</span>
        </li>
      ))}
    </ul>
  );
}

/**
 * The prompt of a browser that has no key for some computers (PROTOCOL.md
 * "Secure channel client rules"). It lives in the app shell and opens only on
 * a home screen, never over another dialog, so never over a session or a
 * pairing, enrolment or approval flow. Every way out marks the named
 * computers as asked, next to the keys of the account. The row line of each
 * computer stays the lasting reminder.
 */
export function EnrolmentPrompt() {
  const titleId = useId();
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const onHome = HOME_PATHS.has(pathname);
  const modalOpen = useAnyModalOpen();
  const userId = useSessionStore((state) => state.session?.userId ?? null);
  const facts = useEncryptionFacts();
  // Held here, so it stays while the approval runs after the prompt closed.
  const approval = useApprovalDialog();
  const agents = useQuery({
    queryKey: queryKeys.agents(),
    queryFn: listAgents,
    ...wsBackedQueryOptions,
    enabled: onHome,
  });
  const [askedState, setAsked] = useState<Asked>({ userId: null, agentIds: NONE, failed: false });
  const [prompt, setPrompt] = useState<OpenPrompt | null>(null);

  const asked: Asked =
    askedState.userId === userId ? askedState : { userId, agentIds: NONE, failed: false };
  const askedIds = asked.agentIds;
  const candidates = useMemo(
    () => (agents.data === undefined ? [] : enrolmentCandidates(agents.data, facts, askedIds)),
    [agents.data, facts, askedIds],
  );
  const named = prompt === null ? [] : regroupCandidates(prompt.candidates, candidates);
  // A prompt of another account or with no computer left is over; one that waits off a home screen
  // shows again there.
  const pending = prompt !== null && prompt.userId === userId && named.length > 0 ? prompt : null;
  const shown = onHome ? pending : null;
  const ready =
    onHome &&
    !modalOpen &&
    pending === null &&
    !asked.failed &&
    userId !== null &&
    candidates.length > 0;

  // Read the set again before the prompt opens: another tab may have asked.
  useEffect(() => {
    if (!ready || userId === null) return;
    let stale = false;
    void readAskedAgents().then((stored) => {
      if (stale) return;
      if (stored === null || stored.userId !== userId) {
        setAsked({ userId, agentIds: askedIds, failed: true });
        return;
      }
      const agentIds = new Set([...askedIds, ...stored.asked]);
      setAsked({ userId, agentIds, failed: false });
      const named = candidates.filter((candidate) => !agentIds.has(candidate.agentId));
      if (named.length > 0) setPrompt({ userId, candidates: named });
    });
    return () => {
      stale = true;
    };
  }, [ready, userId, candidates, askedIds]);

  const finish = (next: 'approve' | 'code' | null): void => {
    if (shown === null) return;
    const owner = shown.userId;
    const named = shown.candidates.map((candidate) => candidate.agentId);
    setPrompt(null);
    setAsked((current) => {
      const base =
        current.userId === owner ? current : { userId: owner, agentIds: NONE, failed: false };
      return { ...base, agentIds: new Set([...base.agentIds, ...named]) };
    });
    // A set that cannot be written must not bring the prompt back.
    void markAgentsAsked(owner, named).then((saved) => {
      if (saved) return;
      setAsked((current) => (current.userId === owner ? { ...current, failed: true } : current));
    });
    if (next === 'approve') approval.open();
    else if (next === 'code') void navigate(SECURE_PATH);
  };

  const notEncrypted = named.filter((candidate) => !candidate.strict);
  const refusing = named.filter((candidate) => candidate.strict);

  return (
    <>
      {shown !== null && (
        <Modal
          labelledBy={titleId}
          onClose={() => {
            finish(null);
          }}
        >
          <h2 id={titleId}>{ENROLMENT_PROMPT_COPY.title}</h2>
          {notEncrypted.length > 0 && (
            <div>
              <p>{ENROLMENT_PROMPT_COPY.notEncryptedIntro}</p>
              <CandidateList candidates={notEncrypted} />
            </div>
          )}
          {refusing.length > 0 && (
            <div>
              <p>{ENROLMENT_PROMPT_COPY.strictIntro}</p>
              <CandidateList candidates={refusing} />
            </div>
          )}
          <p className="page-note">{ENROLMENT_PROMPT_COPY.hint}</p>
          <div className="button-row">
            <button
              type="button"
              className="button button-primary"
              onClick={() => {
                finish('approve');
              }}
            >
              {ENROLMENT_PROMPT_COPY.approve}
            </button>
            <button
              type="button"
              className="button"
              onClick={() => {
                finish('code');
              }}
            >
              {ENROLMENT_PROMPT_COPY.code}
            </button>
            <button
              type="button"
              className="button"
              onClick={() => {
                finish(null);
              }}
            >
              {ENROLMENT_PROMPT_COPY.notNow}
            </button>
          </div>
        </Modal>
      )}
      {approval.dialog}
    </>
  );
}
