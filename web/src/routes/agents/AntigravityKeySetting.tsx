import { useId, useRef, useState, type FormEvent } from 'react';
import { isApiError } from '../../api/errors';
import { Modal } from '../../components/Modal';
import { CheckboxField } from '../../components/form/CheckboxField';
import { PasswordField } from '../../components/form/PasswordField';
import {
  ANTIGRAVITY_KEY_USES,
  type AntigravityKeyStatus,
  type AntigravityKeyUse,
} from '../../protocol/dto/agentSettings';
import { AgentSettingsSection } from './AgentSettingsSection';
import {
  useAntigravityKeyRemove,
  useAntigravityKeySave,
  useAntigravityUseFor,
} from './useKeepAwake';

/** Android `AntigravityKeyCopy` and iOS `AntigravityKeyCopy` hold the same text. */
export const ANTIGRAVITY_KEY_COPY = {
  title: 'Antigravity API key',
  description:
    "Use a Gemini API key instead of your Google login. Every token is billed to the key's Google Cloud project.",
  noKey: 'No key saved',
  keySaved: 'Key saved',
  addKey: 'Add key',
  replaceKey: 'Replace key',
  removeKey: 'Remove key',
  fieldLabel: 'Gemini API key',
  fieldPlaceholder: 'Paste your key',
  saveKey: 'Save key',
  cancel: 'Cancel',
  fieldHint:
    'Use a key restricted to the Gemini API, with a spend cap. With a free-tier key, Google may use your prompts and code to improve its products.',
  checking: 'Checking the key…',
  removeTitle: 'Remove the Gemini API key?',
  removeText: 'Antigravity uses your Google login everywhere again.',
  remove: 'Remove',
  useForHeader: 'Use the key for',
  useForNone: 'Choose at least one. Until then, Antigravity uses your Google login.',
  useFor: {
    chat: 'Chats',
    terminal: 'Terminal sessions',
    auto_scan: 'Auto Scan',
    voice_cleanup: 'Voice cleanup',
  } satisfies Record<AntigravityKeyUse, string>,
  terminalHint: 'Commands in terminal sessions can read the key.',
  autoScanHint: 'In the terminal view, the commands Auto Scan runs can read the key.',
} as const;

/** The agent's `detail.message` when it sent one (`invalid_key`, `no_key`, …), else `fallback`. */
function agentMessage(error: unknown, fallback: string): string {
  if (isApiError(error)) {
    const detail = error.detail;
    if (
      typeof detail === 'object' &&
      detail !== null &&
      typeof (detail as { message?: unknown }).message === 'string'
    ) {
      return error.message;
    }
  }
  return fallback;
}

/**
 * The optional Gemini API key for Antigravity (PROTOCOL.md "Delta 2026-12-05:
 * Antigravity Gemini API key"). The key is typed here, sent once and never
 * read back: the agent reports only whether one is saved.
 */
