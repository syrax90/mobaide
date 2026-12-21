/// <reference types="node" />
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { decodeCard } from '../../../chat/cards/cardModel';
import type { ChatResult } from '../../../chat/chatModel';
import { CHAT_FRAME_TYPE, decodeChatInbound, type ToolItem } from '../../../chat/chatWire';
import { useToastStore } from '../../../stores/toastStore';
import { recordingClipboard } from '../../../test/clipboardStub';
import { ChatItemView } from '../ChatItems';

interface ServerCase {
  name: string;
  frame: unknown;
}

// Not `readFixture`: under jsdom its `new URL` is jsdom's, which `fileURLToPath` refuses.
const FRAMES_PATH = join(
  dirname(fileURLToPath(import.meta.url)),
  '../../../../../tests/protocol_fixtures/frames/chat_frames.json',
);
const frames = JSON.parse(readFileSync(FRAMES_PATH, 'utf8')) as { server: ServerCase[] };

/** The tool item of a golden frame, decoded as the chat socket decodes it. */
function fixtureTool(name: string): ToolItem {
  const entry = frames.server.find((candidate) => candidate.name === name);
  const json = new TextEncoder().encode(JSON.stringify(entry?.frame));
  const bytes = new Uint8Array(json.length + 1);
  bytes[0] = CHAT_FRAME_TYPE.frame;
  bytes.set(json, 1);
  const inbound = decodeChatInbound(bytes);
  const event =
    inbound?.kind === 'frame' && inbound.frame.t === 'events'
      ? inbound.frame.events.find((candidate) => candidate.type === 'item')
      : undefined;
  const item = event?.type === 'item' ? event.item : null;
  if (item?.type !== 'tool') throw new Error(`${name} has no tool item`);
  return item;
}

function cardTool(components: unknown[], text = 'The card as text.', dataModel: unknown = {}): ToolItem {
  const card = decodeCard({
    version: '1.0',
    catalogId: 'mobaide.com:cards.v1',
    title: 'Run the tests',
    components,
    dataModel,
  });
  if (card === undefined) throw new Error('the card did not decode');
  return {
    id: 'toolu_9',
    type: 'tool',
    title: 'Run the tests',
    kind: 'other',
    status: 'completed',
    subtitle: null,
    locations: [],
    content: [{ type: 'text', text, truncated: false }],
    input: null,
    card,
  };
}

/** The send callback of the card rows; each message is answered when the test says so. */
class FakeSend {
  readonly sent: string[] = [];
  private answers: ((result: ChatResult) => void)[] = [];

  readonly send = (text: string): Promise<ChatResult> => {
    this.sent.push(text);
    return new Promise((resolve) => this.answers.push(resolve));
  };

  async answer(result: ChatResult): Promise<void> {
    const next = this.answers.shift();
    if (next === undefined) throw new Error('no message waits for an answer');
    await act(async () => {
      next(result);
      await Promise.resolve();
    });
  }
}

function renderItem(item: ToolItem, onCardSend?: (text: string) => Promise<ChatResult>): void {
  render(
    <ChatItemView
      item={item}
      streaming={false}
      waiting={false}
      canRestart={false}
      restarting={false}
      onRestart={() => undefined}
      onCardSend={onCardSend}
    />,
  );
}

beforeEach(() => {
  useToastStore.setState({ toasts: [] });
});

afterEach(() => {
  cleanup();
});

