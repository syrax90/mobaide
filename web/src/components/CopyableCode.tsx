import { writeClipboardText } from '../lib/clipboard';
import { useToastStore } from '../stores/toastStore';

interface CopyableCodeProps {
  label: string;
  value: string;
}

/** A labelled line of literal text with a copy button. */
export function CopyableCode({ label, value }: CopyableCodeProps) {
  const copy = () => {
    void writeClipboardText(value).then((ok) => {
      useToastStore
        .getState()
        .show(ok ? `${label} copied` : 'Could not copy — select the text instead', ok ? 'success' : 'error');
    });
  };

  return (
    <div className="code-block">
      <div className="code-block-head">
        <span className="code-block-label">{label}</span>
        <button type="button" className="button code-block-copy" onClick={copy}>
          Copy
        </button>
      </div>
      <code className="code-block-value">{value}</code>
    </div>
  );
}
