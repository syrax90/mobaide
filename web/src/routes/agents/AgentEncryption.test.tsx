import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Agent } from '../../api/agentRepository';
import { queryKeys } from '../../lib/queryKeys';
import { useSecureChannelStore } from '../../securechannel/runtime';
import {
  AgentBlockNotice,
  AgentEncryptionRows,
  AgentSecurityNotice,
  useAgentBlock,
} from './AgentEncryption';

const computer = (over: Partial<Agent> = {}): Agent => ({
  agentId: 'a1',
  name: 'laptop',
  online: true,
  createdAt: '2026-12-01T10:00:00Z',
  lastSeenAt: null,
  agentVersion: null,
  agentProtocolVersion: 9,
  supportsDeviceOrders: true,
  strictMode: false,
  ...over,
});

const onApprove = vi.fn();

/** The notice of a screen that knows only the agent ID, as chat, terminal, git and Auto Scan do. */
function BlockOnScreen() {
  const block = useAgentBlock('a1');
  return block === null ? (
    <p>content</p>
  ) : (
    <AgentBlockNotice block={block} onApproveFromOtherDevice={onApprove} />
  );
}

function renderNotices(agent: Agent) {
  const client = new QueryClient();
  client.setQueryData(queryKeys.agents(), [agent]);
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <div data-testid="above-list">
          <AgentSecurityNotice agent={agent} />
        </div>
        <div data-testid="on-screen">
          <BlockOnScreen />
        </div>
        <dl data-testid="on-card">
          <AgentEncryptionRows agent={agent} onApproveFromOtherDevice={onApprove} />
        </dl>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  useSecureChannelStore.setState({ keys: 'ready' });
});

afterEach(() => {
  cleanup();
  onApprove.mockReset();
  useSecureChannelStore.setState(useSecureChannelStore.getInitialState(), true);
});

describe('the notice of a computer that this browser is not enrolled with', () => {
  it.each([
    ['an online computer', computer()],
    ['an offline computer', computer({ online: false })],
    ['a computer of an unknown version', computer({ agentProtocolVersion: null })],
  ])('gives the same two ways in for %s, the approval first', (_case, agent) => {
    renderNotices(agent);

    for (const place of ['above-list', 'on-screen']) {
      const notice = within(screen.getByTestId(place)).getByRole('alert');
      expect(notice).toHaveTextContent('This computer accepts only encrypted devices.');
      expect(within(notice).getAllByRole('listitem').map((way) => way.textContent)).toEqual([
        'Approve this browser from a phone that this computer already accepts.',
        'Or run on the computer (on Windows, as administrator): mobaide-agent devices add. Then paste the code line under Secure this computer, or open its link.',
      ]);
      // Set apart, so the user sees exactly what to type at the computer.
      for (const command of ['mobaide-agent devices add', 'mobaide-agent devices browsers allow']) {
        expect(within(notice).getByText(command, { selector: 'code' })).toBeInTheDocument();
      }
      const approve = within(notice).getByRole('button', { name: 'Approve from another device' });
      const secure = within(notice).getByRole('link', { name: 'Secure this computer' });
      expect(secure).toHaveAttribute('href', '/pair?secure');
      expect(approve.compareDocumentPosition(secure)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    }
  });

  it('offers both ways on the agent card too, and the approval opens outside of it', () => {
    renderNotices(computer({ online: false }));

    const card = within(screen.getByTestId('on-card'));
    expect(card.getByText('This computer accepts only encrypted devices.')).toBeInTheDocument();
    expect(card.getByRole('link', { name: 'Secure this computer' })).toHaveAttribute(
      'href',
      '/pair?secure',
    );
    fireEvent.click(card.getByRole('button', { name: 'Approve from another device' }));
    expect(onApprove).toHaveBeenCalledOnce();
  });

  it('goes away once the computer accepts this browser', () => {
    renderNotices(computer());

    act(() => {
      useSecureChannelStore.setState({ pinned: new Map([['a1', 'aaaa bbbb']]) });
    });

    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.getByText('content')).toBeInTheDocument();
  });

  it('asks for an update, and offers no way in, only for a version that is known to be too old', () => {
    renderNotices(computer({ agentProtocolVersion: 7 }));

    for (const place of ['above-list', 'on-screen', 'on-card']) {
      const notice = screen.getByTestId(place);
      expect(notice).toHaveTextContent('Update Mobaide on this computer.');
      expect(within(notice).queryByRole('button')).toBeNull();
      expect(within(notice).queryByRole('link')).toBeNull();
    }
  });
});