describe('RichCardView — blocks', () => {
  it('draws every block of the golden card in a group named by its title', () => {
    renderItem(fixtureTool('events_card'), new FakeSend().send);

    const card = within(screen.getByRole('group', { name: 'Release check' }));
    expect(card.getByRole('heading', { level: 3, name: 'Release check' })).toBeInTheDocument();
    expect(card.getByText('green').tagName).toBe('STRONG');
    expect(card.getByText('128')).toBeInTheDocument();
    expect(card.getByText('Passed')).toBeInTheDocument();
    expect(card.getByText('Failed')).toBeInTheDocument();
    expect(card.getByRole('img', { name: 'Warning' })).toBeInTheDocument();
    expect(card.getByText('Docs out of date')).toBeInTheDocument();
    expect(card.getByRole('separator')).toBeInTheDocument();
    const fails = card.getByRole('list');
    expect(within(fails).getAllByRole('listitem').map((row) => row.textContent)).toEqual([
      'test_login fails on Windows',
      'test_upload times out',
    ]);
    const next = within(card.getByRole('radiogroup', { name: 'Next step' }));
    expect(next.getByRole('radio', { name: 'Fix the failures' })).toBeChecked();
    expect(next.getByRole('radio', { name: 'Ship anyway' })).not.toBeChecked();
    expect(card.getByRole('checkbox', { name: 'Tell the team' })).toBeChecked();
    expect(card.getByRole('textbox', { name: 'Note' })).toHaveValue('');
    expect(card.getByRole('button', { name: 'Continue' })).toBeEnabled();
  });

  it('draws headings below the chat’s own and a multiple choice as a group of checkboxes', () => {
    renderItem(
      cardTool(
        [
          { id: 'root', component: 'Column', children: ['one', 'two', 'three', 'tests', 'run'] },
          { id: 'one', component: 'Heading', text: 'One', level: 1 },
          { id: 'two', component: 'Heading', text: 'Two', level: 2 },
          { id: 'three', component: 'Heading', text: 'Three', level: 3 },
          {
            id: 'tests',
            component: 'ChoicePicker',
            label: 'Tests to run',
            variant: 'multipleSelection',
            options: [
              { label: 'Unit', value: 'unit' },
              { label: 'Integration', value: 'integration' },
            ],
            value: { '@path': '/tests' },
          },
          { id: 'run', component: 'Button', label: 'Run' },
        ],
        'Pick the tests.',
        { tests: ['unit'] },
      ),
      new FakeSend().send,
    );

    expect(screen.getByRole('heading', { level: 3, name: 'One' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 4, name: 'Two' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 5, name: 'Three' })).toBeInTheDocument();
    expect(screen.queryByRole('radiogroup')).not.toBeInTheDocument();
    const tests = within(screen.getByRole('group', { name: 'Tests to run' }));
    expect(tests.getByRole('checkbox', { name: 'Unit' })).toBeChecked();
    expect(tests.getByRole('checkbox', { name: 'Integration' })).not.toBeChecked();
  });

  it('gives screen readers the @accessibility label in place of the visible text', () => {
    renderItem(
      cardTool([
        { id: 'root', component: 'Column', children: ['docs', 'go'] },
        {
          id: 'docs',
          component: 'Tag',
          text: 'Docs out of date',
          tone: 'warn',
          '@accessibility': { label: 'The documentation is out of date' },
        },
        {
          id: 'go',
          component: 'Button',
          label: 'Go',
          '@accessibility': { label: 'Continue the release', description: 'Sends your choices' },
        },
      ]),
      new FakeSend().send,
    );

    expect(screen.getByText('Docs out of date')).toHaveAttribute('aria-hidden', 'true');
    expect(screen.getByText('The documentation is out of date')).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Continue the release', description: 'Sends your choices' }),
    ).toBeInTheDocument();
  });

  it('ties each @accessibility description to its block, and gives a decorative icon none', () => {
    renderItem(
      cardTool([
        { id: 'root', component: 'Column', children: ['head', 'fails', 'warn', 'plain'] },
        {
          id: 'head',
          component: 'Heading',
          text: 'Release check',
          level: 1,
          '@accessibility': { description: 'Results of the last build' },
        },
        {
          id: 'fails',
          component: 'List',
          children: ['login', 'upload'],
          '@accessibility': { label: 'Failing tests', description: 'Two tests fail' },
        },
        { id: 'login', component: 'Text', text: 'test_login' },
        { id: 'upload', component: 'Text', text: 'test_upload' },
        {
          id: 'warn',
          component: 'Icon',
          name: 'warning',
          '@accessibility': { label: 'Warning', description: 'Needs a look' },
        },
        { id: 'plain', component: 'Icon', name: 'info', '@accessibility': { description: 'Just decoration' } },
      ]),
      new FakeSend().send,
    );

    expect(
      screen.getByRole('heading', { level: 3, name: 'Release check', description: 'Results of the last build' }),
    ).toBeInTheDocument();
    const fails = screen.getByRole('list', { name: 'Failing tests', description: 'Two tests fail' });
    expect(within(fails).getAllByRole('listitem')).toHaveLength(2);
    expect(within(fails).queryByText('Two tests fail')).not.toBeInTheDocument();
    // An icon is static: its description is hidden text after it, as for Text, Stat and Tag.
    expect(screen.getByRole('img', { name: 'Warning' }).nextElementSibling).toHaveTextContent('Needs a look');
    expect(screen.queryByText('Just decoration')).not.toBeInTheDocument();
  });

  it('names an input by its @accessibility label from a card with keys it does not know', () => {
    renderItem(fixtureTool('events_card_unknown_fields'), new FakeSend().send);

    expect(screen.getByRole('checkbox', { name: 'Show the moons' })).toBeChecked();
    expect(screen.getByRole('radiogroup', { name: 'Planet' })).toBeInTheDocument();
  });

  it('draws links and images in card text as plain text, in the card and its text version', () => {
    renderItem(
      cardTool(
        [{ id: 'root', component: 'Text', text: 'Read [the docs](https://example.com/docs) ![map](https://example.com/map.png)' }],
        'Read [the docs](https://example.com/docs).',
      ),
      new FakeSend().send,
    );

    expect(screen.getByText('the docs').tagName).toBe('SPAN');
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
    expect(screen.queryByRole('img')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Show as text' }));
    expect(screen.getByText('the docs').tagName).toBe('SPAN');
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
  });

  it('draws nothing for an icon name it has no glyph for, and never reads svgPath', () => {
    renderItem(
      cardTool([
        { id: 'root', component: 'Row', children: ['rocket', 'proto', 'star'] },
        { id: 'rocket', component: 'Icon', name: 'rocket', svgPath: 'M0 0L10 10', '@accessibility': { label: 'Rocket' } },
        { id: 'proto', component: 'Icon', name: 'constructor', '@accessibility': { label: 'Constructor' } },
        { id: 'star', component: 'Icon', name: 'star', '@accessibility': { label: 'Star' } },
      ]),
      new FakeSend().send,
    );

    expect(screen.getAllByRole('img').map((icon) => icon.getAttribute('aria-label'))).toEqual(['Star']);
    expect(document.querySelector('[d="M0 0L10 10"]')).toBeNull();
  });

  it('shows a call with no card as the tool row', () => {
    renderItem(fixtureTool('events_card_failed'), new FakeSend().send);

    expect(screen.getByText('Office map')).toBeInTheDocument();
    expect(screen.queryByRole('group', { name: 'Office map' })).not.toBeInTheDocument();
  });
});

