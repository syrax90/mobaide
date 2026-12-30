import { writeClipboardText } from '../../lib/clipboard';
import { useToastStore } from '../../stores/toastStore';

/** Copy `text` and say in a toast whether it worked. */
export function copyText(text: string): void {
  void writeClipboardText(text).then((ok) => {
    useToastStore.getState().show(ok ? 'Copied' : 'Could not copy', ok ? 'success' : 'error', 2000);
  });
}
