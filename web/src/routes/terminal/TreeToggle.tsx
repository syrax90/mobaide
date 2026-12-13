/** A tree node's fold button: chevron, name and the count of rows under it. */
export function TreeToggle({
  label,
  count,
  expanded,
  onToggle,
}: {
  label: string;
  count: number;
  expanded: boolean;
  onToggle: () => void;
}) {
  return (
    <button type="button" className="sessions-tree-toggle" aria-expanded={expanded} onClick={onToggle}>
      <span className="sessions-tree-chevron" aria-hidden="true">
        {expanded ? '▾' : '▸'}
      </span>
      <span className="sessions-tree-name">{label}</span>
      <span className="sessions-tree-count">({count})</span>
    </button>
  );
}