describe('RichCardView — taps', () => {
  it('sends the label and the values once, turns the card off, and on again after a refusal', async () => {
    const fake = new FakeSend();
    renderItem(fixtureTool('events_card'), fake.send);
    const go = screen.getByRole('button', { name: 'Continue' });
    const ship = screen.getByRole('radio', { name: 'Ship anyway' });

    fireEvent.click(ship);
    fireEvent.click(screen.getByRole('checkbox', { name: 'Tell the team' }));
    fireEvent.change(screen.getByRole('textbox', { name: 'Note' }), { target: { value: '  Ship it now  ' } });
    fireEvent.click(go);
    fireEvent.click(go);

    expect(fake.sent).toEqual(['Continue\nNext step: Ship anyway\nTell the team: No\nNote: Ship it now']);
    expect(go).toBeDisabled();
    expect(ship).toBeDisabled();
    expect(screen.getByRole('checkbox', { name: 'Tell the team' })).toBeDisabled();
    expect(screen.getByRole('textbox', { name: 'Note' })).toBeDisabled();

    await fake.answer({ ok: false, error: 'The agent is not running', lost: false });

    expect(go).toBeEnabled();
    expect(ship).toBeChecked();

    fireEvent.click(go);
    await fake.answer({ ok: false, error: 'The connection closed', lost: true });

    expect(go).toBeEnabled();
    expect(useToastStore.getState().toasts.map((toast) => [toast.kind, toast.message])).toEqual([
      ['error', 'Could not send: The agent is not running'],
      ['error', 'The connection dropped. Check that the message was sent.'],
    ]);

    fireEvent.click(go);
    await fake.answer({ ok: true, data: { queued: true, queue_id: 'q:1' } });

    expect(fake.sent).toHaveLength(3);
    expect(go).toBeDisabled();
  });

  it('keeps the buttons off without a way to send', () => {
    renderItem(fixtureTool('events_card'));

    expect(screen.getByRole('button', { name: 'Continue' })).toBeDisabled();
  });
});

