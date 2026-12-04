/**
 * The clock of the liveness rules (PROTOCOL.md "Secure channel liveness").
 *
 * The 90-second rule must count the time that the device slept: a record that
 * the relay held back over a sleep is old, whatever the page saw of that time.
 * `performance.now()` can stop while the system sleeps, so it is not enough
 * alone. The wall clock counts sleep but can be set back. This clock takes the
 * larger of the two elapsed times and never runs backward. A wall clock that
 * is set forward makes it jump, which can only close a connection early.
 */
export function sleepAwareClock(
  wall: () => number = () => Date.now(),
  monotonic: () => number = () => performance.now(),
): () => number {
  const wallStart = wall();
  const monotonicStart = monotonic();
  let last = 0;
  return () => {
    last = Math.max(last, wall() - wallStart, monotonic() - monotonicStart);
    return last;
  };
}

/** One clock for every connection of the page, in milliseconds since it loaded. */
export const elapsedNow = sleepAwareClock();
