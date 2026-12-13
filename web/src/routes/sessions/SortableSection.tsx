import { useDragReorder } from '../../lib/useDragReorder';
import { moveItem } from '../workspaces/reorder';
import { DragHandle } from './create/DragHandle';

export interface SortableEntry {
  key: string;
  label: string;
  /** A status square for an agent row; `undefined` for a workspace row. */
  online?: boolean;
}

interface SortableSectionProps {
  title: string;
  entries: readonly SortableEntry[];
  /** The section's keys in their new order, once per completed move. */
  onReorder: (keys: string[], moved: SortableEntry, to: number) => void;
}

/**
 * One list the user can drag into a new order (the sessions panel's and the
 * Sessions screen's reorder view): a title, then rows with a handle each.
 * A focused handle moves its row with ArrowUp / ArrowDown.
 */
export function SortableSection({ title, entries, onReorder }: SortableSectionProps) {
  const keys = entries.map((entry) => entry.key);
  const sortable = useDragReorder({
    keys,
    onMove: (from, to) => {
      const moved = entries[from];
      if (moved === undefined) return;
      onReorder(moveItem(keys, from, to), moved, to);
    },
  });
  return (
    <section className="reorder-section" aria-label={title}>
      <h3 className="reorder-section-title">{title}</h3>
      <ul className="reorder-list" {...sortable.listProps}>
        {entries.map((entry, index) => (
          <li key={entry.key} className="sortable-item reorder-item" {...sortable.itemProps(index)}>
            <DragHandle label={entry.label} {...sortable.handleProps(index)} />
            <span className="reorder-row">
              {entry.online !== undefined && (
                <span
                  className={`agent-status${entry.online ? ' agent-status-online' : ''}`}
                  aria-hidden="true"
                />
              )}
              <span className="reorder-name">{entry.label}</span>
            </span>
          </li>
        ))}
      </ul>
    </section>
  );
}
