import { useId, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import type { Agent } from '../../api/agentRepository';
import { ApiError } from '../../api/errors';
import { listDevices, platformLabel, type Device } from '../../api/deviceRepository';
import { Modal } from '../../components/Modal';
import { CheckboxField } from '../../components/form/CheckboxField';
import { relayDateTime } from '../../lib/dateTime';
import { queryKeys } from '../../lib/queryKeys';
import { useAgentEvents } from '../../realtime/useAgentEvents';
import {
  isOlderAgentError,
  listSecureDevices,
  orderedAtNow,
  removeSecureDevice,
  setRefuseBrowsers,
  turnOnStrictMode,
  type RemoveOutcome,
  type SecureDevice,
  type SecureDeviceList,
} from '../../securechannel/deviceManagement';
import {
  DEVICE_LIST_COPY,
  ENCRYPTION_COPY,
  REMOVE_COPY,
  approvedByLabel,
  browsersOffBody,
  browsersSaveFailed,
  deviceCountNote,
  deviceListLoadFailed,
  deviceListOffline,
  deviceListTitle,
  removeDeviceBody,
  strictOnBody,
  strictOnOthersIntro,
} from '../../securechannel/encryptionCopy';
import { isBlockingEncryption, useAgentEncryption } from '../../securechannel/encryptionState';
import { AgentEncryptionDetails, useApprovalDialog } from './AgentEncryption';
import {
  useAgentSettings,
  usePreviewsSettingCapability,
  usePreviewsStrictCapability,
} from './useKeepAwake';

/** The agent answered the setting itself: not a `5xx`, and not no answer. */
function reachedAgent(error: unknown): boolean {
  return error instanceof ApiError && error.status < 500;
}

/** The line under the list after a remove, or `null` when it went through. */
function removeNote(outcome: RemoveOutcome): { text: string; alert: boolean } | null {
  switch (outcome.kind) {
    case 'sent':
      return null;
    case 'queued':
      return { text: REMOVE_COPY.queued, alert: false };
    case 'notSaved':
      return { text: REMOVE_COPY.notSaved, alert: true };
    case 'refused':
      return {
        text: outcome.olderAgent ? DEVICE_LIST_COPY.olderAgent : DEVICE_LIST_COPY.saveFailed,
        alert: true,
      };
  }
}

function formatTime(value: string | null): string {
  if (value === null || value === '') return DEVICE_LIST_COPY.never;
  return relayDateTime(value);
}

function addedByText(device: SecureDevice, list: SecureDeviceList): string {
  if (device.addedBy !== 'approval') return DEVICE_LIST_COPY.addedByPairing;
  const approver = list.devices.find((row) => row.deviceKey === device.approvedBy);
  return approver === undefined ? DEVICE_LIST_COPY.approvedByUnknown : approvedByLabel(approver.name);
}

/**
 * The account's devices that this computer does not list: they lose access in
 * strict mode. Device IDs compare without case.
 */
function devicesOutside(accountDevices: readonly Device[], list: SecureDeviceList): Device[] {
  const listed = new Set(
    list.devices.map((device) => device.deviceId.toLowerCase()).filter((id) => id !== ''),
  );
  return accountDevices.filter((device) => !listed.has(device.deviceId.toLowerCase()));
}

function deviceName(device: Device): string {
  return device.name === null || device.name.trim() === '' ? DEVICE_LIST_COPY.unnamedDevice : device.name;
}

/**
 * One row per name and platform, in the order of the list. Reinstalls leave
 * old records with the same name, so a repeated row shows its count.
 */
function countedDevices(devices: readonly Device[]): { device: Device; count: number }[] {
  const rows = new Map<string, { device: Device; count: number }>();
  for (const device of devices) {
    const key = `${deviceName(device)}\u0000${device.platform}`;
    const row = rows.get(key);
    if (row === undefined) rows.set(key, { device, count: 1 });
    else row.count += 1;
  }
  return [...rows.values()];
}

/** Why the mode did not change. */
function strictSaveFailed(error: unknown, computerName: string): string {
  if (isOlderAgentError(error)) return DEVICE_LIST_COPY.olderAgent;
  return browsersSaveFailed(computerName, reachedAgent(error));
}

type Dialog =
  | { kind: 'none' }
  | { kind: 'remove'; device: SecureDevice }
  | { kind: 'browsersOff' }
  | { kind: 'strictOn'; refuseBrowsers: boolean };

/**
 * The devices that one encrypted computer lets connect (PROTOCOL.md "Secure
 * channel device management"). Every call is an order on the request channel.
 * Holds the agent's events channel while open, so `secure_devices.changed`
 * reads the list again.
 */
export function AgentDevicesDialog({ agent, onClose }: { agent: Agent; onClose: () => void }) {
  const titleId = useId();
  const queryClient = useQueryClient();
  useAgentEvents(agent.agentId);
  const encryption = useAgentEncryption(agent);
  const blocked = isBlockingEncryption(encryption);
  // Outside the details: an approval pins the computer and they go.
  const approval = useApprovalDialog();
  const [dialog, setDialog] = useState<Dialog>({ kind: 'none' });
  const cancelRef = useRef<HTMLButtonElement>(null);

  const key = queryKeys.secureDevices(agent.agentId);
  const list = useQuery({
    queryKey: key,
    queryFn: () => listSecureDevices(agent.agentId),
    enabled: agent.online && encryption.kind === 'encrypted',
    retry: false,
  });

  const refresh = () => queryClient.invalidateQueries({ queryKey: key });

  // Previews are the one exception that the user can allow in strict mode.
  const previewsStrict = usePreviewsStrictCapability(agent.agentId).data === true;
  const settings = useAgentSettings(
    agent.agentId,
    previewsStrict && list.data?.strictMode === true,
  );
  const strictHint =
    previewsStrict && list.data?.strictMode === true && settings.data?.previews?.allowed === true
      ? DEVICE_LIST_COPY.strictModeHintWithPreviews
      : DEVICE_LIST_COPY.strictModeHint;

  // A remove order waits in the queue when the computer does not answer it.
  const remove = useMutation({
    mutationFn: ({ device, orderedAt }: { device: SecureDevice; orderedAt: number }) =>
      removeSecureDevice(agent.agentId, device.deviceKey, orderedAt, agent.online, device.name),
    onSettled: async () => {
      setDialog({ kind: 'none' });
      await refresh();
    },
  });

  // The mode: an order on the request channel, never queued, like the browser
  // setting. A device can turn it on, but not off. The same order can refuse
  // browsers too.
  const strict = useMutation({
    mutationFn: ({ refuseBrowsers }: { refuseBrowsers: boolean }) =>
      turnOnStrictMode(agent.agentId, { refuseBrowsers }),
    onSuccess: (settings) => {
      queryClient.setQueryData<SecureDeviceList>(key, (current) =>
        current === undefined
          ? current
          : { ...current, strictMode: settings.strictMode, refuseBrowsers: settings.refuseBrowsers },
      );
    },
    onSettled: async () => {
      setDialog({ kind: 'none' });
      await refresh();
    },
  });

  // The account's devices, for the warning before strict mode goes on.
  const accountDevices = useQuery({
    queryKey: queryKeys.devices(),
    queryFn: listDevices,
    enabled: dialog.kind === 'strictOn',
    meta: { silent: true },
  });

  const hasPreviews = usePreviewsSettingCapability(agent.agentId).data === true;
  // Only while this computer allows browsers.
  const offerRefuseBrowsers = list.data?.refuseBrowsers === false;
  // With no phone on the list and browsers refused, no device reaches the computer.
  const hasPhone =
    list.data?.devices.some(
      (device) => device.platform === 'android' || device.platform === 'ios',
    ) === true;

  const browsers = useMutation({
    mutationFn: (refuse: boolean) => setRefuseBrowsers(agent.agentId, refuse),
    onSuccess: (refuse) => {
      queryClient.setQueryData<SecureDeviceList>(key, (current) =>
        current === undefined ? current : { ...current, refuseBrowsers: refuse },
      );
    },
    onSettled: async () => {
      setDialog({ kind: 'none' });
      await refresh();
    },
  });

  let body;
  if (!agent.online) {
    body = (
      <p className="page-note" role="status">
        {deviceListOffline(agent.name)}
      </p>
    );
  } else if (encryption.kind === 'loading') {
    body = (
      <p className="page-note state-loading" role="status">
        {DEVICE_LIST_COPY.loading}
      </p>
    );
  } else if (blocked || encryption.kind !== 'encrypted') {
    body = <AgentEncryptionDetails agent={agent} onApproveFromOtherDevice={approval.open} />;
  } else if (list.isError) {
    body = isOlderAgentError(list.error) ? (
      <p role="status">{DEVICE_LIST_COPY.olderAgent}</p>
    ) : (
      <div role="alert">
        <p>{deviceListLoadFailed(agent.name)}</p>
        <div className="button-row">
          <button type="button" className="button" onClick={() => void list.refetch()}>
            {ENCRYPTION_COPY.tryAgain}
          </button>
        </div>
      </div>
    );
  } else if (list.data === undefined) {
    body = (
      <p className="page-note state-loading" role="status">
        {DEVICE_LIST_COPY.loading}
      </p>
    );
  } else {
    const data = list.data;
    const removed = remove.data === undefined ? null : removeNote(remove.data);
    const allowBrowsers = browsers.isPending
      ? !(browsers.variables ?? data.refuseBrowsers)
      : !data.refuseBrowsers && !(strict.isPending && strict.variables?.refuseBrowsers === true);
    const strictOn = data.strictMode === null ? null : data.strictMode || strict.isPending;
    body = (
      <>
        <ul className="device-list secure-device-list">
          {data.devices.map((device) => {
            const own = device.deviceKey === data.thisDevice;
            return (
              <li key={device.deviceKey} className="device-card">
                <div className="device-card-head">
                  <span className="device-name">{device.name}</span>
                  {own && <span className="device-current">{DEVICE_LIST_COPY.thisDevice}</span>}
                  {!own && (
                    <button
                      type="button"
                      className="button button-danger"
                      disabled={remove.isPending}
                      onClick={() => {
                        setDialog({ kind: 'remove', device });
                      }}
                    >
                      {DEVICE_LIST_COPY.remove}
                    </button>
                  )}
                </div>
                <dl className="device-meta">
                  <div>
                    <dt>{DEVICE_LIST_COPY.platformLabel}</dt>
                    <dd>{platformLabel(device.platform)}</dd>
                  </div>
                  <div>
                    <dt>{DEVICE_LIST_COPY.addedByLabel}</dt>
                    <dd>{addedByText(device, data)}</dd>
                  </div>
                  <div>
                    <dt>{DEVICE_LIST_COPY.addedLabel}</dt>
                    <dd>{formatTime(device.addedAt)}</dd>
                  </div>
                  <div>
                    <dt>{DEVICE_LIST_COPY.lastSeenLabel}</dt>
                    <dd>{formatTime(device.lastSeenAt)}</dd>
                  </div>
                </dl>
              </li>
            );
          })}
        </ul>
        <p className="page-note">{DEVICE_LIST_COPY.browserCannotApprove}</p>
        <CheckboxField
          label={DEVICE_LIST_COPY.allowBrowsers}
          hint={
            data.strictMode === true
              ? DEVICE_LIST_COPY.allowBrowsersHint
              : DEVICE_LIST_COPY.allowBrowsersHintCompatible
          }
          checked={allowBrowsers}
          disabled={browsers.isPending}
          onChange={(allow) => {
            // This page is a browser: turning browsers off cuts it off too.
            if (!allow) {
              setDialog({ kind: 'browsersOff' });
              return;
            }
            browsers.mutate(!allow);
          }}
        />
        {/* Only for an agent that sends the mode; an older one gets no switch. */}
        {strictOn !== null && (
          <CheckboxField
            label={DEVICE_LIST_COPY.strictMode}
            hint={
              strictOn
                ? `${strictHint} ${DEVICE_LIST_COPY.strictModeOffAtComputer}`
                : DEVICE_LIST_COPY.strictModeHint
            }
            checked={strictOn}
            // No order turns it off: the agent answers 403.
            disabled={strict.isPending || strictOn}
            onChange={(on) => {
              if (on) setDialog({ kind: 'strictOn', refuseBrowsers: hasPhone });
            }}
          />
        )}
        {/* Never queued: the switch shows the agent's value again, and why. */}
        {strict.isError && (
          <p className="agent-settings-error" role="alert">
            {strictSaveFailed(strict.error, agent.name)}
          </p>
        )}
        {remove.isError && (
          <p className="agent-settings-error" role="alert">
            {DEVICE_LIST_COPY.saveFailed}
          </p>
        )}
        {removed !== null && (
          <p
            className={removed.alert ? 'agent-settings-error' : 'page-note'}
            role={removed.alert ? 'alert' : 'status'}
          >
            {removed.text}
          </p>
        )}
        {/* Never queued: the switch shows the agent's value again, and why. */}
        {browsers.isError && (
          <p className="agent-settings-error" role="alert">
            {isOlderAgentError(browsers.error)
              ? DEVICE_LIST_COPY.olderAgent
              : browsersSaveFailed(agent.name, reachedAgent(browsers.error))}
          </p>
        )}
      </>
    );
  }

  return (
    <Modal labelledBy={titleId} onClose={onClose}>
      <h2 id={titleId}>{deviceListTitle(agent.name)}</h2>
      <div className="agent-settings">{body}</div>
      <div className="button-row agent-settings-footer">
        <button type="button" className="button" onClick={onClose}>
          Close
        </button>
      </div>

      {dialog.kind === 'remove' && (
        <Modal
          role="alertdialog"
          labelledBy={`${titleId}-remove`}
          dismissible={!remove.isPending}
          initialFocus={cancelRef}
          onClose={() => {
            setDialog({ kind: 'none' });
          }}
        >
          <h2 id={`${titleId}-remove`}>{DEVICE_LIST_COPY.removeTitle}</h2>
          <p>
            {removeDeviceBody(dialog.device.name, agent.name, list.data?.strictMode === true)}
          </p>
          <div className="button-row">
            <button
              type="button"
              className="button button-danger"
              disabled={remove.isPending}
              onClick={() => {
                remove.mutate({ device: dialog.device, orderedAt: orderedAtNow() });
              }}
            >
              {DEVICE_LIST_COPY.remove}
            </button>
            <button
              type="button"
              ref={cancelRef}
              className="button"
              onClick={() => {
                setDialog({ kind: 'none' });
              }}
            >
              {ENCRYPTION_COPY.cancel}
            </button>
          </div>
        </Modal>
      )}

      {dialog.kind === 'browsersOff' && (
        <Modal
          role="alertdialog"
          labelledBy={`${titleId}-browsers`}
          dismissible={!browsers.isPending}
          initialFocus={cancelRef}
          onClose={() => {
            setDialog({ kind: 'none' });
          }}
        >
          <h2 id={`${titleId}-browsers`}>{DEVICE_LIST_COPY.browsersOffTitle}</h2>
          <p>{browsersOffBody(agent.name)}</p>
          <div className="button-row">
            <button
              type="button"
              className="button button-danger"
              disabled={browsers.isPending}
              onClick={() => {
                browsers.mutate(true);
              }}
            >
              {DEVICE_LIST_COPY.browsersOffConfirm}
            </button>
            <button
              type="button"
              ref={cancelRef}
              className="button"
              onClick={() => {
                setDialog({ kind: 'none' });
              }}
            >
              {ENCRYPTION_COPY.cancel}
            </button>
          </div>
        </Modal>
      )}

      {dialog.kind === 'strictOn' && list.data !== undefined && (
        <Modal
          role="alertdialog"
          labelledBy={`${titleId}-strict`}
          dismissible={!strict.isPending}
          initialFocus={cancelRef}
          onClose={() => {
            setDialog({ kind: 'none' });
          }}
        >
          <h2 id={`${titleId}-strict`}>{DEVICE_LIST_COPY.strictOnTitle}</h2>
          <p>{strictOnBody(agent.name)}</p>
          {hasPreviews && (
            <p>
              {previewsStrict
                ? DEVICE_LIST_COPY.strictOnPreviewsNeedConsent
                : DEVICE_LIST_COPY.strictOnPreviewsStop}
            </p>
          )}
          {accountDevices.isPending ? (
            <p className="page-note state-loading" role="status">
              {DEVICE_LIST_COPY.strictOnDevicesLoading}
            </p>
          ) : accountDevices.isError ? (
            <p className="agent-settings-error" role="alert">
              {DEVICE_LIST_COPY.strictOnDevicesFailed}
            </p>
          ) : devicesOutside(accountDevices.data, list.data).length === 0 ? (
            <p>{DEVICE_LIST_COPY.strictOnNoOthers}</p>
          ) : (
            <>
              <p>{strictOnOthersIntro(agent.name)}</p>
              <ul className="device-list">
                {countedDevices(devicesOutside(accountDevices.data, list.data)).map(({ device, count }) => (
                  <li key={device.deviceId} className="device-card">
                    <span className="device-name">{deviceName(device)}</span>{' '}
                    <span className="page-note">
                      {platformLabel(device.platform)}
                      {count > 1 ? ` · ${deviceCountNote(count)}` : ''}
                    </span>
                  </li>
                ))}
              </ul>
            </>
          )}
          <p>{DEVICE_LIST_COPY.strictModeOffAtComputer}</p>
          {offerRefuseBrowsers && !hasPhone && (
            <p className="agent-settings-error">{DEVICE_LIST_COPY.strictOnNoPhone}</p>
          )}
          {offerRefuseBrowsers && (
            <CheckboxField
              label={DEVICE_LIST_COPY.strictOnRefuseBrowsers}
              hint={DEVICE_LIST_COPY.strictOnRefuseBrowsersHint}
              checked={dialog.refuseBrowsers}
              disabled={strict.isPending}
              onChange={(refuse) => {
                setDialog({ kind: 'strictOn', refuseBrowsers: refuse });
              }}
            />
          )}
          {offerRefuseBrowsers && dialog.refuseBrowsers && (
            <p className="agent-settings-error" role="status">
              {DEVICE_LIST_COPY.strictOnBrowserLosesAccess}
            </p>
          )}
          <div className="button-row">
            <button
              type="button"
              className="button button-danger"
              disabled={strict.isPending || accountDevices.isPending}
              onClick={() => {
                strict.mutate({
                  refuseBrowsers: offerRefuseBrowsers && dialog.refuseBrowsers,
                });
              }}
            >
              {offerRefuseBrowsers && dialog.refuseBrowsers
                ? DEVICE_LIST_COPY.strictOnConfirmDisconnect
                : DEVICE_LIST_COPY.strictOnConfirm}
            </button>
            <button
              type="button"
              ref={cancelRef}
              className="button"
              onClick={() => {
                setDialog({ kind: 'none' });
              }}
            >
              {ENCRYPTION_COPY.cancel}
            </button>
          </div>
        </Modal>
      )}
      {approval.dialog}
    </Modal>
  );
}
