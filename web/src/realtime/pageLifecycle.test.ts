import { describe, expect, it } from 'vitest';
import { onPageRestore } from './pageLifecycle';

describe('onPageRestore', () => {
  it('fires only for a page that comes back from the back/forward cache', () => {
    // Every plain load fires `pageshow` as well; a resume on it would re-open
    // every channel the page has just opened.
    let restores = 0;
    const stop = onPageRestore(() => {
      restores += 1;
    });

    window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: false }));
    expect(restores).toBe(0);

    window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }));
    expect(restores).toBe(1);

    stop();
    window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }));
    expect(restores).toBe(1);
  });
});