describe('RichCardView — a queued tap', () => {
  function renderQueued(fake: FakeSend, removed: ReadonlySet<string>) {
    const item = fixtureTool('events_card');
    const view = (set: ReadonlySet<string>) => (
      <ChatItemView
        item={item}
        streaming={false}
        waiting={false}
        canRestart={false}
        restarting={false}
        onRestart={() => undefined}
        onCardSend={fake.send}
        removedFromQueue={set}
      />
    );
    const { rerender } = render(view(removed));
    return (set: ReadonlySet<string>) => {
      rerender(view(set));
    };
  }

  it('takes taps again once the user removes its own queued message, until the next tap', async () => {
    const fake = new FakeSend();
    const setRemoved = renderQueued(fake, new Set());
    const go = screen.getByRole('button', { name: 'Continue' });

    fireEvent.click(go);
    await fake.answer({ ok: true, data: { queued: true, queue_id: 'q:7' } });
    expect(go).toBeDisabled();

    setRemoved(new Set(['q:6']));
    expect(go).toBeDisabled();

    setRemoved(new Set(['q:6', 'q:7']));
    expect(go).toBeEnabled();
    expect(screen.getByRole('radio', { name: 'Fix the failures' })).toBeEnabled();

    fireEvent.click(go);
    expect(fake.sent).toHaveLength(2);
    expect(go).toBeDisabled();
    await fake.answer({ ok: true, data: { queued: true, queue_id: 'q:8' } });
    expect(go).toBeDisabled();
  });

  it.each<[string, unknown]>([
    ['sent at once', { queued: false }],
    ['an answer with no usable queue id', { queued: true, queue_id: 7 }],
  ])('stays off for a tap that was %s', async (_name, data) => {
    const fake = new FakeSend();
    const setRemoved = renderQueued(fake, new Set());
    const go = screen.getByRole('button', { name: 'Continue' });

    fireEvent.click(go);
    await fake.answer({ ok: true, data });
    setRemoved(new Set(['q:7', '7']));

    expect(go).toBeDisabled();
  });
});

describe('RichCardView — Show as text', () => {
  const writes = recordingClipboard();

  it('switches to the text version, copies it and switches back', async () => {
    renderItem(fixtureTool('events_card'), new FakeSend().send);
    const text =
      'Release check: 128 tests passed, 2 failed (test_login on Windows, test_upload).\n' +
      'The docs are out of date.\nNext step: fix the failures or ship anyway.';

    fireEvent.click(screen.getByRole('button', { name: 'Show as text' }));

    expect(screen.queryByRole('radiogroup')).not.toBeInTheDocument();
    expect(screen.getByText(/128 tests passed, 2 failed/)).toBeInTheDocument();
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Copy' }));
      await Promise.resolve();
    });
    expect(writes).toEqual([text]);

    fireEvent.click(screen.getByRole('button', { name: 'Show card' }));

    expect(screen.getByRole('radiogroup', { name: 'Next step' })).toBeInTheDocument();
  });
});
