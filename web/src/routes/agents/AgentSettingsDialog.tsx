import { useId } from 'react';
import type { Agent } from '../../api/agentRepository';
import { Modal } from '../../components/Modal';
import { CheckboxField } from '../../components/form/CheckboxField';
import {
  KEEP_AWAKE_STATE,
  type KeepAwakeStatus,
  type PreviewsSettings,
} from '../../protocol/dto/agentSettings';
import { PREVIEW_TEXT } from '../../previews/previewText';
import { useAgentEvents } from '../../realtime/useAgentEvents';
import { useVoiceReprobeOnline, voiceQueryFailed } from '../../voice/useVoiceStatus';
import { AgentEncryptionDetails, useAgentBlock } from './AgentEncryption';
import { AntigravityKeySetting } from './AntigravityKeySetting';
import {
  useAgentSettings,
  useAntigravityKeyCapability,
  useKeepAwakeCapability,
  useKeepAwakeSetting,
  usePreviewsAllowedSetting,
  usePreviewsSettingCapability,
} from './useKeepAwake';

interface AgentSettingsDialogProps {
  agent: Agent;
  onClose: () => void;
}

/** Android `KeepAwakeCopy` and iOS `KeepAwakeCopy` hold the same text. */
export function keepAwakeHint(agentName: string): string {
  return (
    `Stops ${agentName} from going to sleep while it is idle, so your sessions stay reachable. ` +
    'The screen can still turn off, except on some Windows laptops on battery, ' +
    'where it stays on and does not lock by itself. Closing a laptop lid still puts it to sleep.'
  );
}

/**
 * The settings stored on one agent, shared by every client of it. Holds the
 * agent's events channel while open, so a change made elsewhere, or a lock
 * the computer lost, arrives as `agent_settings.changed`.
 */
export function AgentSettingsDialog({ agent, onClose }: AgentSettingsDialogProps) {
  const titleId = useId();
  useAgentEvents(agent.agentId);
  const capability = useKeepAwakeCapability(agent.agentId);
  const probeFailed = voiceQueryFailed(capability);
  const supported = capability.data === true;
  const antigravityKey = useAntigravityKeyCapability(agent.agentId).data === true;
  const previewsSetting = usePreviewsSettingCapability(agent.agentId).data === true;
  const settings = useAgentSettings(agent.agentId, supported);
  const settingsFailed = supported && voiceQueryFailed(settings);
  // The capability probe is shared with voice input: the same re-probe when
  // the agent list says the agent came back online.
  useVoiceReprobeOnline(agent.agentId, agent.online);

  const blocked = useAgentBlock(agent.agentId) !== null;

  let body;
  if (blocked) {
    // The encryption section below says why, and what to do.
    body = null;
  } else if (capability.isPending && !probeFailed) {
    body = (
      <p className="page-note" role="status">
        Checking {agent.name}…
      </p>
    );
  } else if (probeFailed) {
    body = <p role="alert">Couldn&rsquo;t reach {agent.name}. Is it online?</p>;
  } else if (!supported) {
    body = (
      <p role="status">
        {agent.name} runs a Mobaide agent without this setting. It updates itself; check again
        after its next update.
      </p>
    );
  } else if (settings.data === undefined) {
    body = settingsFailed ? (
      <p role="alert">Couldn&rsquo;t reach {agent.name}. Is it online?</p>
    ) : (
      <p className="page-note" role="status">
        Checking {agent.name}…
      </p>
    );
  } else {
    const antigravity = settings.data.antigravity;
    const previews = settings.data.previews;
    body = (
      <>
        <KeepAwakeSetting
          agentId={agent.agentId}
          agentName={agent.name}
          status={settings.data.keep_awake}
        />
        {previewsSetting && previews !== undefined && (
          <PreviewsSetting
            agentId={agent.agentId}
            agentName={agent.name}
            status={previews}
            strictMode={agent.strictMode}
          />
        )}
        {antigravityKey && antigravity !== undefined && (
          <AntigravityKeySetting
            agentId={agent.agentId}
            agentName={agent.name}
            status={antigravity}
          />
        )}
      </>
    );
  }

  return (
    <Modal labelledBy={titleId} onClose={onClose}>
      <h2 id={titleId}>Settings · {agent.name}</h2>
      <div className="agent-settings">
        {body}
        <AgentEncryptionDetails agent={agent} />
      </div>
      <div className="button-row agent-settings-footer">
        <button type="button" className="button" onClick={onClose}>
          Close
        </button>
      </div>
    </Modal>
  );
}

function KeepAwakeSetting({
  agentId,
  agentName,
  status,
}: {
  agentId: string;
  agentName: string;
  status: KeepAwakeStatus;
}) {
  const save = useKeepAwakeSetting(agentId);
  const unsupported = status.state === KEEP_AWAKE_STATE.unsupported;
  // While a change is saved the box shows it; the answer then shows what the
  // agent applied.
  const checked = save.isPending ? (save.variables ?? status.enabled) : status.enabled;
  let note: { text: string; alert: boolean } | null = null;
  if (save.isError) {
    note = { text: `Couldn’t save this setting on ${agentName}. Try again.`, alert: true };
  } else if (unsupported) {
    note = { text: status.message ?? `${agentName} can’t be kept awake.`, alert: false };
  } else if (!save.isPending && status.enabled && status.state !== KEEP_AWAKE_STATE.active) {
    const reason = status.message ?? 'The computer did not say why.';
    note = { text: `${agentName} can’t stay awake: ${reason}`, alert: true };
  } else if (status.state === KEEP_AWAKE_STATE.active && status.message) {
    note = { text: status.message, alert: false };
  }
  return (
    <>
      <CheckboxField
        label={`Keep ${agentName} awake`}
        hint={keepAwakeHint(agentName)}
        checked={checked}
        disabled={save.isPending || (unsupported && !status.enabled)}
        onChange={(on) => {
          save.mutate(on);
        }}
      />
      {note !== null && (
        <p
          className={note.alert ? 'agent-settings-error' : 'page-note'}
          role={note.alert ? 'alert' : 'status'}
        >
          {note.text}
        </p>
      )}
    </>
  );
}

/** "Allow previews": the dev-server previews of this computer. Turning it off closes every preview. */
function PreviewsSetting({
  agentId,
  agentName,
  status,
  strictMode,
}: {
  agentId: string;
  agentName: string;
  status: PreviewsSettings;
  /** The agent list says that the computer is in strict mode, so no preview opens. */
  strictMode: boolean;
}) {
  const save = usePreviewsAllowedSetting(agentId);
  const checked = save.isPending ? (save.variables ?? status.allowed) : status.allowed;
  let note: { text: string; alert: boolean } | null = null;
  if (save.isError) note = { text: PREVIEW_TEXT.allowSaveFailed(agentName), alert: true };
  else if (strictMode) note = { text: PREVIEW_TEXT.strict, alert: false };
  return (
    <>
      <CheckboxField
        label={PREVIEW_TEXT.allowLabel}
        hint={PREVIEW_TEXT.allowHint(agentName)}
        checked={checked}
        disabled={save.isPending}
        onChange={(on) => {
          save.mutate(on);
        }}
      />
      {note !== null && (
        <p
          className={note.alert ? 'agent-settings-error' : 'page-note'}
          role={note.alert ? 'alert' : 'status'}
        >
          {note.text}
        </p>
      )}
    </>
  );
}
