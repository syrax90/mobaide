/** "11/22/26, 5:30 PM" in the device's locale and time zone. */
export function shortDateTime(time: number): string {
  return new Date(time).toLocaleString(undefined, { dateStyle: 'short', timeStyle: 'short' });
}

/** {@link shortDateTime} of an ISO time from the relay; an unreadable one shows as it came. */
export function relayDateTime(iso: string): string {
  const time = Date.parse(iso);
  return Number.isNaN(time) ? iso : shortDateTime(time);
}
