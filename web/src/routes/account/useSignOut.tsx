import { useId, useRef, useState, type ReactNode } from 'react';
import { useSessionStore } from '../../auth/sessionStore';
import { Modal } from '../../components/Modal';
import { SIGN_OUT_COPY, signOutOrdersLine } from '../../securechannel/encryptionCopy';
import { useQueuedOrders } from '../../securechannel/orders';
import { useSecureChannelStore } from '../../securechannel/runtime';

/**
 * The orders that wait in the queue of this account, which a sign-out deletes
 * with the keys (PROTOCOL.md "Secure channel order queue", Sign-out). Nothing
 * while the queue is empty.
 */
export function SignOutOrdersNote() {
  const count = useQueuedOrders().length;
  if (count === 0) return null;
  return (
    <>
      <p>{signOutOrdersLine(count)}</p>
      <p>{SIGN_OUT_COPY.ordersOtherWay}</p>
    </>
  );
}

/**
 * The "Sign out" action. A sign-out deletes the keys of this browser and the
 * orders that wait here, so it asks first while this account has a pinned
 * computer here or an order in its queue.
 */
export function useSignOut(): { signOut: () => void; dialog: ReactNode } {
  const titleId = useId();
  const invalidateUserSession = useSessionStore((state) => state.invalidateUserSession);
  const hasPins = useSecureChannelStore((state) => state.pinned.size > 0);
  const hasOrders = useQueuedOrders().length > 0;
  const [asking, setAsking] = useState(false);
  const cancelRef = useRef<HTMLButtonElement>(null);

  const close = () => {
    setAsking(false);
  };

  return {
    signOut: () => {
      if (hasPins || hasOrders) {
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
        {hasPins && <p>{SIGN_OUT_COPY.body}</p>}
        <SignOutOrdersNote />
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
