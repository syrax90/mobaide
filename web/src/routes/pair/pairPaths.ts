/**
 * The pairing page for a computer that is already paired: it shows only the
 * steps of `mobaide-agent devices add`, not the pairing of a new computer.
 */
export const SECURE_PATH = '/pair?secure';

/** True when the query of `/pair` asks for the "Secure this computer" steps. */
export function isSecureSearch(search: string): boolean {
  return new URLSearchParams(search).has('secure');
}
