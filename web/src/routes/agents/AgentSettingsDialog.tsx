import { useId } from 'react';
import type { Agent } from '../../api/agentRepository';
import { Modal } from '../../components/Modal';
import { CheckboxField } from '../../components/form/CheckboxField';
import {
  KEEP_AWAKE_STATE,
  type ContinueInterruptedChats,
  type KeepAwakeStatus,
} from '../../protocol/dto/agentSettings';
import { useAgentEvents } from '../../realtime/useAgentEvents';
import { useAgentEncryption } from '../../securechannel/encryptionState';
import { useVoiceReprobeOnline, voiceQueryFailed } from '../../voice/useVoiceStatus';
import { AgentEncryptionDetails, encryptionLine, useAgentBlock } from './AgentEncryption';
import { AgentSettingsSection } from './AgentSettingsSection';
import { AntigravityKeySetting } from './AntigravityKeySetting';
import { PreviewsSetting } from './PreviewsSetting';
import {
  useAgentSettings,
  useAntigravityKeyCapability,
  useContinueInterruptedChatsCapability,
  useContinueInterruptedChatsSetting,
  useKeepAwakeCapability,
  useKeepAwakeSetting,
  usePreviewsSettingCapability,
} from './useKeepAwake';

interface AgentSettingsDialogProps {
  agent: Agent;
  onClose: () => void;
}

const KEEP_AWAKE_TITLE = 'Keep awake';

/** Android `KeepAwakeCopy` and iOS `KeepAwakeCopy` hold the same text. */
export function keepAwakeHint(agentName: string): string {
  return (
    `Keeps your sessions reachable while ${agentName} is idle. ` +
    'The screen can still turn off on most computers. Closing a laptop lid still puts it to sleep.'
  );
}

/** Android `ContinueChatsCopy` and iOS `ContinueChatsCopy` hold the same text. */
const CONTINUE_CHATS = {
  title: 'Interrupted chats',
  label: 'Continue interrupted chats after a restart',
  hint:
    'If your computer or the Mobaide agent restarts during a turn and is back within an hour, ' +
    'the chat goes on by itself. Uses tokens. A command that was cut may run again.',
};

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
  const continueChatsSetting =
    useContinueInterruptedChatsCapability(agent.agentId).data === true;
  const encryption = useAgentEncryption(agent);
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
    const continueChats = settings.data.continue_interrupted_chats;
    body = (
      <>
        {previewsSetting && previews !== undefined && (
          <PreviewsSetting
            agentId={agent.agentId}
            agentName={agent.name}
            status={previews}
          />
        )}
        <KeepAwakeSetting
          agentId={agent.agentId}
          agentName={agent.name}
          status={settings.data.keep_awake}
        />
        {continueChatsSetting && continueChats !== undefined && (
          <ContinueChatsSetting
            agentId={agent.agentId}
            agentName={agent.name}
            status={continueChats}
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
    <Modal labelledBy={titleId} onClose={onClose} className="agent-settings-dialog">
      <h2 id={titleId}>Settings · {agent.name}</h2>
      <div className="agent-settings">
        {/* The details name their own region, and hold the approval dialog while a state loads. */}
        <div className="agent-settings-section">
          {encryptionLine(encryption) !== null && <h3 className="field-label">Encryption</h3>}
          <AgentEncryptionDetails agent={agent} />
        </div>
        {body}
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
    <AgentSettingsSection title={KEEP_AWAKE_TITLE}>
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
    </AgentSettingsSection>
  );
}

function ContinueChatsSetting({
  agentId,
  agentName,
  status,
}: {
  agentId: string;
  agentName: string;
  status: ContinueInterruptedChats;
}) {
  const save = useContinueInterruptedChatsSetting(agentId);
  return (
    <AgentSettingsSection title={CONTINUE_CHATS.title}>
      <CheckboxField
        label={CONTINUE_CHATS.label}
        hint={CONTINUE_CHATS.hint}
        checked={save.isPending ? save.variables : status.enabled}
        disabled={save.isPending}
        onChange={(on) => {
          save.mutate(on);
        }}
      />
      {save.isError && (
        <p className="agent-settings-error" role="alert">
          Couldn’t save this setting on {agentName}. Try again.
        </p>
      )}
    </AgentSettingsSection>
  );
}
