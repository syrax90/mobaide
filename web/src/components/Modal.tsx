import {
  useEffect,
  useLayoutEffect,
  useRef,
  useSyncExternalStore,
  type ReactNode,
  type RefObject,
} from 'react';

let openModals = 0;
const openModalListeners = new Set<() => void>();

function countOpenModal(delta: number): void {
  openModals += delta;
  for (const listener of [...openModalListeners]) listener();
}

function subscribeOpenModals(listener: () => void): () => void {
  openModalListeners.add(listener);
  return () => {
    openModalListeners.delete(listener);
  };
}

/** Whether any `Modal` is open: a prompt that must not cover another flow waits for this. */
export function useAnyModalOpen(): boolean {
  return useSyncExternalStore(subscribeOpenModals, () => openModals > 0);
}

interface ModalProps {
  /** id of the element that names the dialog. */
  labelledBy: string;
  role?: 'dialog' | 'alertdialog';
  /** Pass false while a mutation is in flight to block Esc-dismissal. */
  dismissible?: boolean;
  /**
   * Focused after showModal() instead of the first focusable descendant.
   * Destructive confirms point this at Cancel — showModal's default would
   * land on the destructive button, one Enter away from firing.
   */
  initialFocus?: RefObject<HTMLElement | null>;
  onClose: () => void;
  className?: string;
  children: ReactNode;
}

/**
 * A native `<dialog>` opened with `showModal()`: the top layer provides the
 * focus trap, background inertness, Esc handling and focus restoration the old
 * inline `.confirm-panel` divs lacked — on a long list they rendered below the
 * fold with no backdrop. Deliberately no backdrop-click dismiss: Esc plus an
 * explicit Cancel button is the portal pattern, and a stray click must not
 * discard form input.
 */
export function Modal({
  labelledBy,
  role = 'dialog',
  dismissible = true,
  initialFocus,
  onClose,
  className,
  children,
}: ModalProps) {
  const dialogRef = useRef<HTMLDialogElement>(null);

  useEffect(() => {
    countOpenModal(1);
    return () => {
      countOpenModal(-1);
    };
  }, []);

  // Layout effect, and the element captured in the closure: every caller
  // unmounts the Modal to dismiss it, and removing an open dialog skips the
  // native close algorithm — focus would land on document.body instead of the
  // button that opened it. Closing in the cleanup runs while the dialog is
  // still connected, so the trigger gets focus back on every dismissal path
  // (Esc and Cancel buttons alike). A passive effect's cleanup would be too
  // late — it runs after the node has left the DOM.
  useLayoutEffect(() => {
    const dialog = dialogRef.current;
    if (dialog !== null && !dialog.open) {
      dialog.showModal();
      initialFocus?.current?.focus();
    }
    return () => {
      if (dialog !== null && dialog.open) dialog.close();
    };
  }, [initialFocus]);

  return (
    <dialog
      ref={dialogRef}
      className={className === undefined ? 'dialog' : `dialog ${className}`}
      role={role}
      aria-labelledby={labelledBy}
      onCancel={(event) => {
        // React passes a nested dialog's `cancel` up to this handler too; the
        // native event does not bubble, so Esc closes only the topmost dialog.
        if (event.target !== event.currentTarget) return;
        event.preventDefault();
        if (dismissible) onClose();
      }}
    >
      {children}
    </dialog>
  );
}
