import { useId, useRef, useState, type ReactNode } from 'react';
import { useSessionStore } from '../../auth/sessionStore';
import { Modal } from '../../components/Modal';
import { SIGN_OUT_COPY } from '../../securechannel/encryptionCopy';
import { useSecureChannelStore } from '../../securechannel/runtime';

/**
 * The "Sign out" action. A sign-out deletes the keys of this browser, so it
 * asks first while this account has a pinned computer here.
 */
export function useSignOut(): { signOut: () => void; dialog: ReactNode } {
  const titleId = useId();
  const invalidateUserSession = useSessionStore((state) => state.invalidateUserSession);
  const hasPins = useSecureChannelStore((state) => state.pinned.size > 0);
  const [asking, setAsking] = useState(false);
  const cancelRef = useRef<HTMLButtonElement>(null);

  const close = () => {
    setAsking(false);
  };

  return {
    signOut: () => {
      if (hasPins) {
        setAsking(true);
        return;
      }
      // `manual` is the silent reason: the user asked to sign out, so the
      // login screen must not greet them with "your session expired".
      invalidateUserSession('manual');
    },
    dialog: asking ? (
      <Modal role="alertdialog" labelledBy={titleId} initialFocus={cancelRef} onClose={close}>
        <h2 id={titleId}>{SIGN_OUT_COPY.title}</h2>
        <p>{SIGN_OUT_COPY.body}</p>
        <div className="button-row">
          <button
            type="button"
            className="button button-danger"
            onClick={() => {
              invalidateUserSession('manual');
            }}
          >
            {SIGN_OUT_COPY.confirm}
          </button>
          <button type="button" ref={cancelRef} className="button" onClick={close}>
            {SIGN_OUT_COPY.cancel}
          </button>
        </div>
      </Modal>
    ) : null,
  };
}
