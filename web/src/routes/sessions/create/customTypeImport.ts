/**
 * The computers that were offered the import of the account's custom agent
 * types in this app run (PROTOCOL.md "Custom agent types on the agent",
 * Import). The wizard offers it by itself at most once for each computer until
 * the computer says `import_done`; after that only the user's own action
 * opens it.
 */
const offered = new Set<string>();

/** `true` the first time for an agent ID in this app run. */
export function claimImportOffer(agentId: string): boolean {
  if (offered.has(agentId)) return false;
  offered.add(agentId);
  return true;
}
