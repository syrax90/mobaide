/**
 * Whether the primary pointer is a mouse or a trackpad, so the user types on a
 * physical keyboard. Handing focus back to a text field is for them: on a touch
 * screen it would pop the soft keyboard over the screen.
 */
export function hasFinePointer(): boolean {
  return typeof window.matchMedia === 'function' && window.matchMedia('(pointer: fine)').matches;
}
