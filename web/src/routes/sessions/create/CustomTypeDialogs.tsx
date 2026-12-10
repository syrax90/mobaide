import { useRef, useState } from 'react';
import { Modal } from '../../../components/Modal';
import { TextAreaField } from '../../../components/form/TextAreaField';
import { TextField } from '../../../components/form/TextField';
import { validateCustomAgentType } from '../../../api/customAgentTypeRepository';

/**
 * The text of the custom agent types of one computer (PROTOCOL.md "Custom agent
 * types on the agent"). Android, iOS and web show the same words.
 */
export const CUSTOM_TYPES_COPY = {
  addHintAccount: 'Name + launch command, synced to your account',
  addHintLocal: 'Name + launch command, saved on this computer',
  reAddHint: 'Custom agents are now saved on each computer. Add yours again here.',
} as const;

/** The line that says a type belongs to one computer. */
export function savedOnComputerLine(computerName: string): string {
  return `Saved on ${computerName}. Other computers have their own list.`;
}

/** Delete a type of one computer: other computers keep theirs, so the shortcuts stay. */
export function deleteLocalTypeLine(name: string, computerName: string): string {
  return `Delete "${name}" from ${computerName}? Saved shortcuts stay. Running sessions are not affected.`;
}

interface CreateCustomTypeDialogProps {
  busy: boolean;
  error: string | null;
  /** The computer that keeps the type; `null` for the account list. */
  computerName?: string | null;
  onSubmit: (input: { name: string; command: string }) => void;
  onCancel: () => void;
}

/**
 * The custom agent type editor's create half: the account list, or the list
 * of the computer when it keeps its own (`computerName`).
 *
 * The card that opens this is always enabled — the 20-type cap is not checked
 * client-side because the cached list can be stale, so the server's 409 is the
 * authority and lands in `error`. Both mobile clients do the same.
 */
export function CreateCustomTypeDialog({
  busy,
  error,
  computerName = null,
  onSubmit,
  onCancel,
}: CreateCustomTypeDialogProps) {
  const [name, setName] = useState('');
  const [command, setCommand] = useState('');
  const [touched, setTouched] = useState(false);

  const validation = validateCustomAgentType(name, command);

  return (
    <Modal labelledBy="custom-type-title" dismissible={!busy} onClose={onCancel}>
      <h2 id="custom-type-title">Add custom agent</h2>
      {computerName !== null && <p className="page-note">{savedOnComputerLine(computerName)}</p>}
      <TextField
        label="Name"
        value={name}
        autoFocus
        error={touched && validation?.startsWith('Name') === true ? validation : undefined}
        onChange={setName}
      />
      <TextAreaField
        label="Launch command"
        value={command}
        placeholder="aider --model sonnet"
        hint="Runs in the chosen directory, like a terminal command."
        error={touched && validation?.startsWith('Command') === true ? validation : undefined}
        onChange={setCommand}
      />
      {error !== null && <p className="field-error">{error}</p>}
      <div className="button-row">
        <button
          type="button"
          className="button button-primary"
          disabled={busy}
          onClick={() => {
            setTouched(true);
            if (validation === null) onSubmit({ name: name.trim(), command: command.trim() });
          }}
        >
          {busy ? 'Saving…' : 'Save'}
        </button>
        <button type="button" className="button" disabled={busy} onClick={onCancel}>
          Cancel
        </button>
      </div>
    </Modal>
  );
}

interface DeleteCustomTypeDialogProps {
  name: string;
  busy: boolean;
  error: string | null;
  /** The computer that keeps the type; `null` for the account list. */
  computerName?: string | null;
  onConfirm: () => void;
  onCancel: () => void;
}

export function DeleteCustomTypeDialog({
  name,
  busy,
  error,
  computerName = null,
  onConfirm,
  onCancel,
}: DeleteCustomTypeDialogProps) {
  const cancelRef = useRef<HTMLButtonElement>(null);
  return (
    <Modal
      role="alertdialog"
      labelledBy="delete-type-title"
      dismissible={!busy}
      initialFocus={cancelRef}
      onClose={onCancel}
    >
      <h2 id="delete-type-title">Delete agent type?</h2>
      {computerName === null ? (
        <p>
          Delete &quot;{name}&quot;? Saved shortcuts for this agent type will also be deleted.
          Running sessions are not affected.
        </p>
      ) : (
        <p>{deleteLocalTypeLine(name, computerName)}</p>
      )}
      {error !== null && <p className="field-error">{error}</p>}
      <div className="button-row">
        <button
          type="button"
          className="button button-danger"
          disabled={busy}
          onClick={onConfirm}
        >
          {busy ? 'Deleting…' : 'Delete'}
        </button>
        <button type="button" ref={cancelRef} className="button" disabled={busy} onClick={onCancel}>
          Cancel
        </button>
      </div>
    </Modal>
  );
}
