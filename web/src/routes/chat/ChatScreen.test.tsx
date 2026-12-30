import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  fakeScheduler,
  recordingSocketFactory,
  settle,
  type FakeSocket,
} from '../../realtime/__testing__/fakeSocket';
import type { ChannelSend, WebSocketChannelOptions } from '../../realtime/webSocketChannel';
import { CHAT_FRAME_TYPE } from '../../chat/chatWire';
import { stubLocalStorage } from '../../test/localStorageStub';

// The chat model builds its own channel; the test hands that channel the fake
// socket and clock, as `chatModel.test.ts` does.
const seams = vi.hoisted<{
  overrides: Partial<Pick<WebSocketChannelOptions, 'socketFactory' | 'scheduler' | 'random'>>;
}>(() => ({ overrides: {} }));

vi.mock('../../auth/agentTokens', () => ({
  ensureAgentToken: () => Promise.resolve('agent-jwt'),
  clearAgentToken: () => undefined,
}));
vi.mock('../../realtime/channels', async (importOriginal) => {
  const real = await importOriginal<typeof import('../../realtime/channels')>();
  class ChatSessionChannel extends real.ChatSessionChannel {
    constructor(agentId: string, sessionId: string, onOpen: (send: ChannelSend) => void) {
      super(agentId, sessionId, onOpen, seams.overrides);
    }
  }
  return { ...real, ChatSessionChannel };
});
// Voice is not under test: a hidden mic keeps its queries off the wire.
vi.mock('../../voice/useComposerVoice', () => ({
  useComposerVoice: () => ({ micMode: 'hidden', dialogOpen: false }),
}));
vi.mock('../terminal/voice/ComposerVoiceDialogs', () => ({
  ComposerVoiceDialogs: () => null,
}));

// Before any persisted store is imported.
stubLocalStorage();

const { useChatStore } = await import('../../chat/chatStore');
const { ChatScreen } = await import('./ChatScreen');

const SUGGESTED = 'Continue where you left off';

afterEach(() => {
  cleanup();
  for (const model of Object.values(useChatStore.getState().models)) model.dispose();
});

async function deliver(socket: FakeSocket, frame: Record<string, unknown>): Promise<void> {
  await act(async () => {
    const json = new TextEncoder().encode(JSON.stringify(frame));
    socket.deliver(Uint8Array.from([CHAT_FRAME_TYPE.frame, ...json]).buffer);
    await settle();
  });
}

function snapshot(epoch: string, state: Record<string, unknown>, items: unknown[] = []): Record<string, unknown> {
  return { t: 'snapshot', epoch, seq: 1, truncated: false, state, items };
}

/** The chat screen on a live socket whose snapshot carries this state and these items. */
async function openChat(state: Record<string, unknown>, items: unknown[] = []): Promise<FakeSocket> {
  const { sockets, socketFactory } = recordingSocketFactory();
  seams.overrides = { socketFactory, scheduler: fakeScheduler().scheduler, random: () => 1 };
  const offline = () => Promise.reject(new Error('no network in this test'));
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false, queryFn: offline } } })}
    >
      <MemoryRouter initialEntries={['/agents/a1/sessions/s1']}>
        <Routes>
          <Route path="/agents/:agentId/sessions/:sessionId" element={<ChatScreen />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  await act(settle);
  const socket = sockets[0];
  if (socket === undefined) throw new Error('no socket was opened');
  act(() => {
    socket.accept();
  });
  await deliver(socket, snapshot('e1', state, items));
  return socket;
}

interface SentCommand {
  id: string;
  op: string;
  queue_id?: string;
}

function commands(socket: FakeSocket, op: string): SentCommand[] {
  return socket.sent
    .filter(
      (frame): frame is Uint8Array =>
        frame instanceof Uint8Array && frame[0] === CHAT_FRAME_TYPE.command,
    )
    .map((frame) => JSON.parse(new TextDecoder().decode(frame.subarray(1))) as SentCommand)
    .filter((command) => command.op === op);
}

/** Clicks the button and answers the one command it sends. */
async function clickAndAnswer(socket: FakeSocket, button: string, op: string, data: unknown): Promise<void> {
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: button }));
    await settle();
  });
  const command = commands(socket, op).at(-1);
  if (command === undefined) throw new Error(`${button} sent no ${op}`);
  await deliver(socket, { t: 'result', id: command.id, ok: true, data });
}

const READY_WITH_QUEUE = {
  status: 'ready',
  queue: [{ id: 'q:1', text: 'Then run the tests', images: 0 }],
  prompt_suggestions: [{ text: SUGGESTED }],
};

describe('ChatScreen with queued messages in a ready chat', () => {
  // A restart of the agent cut the turn: the queue waits for the user, who can
  // continue the turn first or let the queued message go.
  it('offers the suggestion and Send now while the queue is held', async () => {
    const socket = await openChat({ ...READY_WITH_QUEUE, queue_held: true });

    expect(screen.getByRole('button', { name: new RegExp(SUGGESTED) })).toBeInTheDocument();
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Send now' }));
      await settle();
    });

    expect(commands(socket, 'steer').map((command) => command.queue_id)).toEqual(['q:1']);
  });

  it('offers neither while the queue is about to go out by itself', async () => {
    await openChat(READY_WITH_QUEUE);

    expect(screen.getByText('Then run the tests')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: new RegExp(SUGGESTED) })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Send now' })).toBeNull();
  });
});

describe('ChatScreen with a card whose tap was queued', () => {
  const CARD_CALL = {
    id: 'toolu_1',
    type: 'tool',
    title: 'Pick a planet',
    kind: 'other',
    status: 'completed',
    content: [{ type: 'text', text: 'Pick a planet.' }],
    card: {
      version: '1.0',
      catalogId: 'mobaide.com:cards.v1',
      title: 'Pick a planet',
      components: [{ id: 'root', component: 'Button', label: 'Go' }],
      dataModel: {},
    },
  };
  const queue = (text: string) => ({ status: 'running', queue: [{ id: 'q:1', text, images: 0 }] });

  // A restarted agent counts its queue ids from the start, and the reopened
  // chat keeps its card: the id of the tap can come back for another message.
  it.each([
    ['takes taps again once that message is removed', 'e1', true],
    ['stays off when a restarted agent gave the id to another message', 'e2', false],
  ])('%s', async (_name, epoch, usable) => {
    const socket = await openChat({ status: 'running' }, [CARD_CALL]);
    await clickAndAnswer(socket, 'Go', 'prompt', { queued: true, queue_id: 'q:1' });
    expect(screen.getByRole('button', { name: 'Go' })).toBeDisabled();

    await deliver(socket, { ...snapshot(epoch, queue('Go'), [CARD_CALL]), seq: 2 });
    await clickAndAnswer(socket, 'Remove from queue', 'dequeue', { removed: true });

    const go = screen.getByRole<HTMLButtonElement>('button', { name: 'Go' });
    expect(!go.disabled).toBe(usable);
  });
});
