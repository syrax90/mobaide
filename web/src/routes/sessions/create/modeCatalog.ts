/**
 * The mode picker's cards: titles, subtitles, and what disables each one.
 *
 * Copy is ported verbatim from `CreateSessionScreen.kt` / `.swift` so the three
 * clients read identically.
 */
import {
  autoScanCapability,
  chatSupport,
  cliAvailable,
  cliKnown,
  type AgentVersionInfo,
} from '../../../protocol/dto/agentVersion';
import type { WorkspaceSummary } from '../../../api/workspaceRepository';
import type { CustomAgentType } from '../../../api/customAgentTypeRepository';
import { BUILT_IN_MODES, type BuiltInMode, type WizardMode } from './wizardState';

export interface ModeCard {
  mode: WizardMode;
  title: string;
  subtitle: string;
  /** Monospaced, one line — the custom type's command. */
  command?: string;
  enabled: boolean;
  /** Rendered in warning yellow when the card is disabled. */
  disabledReason?: string;
}

const BUILT_IN_COPY: Readonly<Record<BuiltInMode, { title: string; subtitle: string }>> = {
  claude: { title: 'Claude Code', subtitle: 'Configure and launch a Claude session.' },
  codex: { title: 'Codex', subtitle: 'Configure and launch an OpenAI Codex session.' },
  antigravity: {
    title: 'Antigravity',
    subtitle: 'Configure and launch a Google Antigravity session.',
  },
  opencode: { title: 'OpenCode', subtitle: 'Configure and launch an OpenCode session.' },
  copilot: {
    title: 'GitHub Copilot',
    subtitle: 'Configure and launch a GitHub Copilot session.',
  },
  cursor: {
    title: 'Cursor',
    subtitle: 'Configure and launch a Cursor session.',
  },
  junie: {
    title: 'Junie',
    subtitle: 'Configure and launch a Junie session.',
  },
  pi: {
    title: 'Pi',
    subtitle: 'Configure and launch a Pi session.',
  },
  goose: {
    title: 'Goose',
    subtitle: 'Configure and launch a Goose chat session.',
  },
  auto_scan: {
    title: 'Auto Scan',
    subtitle: 'Scan Linear for matching issues and launch sessions.',
  },
  shell: { title: 'Terminal', subtitle: 'Bash / cmd in the chosen directory' },
};

/** The Auto Scan card's subtitle for an agent that scans GitHub or Linear with any agent. */
const AUTO_SCAN_SUBTITLE = 'Scan GitHub or Linear issues and launch agent sessions.';

const MISSING_CLI: Readonly<Record<string, string>> = {
  claude: 'Claude CLI is not installed on the agent.',
  codex: 'Codex CLI is not installed on the agent.',
  antigravity: 'Antigravity CLI (agy) is not installed on the agent.',
  opencode: 'OpenCode CLI is not installed on the agent.',
  copilot: 'GitHub Copilot CLI is not installed on the agent.',
  cursor: 'Cursor CLI is not installed on the agent.',
  junie: 'Junie CLI is not installed on the agent.',
  pi: 'Pi is not installed on the agent.',
  goose: 'Goose is not installed on the agent.',
};

/**
 * Only an explicit `false` disables.
 *
 * An absent probe, an unreachable agent or a capability block a newer agent
 * reshaped all read as "unknown", and unknown must stay launchable: greying out
 * a mode that would have worked is worse than surfacing the agent's own error.
 */
function cliEnabled(capabilities: AgentVersionInfo | undefined, cliId: string): boolean {
  return cliAvailable(capabilities, cliId) !== false;
}

