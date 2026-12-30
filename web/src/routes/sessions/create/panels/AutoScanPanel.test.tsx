import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import type { WorkspaceSummary } from '../../../../api/workspaceRepository';
import type { ChatSupport } from '../../../../protocol/dto/agentVersion';
import type { AutoScanSourcesView } from '../useAutoScanSources';
import { INITIAL_WIZARD_STATE, type AutoScanUi, type WizardState } from '../wizardState';
import { AutoScanPanel } from './AutoScanPanel';

const workspace: WorkspaceSummary = {
  name: 'mobaide',
  path: '/srv/mobaide',
  order: 0,
  has_linear_key: true,
  is_git: true,
  path_exists: true,
  auto_scan_prompt: undefined,
};

const SOURCES: AutoScanSourcesView = {
  github: { kind: 'loading' },
  githubChecking: false,
  githubLabels: { status: 'idle', labels: [], issueTypes: [], error: null },
  checkGitHub: () => undefined,
  retryGitHubLabels: () => undefined,
  openGitHubSetup: null,
  githubSetupPending: false,
  githubSetupError: null,
  linear: undefined,
  linearLoading: false,
  refreshLinear: () => undefined,
  saveLinearKey: () => undefined,
  linearKeySaving: false,
  linearKeyError: null,
};

function renderClaudeScan(ui: AutoScanUi, chatSupport: ChatSupport): void {
  const state: WizardState = {
    ...INITIAL_WIZARD_STATE,
    autoScanSetup: { ...INITIAL_WIZARD_STATE.autoScanSetup, cli: 'claude', ui },
  };
  render(
    <AutoScanPanel
      workspace={workspace}
      state={state}
      sources={['github']}
      agents={[
        {
          id: 'claude',
          name: 'Claude Code',
          available: true,
          chatSupport,
          chat: chatSupport.kind === 'available',
        },
      ]}
      models={{ claude: null, codex: null, codexDetails: null, antigravity: null }}
      sourcesView={SOURCES}
      submitting={false}
      dispatch={() => undefined}
    />,
  );
}

afterEach(() => {
  cleanup();
});

describe('AutoScanPanel — Claude Code Mode', () => {
  const OLDER: ChatSupport = { kind: 'available', resume: true, live: false, codeMode: false };
  const CODE_MODE: ChatSupport = { kind: 'available', resume: true, live: false, codeMode: true };

  it.each<[string, AutoScanUi, ChatSupport, boolean]>([
    ['terminal scan', 'terminal', OLDER, true],
    ['chat scan on an older agent', 'chat', OLDER, false],
    ['chat scan on an agent whose chat honours it', 'chat', CODE_MODE, true],
  ])('Code Mode for a %s', (_name, ui, chatSupport, shown) => {
    renderClaudeScan(ui, chatSupport);

    if (shown) {
      expect(screen.getByLabelText('Code Mode')).toBeInTheDocument();
    } else {
      expect(screen.queryByLabelText('Code Mode')).not.toBeInTheDocument();
    }
  });
});
