import { create } from 'zustand';
import { persist } from 'zustand/middleware';

/** Enough for every agent and workspace a person keeps; older keys drop off first. */
const MAX_COLLAPSED = 200;

interface SessionsPanelState {
  /**
   * Keep the terminal's sessions panel docked beside the grid instead of
   * sliding over it. Honoured only on a wide viewport; narrower screens always
   * get the overlay, and the flag waits for the window to grow again.
   */
  pinned: boolean;
  setPinned: (value: boolean) => void;
  /**
   * The tree nodes the user flipped from how they start: an agent id, or
   * `<agentId>/<group key>` for one of its workspace groups, both folded
   * when listed. The "Other workspaces" node (`<agentId>/idle`) starts
   * folded, so its key here means the user opened it. The Sessions screen
   * shares these folds for its one agent.
   */
  collapsed: string[];
  toggleCollapsed: (key: string) => void;
  /** Unfold these nodes; a key that is not folded is ignored. */
  expand: (keys: readonly string[]) => void;
}

export const useSessionsPanelStore = create<SessionsPanelState>()(
  persist(
    (set) => ({
      pinned: false,
      setPinned: (pinned) => {
        set({ pinned });
      },
      collapsed: [],
      toggleCollapsed: (key) => {
        set((state) => ({
          collapsed: state.collapsed.includes(key)
            ? state.collapsed.filter((entry) => entry !== key)
            : [...state.collapsed, key].slice(-MAX_COLLAPSED),
        }));
      },
      expand: (keys) => {
        set((state) => {
          const collapsed = state.collapsed.filter((entry) => !keys.includes(entry));
          return collapsed.length === state.collapsed.length ? state : { collapsed };
        });
      },
    }),
    {
      name: 'mobaide-sessions-panel',
      // Same untrusted-boundary rule as `terminalPrefsStore`: anything but a
      // real boolean falls back to the default, and only strings survive in
      // the collapsed list.
      merge: (persisted, current) => {
        const saved = persisted as { pinned?: unknown; collapsed?: unknown } | undefined;
        const collapsed = Array.isArray(saved?.collapsed)
          ? saved.collapsed
              .filter((entry): entry is string => typeof entry === 'string')
              .slice(-MAX_COLLAPSED)
          : [];
        return {
          ...current,
          pinned: saved?.pinned === true,
          collapsed,
        };
      },
    },
  ),
);