export function buildModeCards(input: {
  capabilities: AgentVersionInfo | undefined;
  workspace: WorkspaceSummary | null;
  customTypes: readonly CustomAgentType[];
}): ModeCard[] {
  const claudeEnabled = cliEnabled(input.capabilities, 'claude');

  const builtIns = BUILT_IN_MODES.map((mode): ModeCard => {
    const copy = BUILT_IN_COPY[mode];
    switch (mode) {
      case 'claude':
      case 'codex':
      case 'antigravity': {
        const enabled = cliEnabled(input.capabilities, mode);
        return {
          mode,
          ...copy,
          enabled,
          disabledReason: enabled ? undefined : MISSING_CLI[mode],
        };
      }
      case 'opencode': {
        // An agent from before OpenCode support would open a plain shell for it.
        if (!cliKnown(input.capabilities, mode)) {
          return {
            mode,
            ...copy,
            enabled: false,
            disabledReason: 'Update Mobaide on your PC to use OpenCode.',
          };
        }
        const enabled = cliEnabled(input.capabilities, mode);
        return {
          mode,
          ...copy,
          enabled,
          disabledReason: enabled ? undefined : MISSING_CLI[mode],
        };
      }
      case 'copilot': {
        // An agent from before GitHub Copilot support would open a plain shell for it.
        if (!cliKnown(input.capabilities, mode)) {
          return {
            mode,
            ...copy,
            enabled: false,
            disabledReason: 'Update Mobaide on your PC to use GitHub Copilot.',
          };
        }
        const enabled = cliEnabled(input.capabilities, mode);
        return {
          mode,
          ...copy,
          enabled,
          disabledReason: enabled ? undefined : MISSING_CLI[mode],
        };
      }
      case 'cursor': {
        // An agent from before Cursor support would open a plain shell for it.
        if (!cliKnown(input.capabilities, mode)) {
          return {
            mode,
            ...copy,
            enabled: false,
            disabledReason: 'Update Mobaide on your PC to use Cursor.',
          };
        }
        const enabled = cliEnabled(input.capabilities, mode);
        return {
          mode,
          ...copy,
          enabled,
          disabledReason: enabled ? undefined : MISSING_CLI[mode],
        };
      }
      case 'junie': {
        // An agent from before Junie support would open a plain shell for it.
        if (!cliKnown(input.capabilities, mode)) {
          return {
            mode,
            ...copy,
            enabled: false,
            disabledReason: 'Update Mobaide on your PC to use Junie.',
          };
        }
        const enabled = cliEnabled(input.capabilities, mode);
        return {
          mode,
          ...copy,
          enabled,
          disabledReason: enabled ? undefined : MISSING_CLI[mode],
        };
      }
      case 'pi': {
        // An agent from before Pi support would open a plain shell for it.
        if (!cliKnown(input.capabilities, mode)) {
          return {
            mode,
            ...copy,
            enabled: false,
            disabledReason: 'Update Mobaide on your PC to use Pi.',
          };
        }
        const enabled = cliEnabled(input.capabilities, mode);
        return {
          mode,
          ...copy,
          enabled,
          disabledReason: enabled ? undefined : MISSING_CLI[mode],
        };
      }
      case 'goose': {
        // An agent from before Goose support would open a plain shell for it.
        if (!cliKnown(input.capabilities, mode)) {
          return {
            mode,
            ...copy,
            enabled: false,
            disabledReason: 'Update Mobaide on your PC to use Goose.',
          };
        }
        if (!cliEnabled(input.capabilities, mode)) {
          return { mode, ...copy, enabled: false, disabledReason: MISSING_CLI[mode] };
        }
        // Goose has the chat view only: there is no terminal to fall back to.
        if (chatSupport(input.capabilities, mode).kind === 'unavailable') {
          return {
            mode,
            ...copy,
            enabled: false,
            disabledReason: 'The chat view is not available for Goose on your PC.',
          };
        }
        return { mode, ...copy, enabled: true };
      }
      case 'auto_scan': {
        // An agent with `capabilities.autoscan` — or one whose probe has not
        // answered yet, read optimistically like every other card — scans
        // GitHub or Linear with any agent, chosen in the config step. All it
        // needs here is a stored workspace to remember the choices on.
        // Treating "not answered" as the legacy rule would also make the
        // wizard's URL clamp bounce a keyless workspace back to this step
        // each time the wizard remounts, as it does on the way back from the
        // GitHub setup terminal.
        if (input.capabilities === undefined || autoScanCapability(input.capabilities) !== null) {
          const enabled = input.workspace !== null;
          return {
            mode,
            ...copy,
            subtitle: AUTO_SCAN_SUBTITLE,
            enabled,
            disabledReason: enabled ? undefined : 'Auto Scan needs a saved workspace.',
          };
        }
        // An older agent drives Claude against Linear issues, so it needs both.
        const hasLinearKey = input.workspace?.has_linear_key === true;
        const enabled = claudeEnabled && hasLinearKey;
        return {
          mode,
          ...copy,
          enabled,
          disabledReason: enabled
            ? undefined
            : claudeEnabled
              ? 'Auto Scan needs a Linear API key for this workspace.'
              : "Auto Scan needs the Claude CLI, which isn't installed on the agent.",
        };
      }
      default:
        // A shell always exists; nothing to probe.
        return { mode, ...copy, enabled: true };
    }
  });

  const custom = input.customTypes.map(
    (type): ModeCard => ({
      mode: `custom_${type.id}`,
      title: type.name,
      subtitle: type.command,
      command: type.command,
      enabled: true,
    }),
  );

  return [...builtIns, ...custom];
}

/**
 * Put the cards in the account's saved order (`/api/session-mode-order`).
 *
 * A card the order names is ranked by its position there. A card it does not
 * name — a custom type created after the last reorder, or a mode a newer
 * client added — keeps its default place relative to the other unnamed cards,
 * after the named ones. Ids that match no card (a deleted type) are skipped.
 * Same rule on Android and iOS.
 */
export function applyModeOrder<T extends { mode: string }>(
  cards: readonly T[],
  order: readonly string[],
): T[] {
  if (order.length === 0) return [...cards];
  const rank = new Map(order.map((mode, index) => [mode, index]));
  return cards
    .map((card, index) => ({ card, key: rank.get(card.mode) ?? order.length + index }))
    .sort((a, b) => a.key - b.key)
    .map(({ card }) => card);
}
