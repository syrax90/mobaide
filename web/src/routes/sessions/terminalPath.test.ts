import { describe, expect, it } from 'vitest';
import { parseWizardLocation } from './create/wizardUrl';
import { newSessionPath, terminalPath } from './terminalPath';

describe('terminalPath', () => {
  it('escapes ids that would otherwise change the shape of the path', () => {
    // Both ids are server-generated, but a `/` would silently retarget the
    // navigation at a different route.
    expect(terminalPath('a/b', 'x y')).toBe('/agents/a%2Fb/sessions/x%20y');
  });
});

describe('newSessionPath', () => {
  it('builds the wizard route and escapes the agent id', () => {
    expect(newSessionPath('agent-1')).toBe('/agents/agent-1/new-session');
    expect(newSessionPath('a/b')).toBe('/agents/a%2Fb/new-session');
  });

  it('with a workspace, opens the wizard past the workspace step with it chosen', () => {
    // The wizard reads the query back; a name with URL syntax in it must
    // arrive whole, not cut at the `&` or the `#`.
    const url = new URL(newSessionPath('a/b', 'R&D #2'), 'http://localhost');

    expect(url.pathname).toBe('/agents/a%2Fb/new-session');
    expect(parseWizardLocation(url.searchParams)).toEqual({
      step: 'mode',
      mode: null,
      selection: { kind: 'stored', name: 'R&D #2' },
    });
  });
});
