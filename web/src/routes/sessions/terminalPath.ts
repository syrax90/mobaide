import { serializeWizardLocation } from './create/wizardUrl';

/**
 * The terminal route's URL.
 *
 * Both ids are percent-encoded: they are server-generated, but a `/` in either
 * would otherwise silently retarget the navigation at a different route.
 */
export function terminalPath(agentId: string, sessionId: string): string {
  return `/agents/${encodeURIComponent(agentId)}/sessions/${encodeURIComponent(sessionId)}`;
}

/**
 * The create-wizard route for an agent. With a workspace, the wizard opens on
 * the agent step with that workspace already chosen.
 */
export function newSessionPath(agentId: string, workspaceName?: string): string {
  const path = `/agents/${encodeURIComponent(agentId)}/new-session`;
  if (workspaceName === undefined) return path;
  const search = serializeWizardLocation({
    step: 'mode',
    mode: null,
    selection: { kind: 'stored', name: workspaceName },
  });
  return `${path}?${search.toString()}`;
}
