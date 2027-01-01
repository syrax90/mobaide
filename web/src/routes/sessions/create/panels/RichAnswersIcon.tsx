/**
 * What a rich answer looks like: a pie chart, bars and text in one picture.
 * The same drawing, on the same 24-unit grid, is on Android and iOS
 * (`RichAnswersIcon`). Decorative: the check box has its own label.
 */
export function RichAnswersIcon() {
  return (
    <svg className="rich-answers-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <path className="rich-answers-icon-pie" d="M8 9V2A7 7 0 1 0 15 9Z" />
      <path className="rich-answers-icon-slice" d="M9.5 7.5V.5A7 7 0 0 1 16.5 7.5Z" />
      <path className="rich-answers-icon-bars" d="M13 18h3v5h-3zM17 14h3v9h-3zM21 10h3v13h-3z" />
      <path className="rich-answers-icon-text" d="M1 18h10v2H1zM1 21h7v2H1z" />
    </svg>
  );
}