export function AntigravityKeySetting({
  agentId,
  agentName,
  status,
}: {
  agentId: string;
  agentName: string;
  status: AntigravityKeyStatus;
}) {
  const useForTitleId = useId();
  const confirmTitleId = useId();
  const save = useAntigravityKeySave(agentId);
  const remove = useAntigravityKeyRemove(agentId);
  const useFor = useAntigravityUseFor(agentId);
  const [formOpen, setFormOpen] = useState(false);
  const [keyValue, setKeyValue] = useState('');
  const [confirmRemove, setConfirmRemove] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  // Holds the key only between submit and the request reading it.
  const pendingKey = useRef('');
  const cancelRemoveRef = useRef<HTMLButtonElement>(null);
  const saveFailed = `Couldn’t save this setting on ${agentName}. Try again.`;

  const busy = save.isPending || remove.isPending || useFor.isPending;
  const keySaved = status.key_saved;
  // While a change is saved the switches show it; the answer then shows what
  // the agent applied.
  const shownUseFor: readonly string[] =
    useFor.isPending && useFor.variables !== undefined ? useFor.variables : status.use_for;

  const closeForm = () => {
    setFormOpen(false);
    setKeyValue('');
    save.reset();
  };

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (keyValue.trim() === '' || save.isPending) return;
    pendingKey.current = keyValue.trim();
    setNote(null);
    save.mutate(
      () => {
        const key = pendingKey.current;
        pendingKey.current = '';
        return key;
      },
      {
        onSuccess: (answer) => {
          setFormOpen(false);
          setKeyValue('');
          setNote(answer.note ?? null);
        },
      },
    );
  };

  const toggle = (use: AntigravityKeyUse, on: boolean) => {
    const rest = shownUseFor.filter((value) => value !== use);
    useFor.mutate(on ? [...rest, use] : rest);
  };

  let sectionError: string | null = null;
  if (remove.isError) sectionError = agentMessage(remove.error, saveFailed);
  else if (useFor.isError) sectionError = agentMessage(useFor.error, saveFailed);

  return (
    <AgentSettingsSection title={ANTIGRAVITY_KEY_COPY.title}>
      <p className="field-hint">{ANTIGRAVITY_KEY_COPY.description}</p>
      <p role="status">{keySaved ? ANTIGRAVITY_KEY_COPY.keySaved : ANTIGRAVITY_KEY_COPY.noKey}</p>

      {formOpen ? (
        <form className="agent-settings-form" onSubmit={submit}>
          <PasswordField
            label={ANTIGRAVITY_KEY_COPY.fieldLabel}
            placeholder={ANTIGRAVITY_KEY_COPY.fieldPlaceholder}
            autoComplete="off"
            secretNoun="key"
            autoFocus
            disabled={save.isPending}
            value={keyValue}
            onChange={setKeyValue}
            {...(save.isError ? { error: agentMessage(save.error, saveFailed) } : {})}
          />
          <p className="field-hint">{ANTIGRAVITY_KEY_COPY.fieldHint}</p>
          {save.isPending && (
            <p className="page-note" role="status">
              {ANTIGRAVITY_KEY_COPY.checking}
            </p>
          )}
          <div className="button-row">
            <button
              type="submit"
              className="button button-primary"
              disabled={save.isPending || keyValue.trim() === ''}
            >
              {ANTIGRAVITY_KEY_COPY.saveKey}
            </button>
            <button type="button" className="button" disabled={save.isPending} onClick={closeForm}>
              {ANTIGRAVITY_KEY_COPY.cancel}
            </button>
          </div>
        </form>
      ) : (
        <div className="button-row">
          <button
            type="button"
            className="button"
            disabled={busy}
            onClick={() => {
              setNote(null);
              save.reset();
              setFormOpen(true);
            }}
          >
            {keySaved ? ANTIGRAVITY_KEY_COPY.replaceKey : ANTIGRAVITY_KEY_COPY.addKey}
          </button>
          {keySaved && (
            <button
              type="button"
              className="button button-danger"
              disabled={busy}
              onClick={() => {
                setConfirmRemove(true);
              }}
            >
              {ANTIGRAVITY_KEY_COPY.removeKey}
            </button>
          )}
        </div>
      )}

      {note !== null && (
        <p className="page-note" role="status">
          {note}
        </p>
      )}

      {keySaved && (
        <div className="agent-settings-group" role="group" aria-labelledby={useForTitleId}>
          <p className="agent-settings-group-title" id={useForTitleId}>
            {ANTIGRAVITY_KEY_COPY.useForHeader}
          </p>
          {shownUseFor.length === 0 && (
            <p className="field-hint">{ANTIGRAVITY_KEY_COPY.useForNone}</p>
          )}
          {ANTIGRAVITY_KEY_USES.map((use) => (
            <CheckboxField
              key={use}
              label={ANTIGRAVITY_KEY_COPY.useFor[use]}
              {...(use === 'terminal' ? { hint: ANTIGRAVITY_KEY_COPY.terminalHint } : {})}
              {...(use === 'auto_scan' ? { hint: ANTIGRAVITY_KEY_COPY.autoScanHint } : {})}
              checked={shownUseFor.includes(use)}
              disabled={busy}
              onChange={(on) => {
                toggle(use, on);
              }}
            />
          ))}
        </div>
      )}

      {sectionError !== null && (
        <p className="agent-settings-error" role="alert">
          {sectionError}
        </p>
      )}

      {confirmRemove && (
        <Modal
          labelledBy={confirmTitleId}
          role="alertdialog"
          initialFocus={cancelRemoveRef}
          onClose={() => {
            setConfirmRemove(false);
          }}
        >
          <h2 id={confirmTitleId}>{ANTIGRAVITY_KEY_COPY.removeTitle}</h2>
          <p>{ANTIGRAVITY_KEY_COPY.removeText}</p>
          <div className="button-row">
            <button
              type="button"
              className="button button-danger"
              onClick={() => {
                setConfirmRemove(false);
                setNote(null);
                remove.mutate(undefined);
              }}
            >
              {ANTIGRAVITY_KEY_COPY.remove}
            </button>
            <button
              ref={cancelRemoveRef}
              type="button"
              className="button"
              onClick={() => {
                setConfirmRemove(false);
              }}
            >
              {ANTIGRAVITY_KEY_COPY.cancel}
            </button>
          </div>
        </Modal>
      )}
    </AgentSettingsSection>
  );
}
