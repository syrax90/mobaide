/** An up arrow beside a down arrow, on the 16-unit pixel grid. */
export function ReorderIcon() {
  return (
    <svg
      className="sessions-panel-header-icon"
      viewBox="0 0 16 16"
      aria-hidden="true"
      focusable="false"
    >
      <rect x="4" y="2" width="2" height="1" />
      <rect x="3" y="3" width="4" height="1" />
      <rect x="2" y="4" width="6" height="1" />
      <rect x="4" y="5" width="2" height="9" />
      <rect x="10" y="2" width="2" height="9" />
      <rect x="8" y="11" width="6" height="1" />
      <rect x="9" y="12" width="4" height="1" />
      <rect x="10" y="13" width="2" height="1" />
    </svg>
  );
}
