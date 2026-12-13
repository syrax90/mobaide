import { useEffect, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link } from 'react-router';
import {
  listDevices,
  platformLabel,
  revokeDevice,
  type Device,
} from '../../api/deviceRepository';
import { listAgents, type Agent } from '../../api/agentRepository';
import { getDeviceId } from '../../auth/deviceIdentity';
import { ErrorState } from '../../components/ErrorState';
import { Modal } from '../../components/Modal';
import { queryKeys } from '../../lib/queryKeys';
import {
  accountPinnedAgentIds,
  orderAccountDeviceRemoval,
  orderedAtNow,
  removedEverywhere,
  type AccountRemoveOutcome,
  type ComputerRemoval,
} from '../../securechannel/deviceManagement';
import {
  ACCOUNT_DEVICES_COPY,
  DEVICE_LIST_COPY,
  REMOVE_COPY,
} from '../../securechannel/encryptionCopy';
import { supportsSecureChannel } from '../../securechannel/encryptionState';
import { useToastStore } from '../../stores/toastStore';
import { RequestApprovalDialog } from '../pair/RequestApproval';
import { shortDateTime, WaitingOrders } from './WaitingOrders';

function relayDateTime(iso: string): string {
  const time = Date.parse(iso);
  return Number.isNaN(time) ? iso : shortDateTime(time);
}

function removalText(outcome: AccountRemoveOutcome): string {
  switch (outcome.kind) {
    case 'notPinned':
      return REMOVE_COPY.notPinned;
    case 'sent':
      return REMOVE_COPY.sent;
    case 'queued':
      return REMOVE_COPY.queued;
    case 'notSaved':
      return REMOVE_COPY.notSaved;
    case 'refused':
      return outcome.olderAgent ? REMOVE_COPY.olderAgent : REMOVE_COPY.refused;
  }
}

// `supportsDeviceOrders` is missing when the agent list could not be read.
type RemovalComputer = Pick<Agent, 'agentId' | 'name' | 'online'> &
  Partial<Pick<Agent, 'supportsDeviceOrders'>> & {
    /** The computer can use the secure channel: without a pinned key here, it gets no order. */
    canSecure?: boolean;
  };

/**
 * The remove orders of an account device removal: sending, one result for
 * each computer, or failed (no order could be sent or saved).
 */
type Removal =
  | { kind: 'sending' }
  | { kind: 'done'; results: ComputerRemoval<RemovalComputer>[] }
  | { kind: 'failed' };

