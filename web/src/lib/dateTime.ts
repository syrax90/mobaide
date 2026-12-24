/** A short date and time in the locale and the time zone of this browser. */
export function shortDateTime(time: number): string {
  return new Date(time).toLocaleString(undefined, { dateStyle: 'short', timeStyle: 'short' });
}

/** The same for an ISO time of the relay. A text that is no time stays as it is. */
export function relayDateTime(iso: string): string {
  const time = Date.parse(iso);
  return Number.isNaN(time) ? iso : shortDateTime(time);
}
