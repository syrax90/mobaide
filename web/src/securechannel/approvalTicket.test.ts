// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { readFixture } from '../protocol/__fixtures__/load';
import { isTicketText } from './deviceLink';
import { encodeOpenRequest } from './secureSocket';

/**
 * The web arm of `tests/protocol_fixtures/secure_channel/approval_ticket.json`
 * (PROTOCOL.md "Secure channel approval ticket"), shared with the agent's
 * Python reference, Android and iOS.
 *
 * A browser makes no ticket and opens none. It checks the form of each ticket
 * and builds the open request that carries it. `ticket_keys` belong to the
 * phones, and `agent_cases` to the agent.
 */

interface TicketFile {
  tickets: {
    name: string;
    device_id: string;
    ticket: string;
    open_request: Record<string, unknown>;
  }[];
}

const file = readFixture<TicketFile>('secure_channel/approval_ticket.json');

describe('approval ticket vectors', () => {
  it('takes the form of each ticket and builds the open request that carries it', () => {
    expect(file.tickets.length).toBeGreaterThan(0);
    for (const entry of file.tickets) {
      expect(isTicketText(entry.ticket), entry.name).toBe(true);
      const openRequest: unknown = JSON.parse(
        encodeOpenRequest({ device_id: entry.device_id, approval_ticket: entry.ticket }),
      );

      expect(openRequest, entry.name).toEqual(entry.open_request);
    }
  });
});