export function Devices() {
  const queryClient = useQueryClient();
  const currentDeviceId = getDeviceId();
  const [target, setTarget] = useState<Device | null>(null);
  const [approval, setApproval] = useState(false);
  const [removal, setRemoval] = useState<Removal | null>(null);
  const revokeCancelRef = useRef<HTMLButtonElement>(null);
  const removalRef = useRef<HTMLElement>(null);
  const removalTitleRef = useRef<HTMLHeadingElement>(null);
  const removalKind = removal?.kind;

  // The removal result shows above the list, maybe out of view of the row
  // that was revoked: bring it into view and move focus to its title.
  useEffect(() => {
    if (removalKind === undefined) return;
    removalRef.current?.scrollIntoView({ block: 'start' });
    removalTitleRef.current?.focus({ preventScroll: true });
  }, [removalKind]);

  const devices = useQuery({
    queryKey: queryKeys.devices(),
    queryFn: listDevices,
  });

  // Each encrypted computer gets a remove order, now or from the queue. Without
  // the agent list, every pinned computer gets one in the queue, named by its ID.
  const removeFromComputers = async (
    deviceId: string,
    orderedAt: number,
    deviceName: string | null,
  ): Promise<Removal | null> => {
    let computers: readonly RemovalComputer[];
    try {
      const agents = await queryClient.fetchQuery({
        queryKey: queryKeys.agents(),
        queryFn: listAgents,
        staleTime: 0,
      });
      computers = agents.map((agent) => ({
        ...agent,
        canSecure: supportsSecureChannel(agent.agentProtocolVersion),
      }));
    } catch {
      const pinned = await accountPinnedAgentIds();
      if (pinned === null) return { kind: 'failed' };
      computers = pinned.map((agentId) => ({ agentId, name: agentId, online: false }));
    }
    try {
      const results = await orderAccountDeviceRemoval(
        deviceId,
        currentDeviceId,
        computers,
        orderedAt,
        deviceName,
      );
      return results.length === 0 ? null : { kind: 'done', results };
    } catch {
      return { kind: 'failed' };
    }
  };

  const revoke = useMutation({
    mutationFn: ({ deviceId }: { deviceId: string; orderedAt: number; deviceName: string | null }) =>
      revokeDevice(deviceId),
    // Refetch rather than removing the row locally: revoking is idempotent
    // server-side (a second attempt 404s), so the list is the only honest
    // source of what is still active.
    onSuccess: async (_result, { deviceId, orderedAt, deviceName }) => {
      setTarget(null);
      // The encrypted computers keep their own device lists: each gets a
      // remove order, from the queue when it is offline, and shows its result.
      if (deviceId !== currentDeviceId) {
        setRemoval({ kind: 'sending' });
        void removeFromComputers(deviceId, orderedAt, deviceName).then(setRemoval, () => {
          setRemoval({ kind: 'failed' });
        });
      }
      await queryClient.invalidateQueries({ queryKey: queryKeys.devices() });
    },
    onError: () => {
      setTarget(null);
      useToastStore.getState().show('Failed to revoke device', 'error');
    },
  });

  return (
    <section className="page">
      <header className="page-header">
        <h1>My devices</h1>
        <Link to="/account">Back to account</Link>
      </header>

      <p className="page-note">
        Revoking a device signs out every agent paired with it — that device
        stops working right away, while your other devices stay signed in.
      </p>

      <section className="account-approval" aria-labelledby="account-approval-title">
        <h2 id="account-approval-title">{ACCOUNT_DEVICES_COPY.title}</h2>
        <p className="page-note">{ACCOUNT_DEVICES_COPY.body}</p>
        <p className="page-note">{DEVICE_LIST_COPY.browserCannotApprove}</p>
        <div className="button-row">
          <button
            type="button"
            className="button"
            onClick={() => {
              setApproval(true);
            }}
          >
            {ACCOUNT_DEVICES_COPY.approveThis}
          </button>
        </div>
      </section>

      {approval && (
        <RequestApprovalDialog
          onClose={() => {
            setApproval(false);
          }}
        />
      )}

      {removal !== null && (
        <section
          ref={removalRef}
          className="account-approval"
          aria-labelledby="account-removal-title"
        >
          <h2 id="account-removal-title" ref={removalTitleRef} tabIndex={-1}>
            {removal.kind === 'sending'
              ? REMOVE_COPY.sendingTitle
              : removal.kind === 'done' && removedEverywhere(removal.results)
                ? REMOVE_COPY.resultTitleAll
                : REMOVE_COPY.resultTitleNotAll}
          </h2>
          {removal.kind === 'sending' ? (
            <p className="page-note" role="status" aria-live="polite">
              {REMOVE_COPY.sending}
            </p>
          ) : (
            <>
              {removal.kind === 'failed' ? (
                <p className="approval-result-refused" role="status">
                  {REMOVE_COPY.failed}
                </p>
              ) : (
                <ul className="approval-results" role="status">
                  {removal.results.map(({ computer, outcome }) => (
                    <li key={computer.agentId}>
                      <span className="approval-result-name">{computer.name}</span>
                      <span
                        className={
                          outcome.kind === 'sent'
                            ? 'approval-result-ok'
                            : outcome.kind === 'queued'
                              ? 'approval-result-waiting'
                              : 'approval-result-refused'
                        }
                      >
                        {removalText(outcome)}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
              <div className="button-row">
                <button
                  type="button"
                  className="button"
                  onClick={() => {
                    setRemoval(null);
                  }}
                >
                  {REMOVE_COPY.done}
                </button>
              </div>
            </>
          )}
        </section>
      )}

      <WaitingOrders />

      {devices.isPending && <p className="page-note state-loading">Loading devices…</p>}
      {devices.isError && (
        <ErrorState
          message="Failed to load devices."
          onRetry={() => void devices.refetch()}
        />
      )}

      {devices.data?.length === 0 && (
        <p className="empty-state">
          No devices yet. Pair an agent to register this device.
        </p>
      )}

      <ul className="device-list">
        {devices.data?.map((device) => (
          <li key={device.deviceId} className="device-card">
            <div className="device-card-head">
              <span className="device-name">{device.name ?? 'Unnamed device'}</span>
              {device.deviceId === currentDeviceId && (
                <span className="device-current">This device</span>
              )}
              <button
                type="button"
                className="button button-danger"
                onClick={() => {
                  setTarget(device);
                }}
              >
                Revoke
              </button>
            </div>
            <dl className="device-meta">
              <div>
                <dt>Platform</dt>
                <dd>{platformLabel(device.platform)}</dd>
              </div>
              <div>
                <dt>Device id</dt>
                <dd className="device-id">{device.deviceId}</dd>
              </div>
              <div>
                <dt>Added</dt>
                <dd>{relayDateTime(device.createdAt)}</dd>
              </div>
              <div>
                <dt>Last seen</dt>
                <dd>{device.lastSeenAt === null ? '—' : relayDateTime(device.lastSeenAt)}</dd>
              </div>
            </dl>
          </li>
        ))}
      </ul>

      {target !== null && (
        <Modal
          role="alertdialog"
          labelledBy="revoke-title"
          dismissible={!revoke.isPending}
          initialFocus={revokeCancelRef}
          onClose={() => {
            setTarget(null);
          }}
        >
          <h2 id="revoke-title">Revoke device?</h2>
          <p>
            {target.deviceId === currentDeviceId
              ? 'Revoking this device signs you out right away. You can sign back in afterwards.'
              : `${target.name ?? target.deviceId} will be signed out right away.`}{' '}
            Every agent paired with it is signed out too.
          </p>
          <div className="button-row">
            <button
              type="button"
              className="button button-danger"
              disabled={revoke.isPending}
              onClick={() => {
                revoke.mutate({
                  deviceId: target.deviceId,
                  orderedAt: orderedAtNow(),
                  deviceName: target.name,
                });
              }}
            >
              Revoke
            </button>
            <button
              type="button"
              ref={revokeCancelRef}
              className="button"
              onClick={() => {
                setTarget(null);
              }}
            >
              Cancel
            </button>
          </div>
        </Modal>
      )}
    </section>
  );
}
