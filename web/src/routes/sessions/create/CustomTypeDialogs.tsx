import { useId, useRef, useState } from 'react';
import { Modal } from '../../../components/Modal';
import { CheckboxField } from '../../../components/form/CheckboxField';
import { TextAreaField } from '../../../components/form/TextAreaField';
import { TextField } from '../../../components/form/TextField';
import {
  validateCustomAgentType,
  type CustomAgentType,
  type CustomAgentTypeImportResult,
} from '../../../api/customAgentTypeRepository';

/**
 * The text of the custom agent types of one computer (PROTOCOL.md "Custom agent
 * types on the agent"). Android, iOS and web show the same words.
 */
export const CUSTOM_TYPES_COPY = {
  importTitle: 'Import custom agent types',
  importAction: 'Import custom agent types…',
  importActionCaption: 'Copy your custom agent types to this computer',
  importIntroDetail: 'This computer now keeps its own list. Choose the types to copy to it.',
  importWarning:
    'The Mobaide server stored these commands. Check each command before you import it.',
  importButton: 'Import',
  importBusy: 'Importing…',
  skipButton: 'Skip',
  importDoneTitle: 'Import done',
  importedNone: 'No type was imported.',
  skipExists: 'This computer has this type already.',
  skipNameTaken: 'This computer has a type with this name.',
  skipLimit: 'This computer has 20 types already.',
  skipInvalid: 'The name or the command is not valid.',
  skipOther: 'The computer did not say why.',
  addHintAccount: 'Name + launch command, synced to your account',
  addHintLocal: 'Name + launch command, saved on this computer',
} as const;

/** The line that says a type belongs to one computer. */
export function savedOnComputerLine(computerName: string): string {
  return `Saved on ${computerName}. Other computers have their own list.`;
}

export function importIntroLine(computerName: string): string {
  return `Import your custom agent types to ${computerName}`;
}

export function importFailedLine(reason: string): string {
  return `Could not import: ${reason}`;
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

/** A readable reason for a type that the computer did not import. */
export function importSkipReason(reason: string): string {
  switch (reason) {
    case 'exists':
      return CUSTOM_TYPES_COPY.skipExists;
    case 'name_taken':
      return CUSTOM_TYPES_COPY.skipNameTaken;
    case 'limit':
      return CUSTOM_TYPES_COPY.skipLimit;
    case 'invalid':
      return CUSTOM_TYPES_COPY.skipInvalid;
    default:
      return CUSTOM_TYPES_COPY.skipOther;
  }
}

export function importedLine(count: number): string {
  if (count === 0) return CUSTOM_TYPES_COPY.importedNone;
  return count === 1 ? 'Imported 1 type.' : `Imported ${String(count)} types.`;
}

export function skippedLine(name: string, reason: string): string {
  return `${name}: not imported. ${importSkipReason(reason)}`;
}

interface ImportCustomTypesDialogProps {
  computerName: string;
  /** The account's types that the computer does not have. */
  types: readonly CustomAgentType[];
  busy: boolean;
  /** Why the import failed, as the error text of the call. */
  error: string | null;
  /** The answer of an import, shown until the user closes the dialog. */
  result: CustomAgentTypeImportResult | null;
  onImport: (selected: CustomAgentType[]) => void;
  onSkip: () => void;
  onClose: () => void;
}

/**
 * The one-time import of the account's custom agent types into a computer that
 * keeps its own list. Each command shows in full, because the Mobaide server
 * stored it and the user must check what will run on the computer. Import and
 * Skip both answer the computer, which then stops asking.
 */
export function ImportCustomTypesDialog({
  computerName,
  types,
  busy,
  error,
  result,
  onImport,
  onSkip,
  onClose,
}: ImportCustomTypesDialogProps) {
  const titleId = useId();
  const [selected, setSelected] = useState<ReadonlySet<string>>(
    () => new Set(types.map((type) => type.id)),
  );

  if (result !== null) {
    // An imported type, or one the computer had, is on its list now; the
    // others are still offered.
    const names = new Map([...result.types, ...types].map((type) => [type.id, type.name]));
    return (
      <Modal labelledBy={titleId} onClose={onClose}>
        <h2 id={titleId}>{CUSTOM_TYPES_COPY.importDoneTitle}</h2>
        <p role="status">{importedLine(result.imported.length)}</p>
        {result.skipped.length > 0 && (
          <ul className="device-list">
            {result.skipped.map((skip) => (
              <li key={skip.id} className="device-card">
                {skippedLine(names.get(skip.id) ?? skip.id, skip.reason)}
              </li>
            ))}
          </ul>
        )}
        <div className="button-row">
          <button type="button" className="button button-primary" onClick={onClose}>
            Done
          </button>
        </div>
      </Modal>
    );
  }

  return (
    <Modal labelledBy={titleId} dismissible={!busy} onClose={onClose}>
      <h2 id={titleId}>{CUSTOM_TYPES_COPY.importTitle}</h2>
      <p>{importIntroLine(computerName)}</p>
      <p>{CUSTOM_TYPES_COPY.importIntroDetail}</p>
      <p className="mode-subtitle-warning">{CUSTOM_TYPES_COPY.importWarning}</p>
      <ul className="device-list">
        {types.map((type) => (
          <li key={type.id} className="device-card">
            <CheckboxField
              label={type.name}
              hint={type.command}
              hintClassName="device-id"
              checked={selected.has(type.id)}
              disabled={busy}
              onChange={(checked) => {
                setSelected((current) => {
                  const next = new Set(current);
                  if (checked) next.add(type.id);
                  else next.delete(type.id);
                  return next;
                });
              }}
            />
          </li>
        ))}
      </ul>
      {error !== null && (
        <p className="field-error" role="alert">
          {importFailedLine(error)}
        </p>
      )}
      <div className="button-row">
        <button
          type="button"
          className="button button-primary"
          disabled={busy || selected.size === 0}
          onClick={() => {
            onImport(types.filter((type) => selected.has(type.id)));
          }}
        >
          {busy ? CUSTOM_TYPES_COPY.importBusy : CUSTOM_TYPES_COPY.importButton}
        </button>
        <button type="button" className="button" disabled={busy} onClick={onSkip}>
          {CUSTOM_TYPES_COPY.skipButton}
        </button>
      </div>
    </Modal>
  );
}
