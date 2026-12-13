import { useId } from 'react';
import { useQuery } from '@tanstack/react-query';
import { listAgents } from '../../api/agentRepository';
import { queryKeys, wsBackedQueryOptions } from '../../lib/queryKeys';
import {
  WAITING_ORDERS_COPY,
  waitingApproveTitle,
  waitingRemoveTitle,
  waitingSinceLine,
} from '../../securechannel/encryptionCopy';
import { ORDER_PATHS, type QueuedOrder } from '../../securechannel/orderQueue';
import { useQueuedOrders } from '../../securechannel/orders';

function orderTitle(order: QueuedOrder): string | null {
  const name = order.device_name ?? WAITING_ORDERS_COPY.unnamedDevice;
  switch (order.path) {
    case ORDER_PATHS.remove:
      return waitingRemoveTitle(name);
    case ORDER_PATHS.add:
      return waitingApproveTitle(name);
    default:
      return null;
  }
}

export function shortDateTime(time: number): string {
  return new Date(time).toLocaleString(undefined, { dateStyle: 'short', timeStyle: 'short' });
}

function sinceText(createdAt: number): string {
  return waitingSinceLine(shortDateTime(createdAt));
}

/**
 * The orders that wait in the queue of this browser for their computers
 * (PROTOCOL.md "Secure channel order queue", Waiting orders), in queue order.
 * Shown only while the queue of the account has entries; a row leaves when
 * its entry leaves the queue.
 */
export function WaitingOrders() {
  const titleId = useId();
  const orders = useQueuedOrders();
  const rows = orders.flatMap((order) => {
    const title = orderTitle(order);
    return title === null ? [] : [{ order, title }];
  });
  const agents = useQuery({
    queryKey: queryKeys.agents(),
    queryFn: listAgents,
    ...wsBackedQueryOptions,
    enabled: rows.length > 0,
  });
  if (rows.length === 0) return null;
  const names = new Map(agents.data?.map((agent) => [agent.agentId, agent.name]));
  return (
    <section className="account-approval" aria-labelledby={titleId}>
      <h2 id={titleId}>{WAITING_ORDERS_COPY.title}</h2>
      <ul className="approval-results">
        {rows.map(({ order, title }) => (
          <li key={order.request_id}>
            <span className="approval-result-name">{title}</span>
            <span>{names.get(order.agent_id) ?? WAITING_ORDERS_COPY.unknownComputer}</span>
            <span className="approval-result-waiting">{sinceText(order.created_at)}</span>
          </li>
        ))}
      </ul>
      <p className="page-note">{WAITING_ORDERS_COPY.note}</p>
    </section>
  );
}
