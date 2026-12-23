import { createContext } from 'react';

/**
 * Set by a session screen while previews can be offered: called with the href
 * of a clicked chat link, it answers true when it took the click (a
 * `localhost` link). Null everywhere else, so links behave as before.
 */
export const PreviewLinkContext = createContext<((href: string) => boolean) | null>(null);
