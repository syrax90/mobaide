import { useId, useRef, useState, type ReactNode } from 'react';
import { useSessionStore } from '../../auth/sessionStore';
import { Modal } from '../../components/Modal';
import { SIGN_OUT_COPY, signOutOrdersLine } from '../../securechannel/encryptionCopy';
import { useQueuedOrders } from '../../securechannel/orders';

/**
 * The orders that wait in the queue of this account: after a sign-out they wait
 * for the next sign-in to it here (PROTOCOL.md "Secure channel order queue",
 * Sign-out). Nothing while the queue is empty.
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
 * The "Sign out" action. It asks first while this account has an order in its
 * queue: a device removal that waits does not go out while signed out.
 */
export function useSignOut(): { signOut: () => void; dialog: ReactNode } {
  const titleId = useId();
  const invalidateUserSession = useSessionStore((state) => state.invalidateUserSession);
  const hasOrders = useQueuedOrders().length > 0;
  const [asking, setAsking] = useState(false);
  const cancelRef = useRef<HTMLButtonElement>(null);

  const close = () => {
    setAsking(false);
  };

  return {
    signOut: () => {
      if (hasOrders) {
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
