import { hasFinePointer } from '../../lib/finePointer';
import type { TerminalSessionModel } from '../../terminal/sessionModel';
import { unreadLabel } from '../../terminal/terminalFollow';

interface JumpToBottomProps {
  model: TerminalSessionModel;
}

/**
 * Shown only while the viewport is off the tail, with the unread badge both
 * mobile clients carry. The count is rows that entered the scrollback while
 * unpinned — never scroll events (CLA-183).
 *
 * Reads `unread` itself: it changes once per parsed chunk while scrolled up,
 * so only this button re-renders for it, not the whole terminal screen.
 */
export function JumpToBottom({ model }: JumpToBottomProps) {
  const unread = model.state((state) => state.unread);
  return (
    <button
      type="button"
      className="terminal-jump"
      onClick={() => {
        model.jumpToBottom();
        // This button unmounts as the grid pins, so focus would fall to
        // <body> and the next keystroke would never reach the PTY.
        if (hasFinePointer()) model.focus();
      }}
      aria-label={
        unread > 0
          ? `Jump to bottom, ${unreadLabel(unread)} new lines`
          : 'Jump to bottom'
      }
    >
      <span aria-hidden="true">↓</span>
      {unread > 0 && (
        <span className="terminal-jump-badge" aria-hidden="true">
          {unreadLabel(unread)}
        </span>
      )}
    </button>
  );
}
