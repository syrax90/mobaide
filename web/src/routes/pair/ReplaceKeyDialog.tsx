import { useRef } from 'react';
import { Modal } from '../../components/Modal';
import { ENCRYPTION_COPY } from '../../securechannel/encryptionCopy';

export interface ReplaceKeyPrompt {
  friendlyName: string;
  pinnedFingerprint: string;
  newFingerprint: string;
  answer: (replace: boolean) => void;
}

/**
 * "This computer has a new key. Replace the saved key?" (PROTOCOL.md "Secure
 * channel client rules", Pin). Every way out but the Replace button keeps the
 * saved key.
 */
export function ReplaceKeyDialog({ prompt }: { prompt: ReplaceKeyPrompt }) {
  const keepKeyRef = useRef<HTMLButtonElement>(null);
  return (
    <Modal
      role="alertdialog"
      labelledBy="pair-replace-key-title"
      initialFocus={keepKeyRef}
      onClose={() => {
        prompt.answer(false);
      }}
    >
      <h2 id="pair-replace-key-title">{ENCRYPTION_COPY.replaceKeyTitle}</h2>
      <p className="replace-key-name">{prompt.friendlyName}</p>
      <p>
        {ENCRYPTION_COPY.savedKeyLabel}:{' '}
        <code className="device-id">{prompt.pinnedFingerprint}</code>
      </p>
      <p>
        {ENCRYPTION_COPY.newKeyLabel}:{' '}
        <code className="device-id">{prompt.newFingerprint}</code>
      </p>
      <p>{ENCRYPTION_COPY.replaceKeyBody}</p>
      <div className="button-row">
        <button
          type="button"
          className="button button-danger"
          onClick={() => {
            prompt.answer(true);
          }}
        >
          {ENCRYPTION_COPY.replaceKeyConfirm}
        </button>
        <button
          type="button"
          ref={keepKeyRef}
          className="button"
          onClick={() => {
            prompt.answer(false);
          }}
        >
          {ENCRYPTION_COPY.cancel}
        </button>
      </div>
    </Modal>
  );
}
