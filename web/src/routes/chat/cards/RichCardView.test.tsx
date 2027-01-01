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

  it('names the newer blocks for screen readers: table, slider, progress, tabs and fields', () => {
    renderItem(fixtureTool('events_card_more_blocks'), new FakeSend().send);

    const card = within(screen.getByRole('group', { name: 'Rollout plan' }));
    expect(card.getByRole('progressbar', { name: 'Checks done' })).toHaveAttribute('aria-valuenow', '75');
    const table = within(card.getByRole('region', { name: 'Rollout plans compared' }));
    expect(table.getAllByRole('columnheader').map((header) => header.textContent)).toEqual([
      'Plan',
      'Time',
      'Risk',
      'Rollback',
    ]);
    expect(table.getAllByRole('row')).toHaveLength(4);
    const slider = card.getByRole('slider', { name: 'Share of users in %' });
    expect(slider).toHaveValue('25');
    expect(slider).toHaveAttribute('step', '5');
    expect(card.getByLabelText('Start')).toHaveValue('2027-01-15T09:30');
    expect(card.getByRole('searchbox', { name: 'Search in Regions' })).toHaveValue('');
    expect(within(card.getByRole('group', { name: 'Regions' })).getAllByRole('checkbox', { checked: true })).toHaveLength(2);
    expect(card.getByRole('textbox', { name: 'Budget in $' })).toHaveAttribute('placeholder', 'For example 250');
    expect(card.getByRole('textbox', { name: 'Notes' })).toHaveValue('Watch the error rate.\nStop at 1%.');
    expect(card.getAllByRole('tab', { selected: true }).map((tab) => tab.textContent)).toEqual(['Canary']);
    expect(card.getByRole('tabpanel', { name: 'Canary' })).toHaveTextContent('Canary hosts ready');
  });

  it('shows one tab at a time, and moves between tabs with the arrow keys, Home and End', () => {
    renderItem(fixtureTool('events_card_more_blocks'), new FakeSend().send);
    const press = (key: string) => {
      fireEvent.keyDown(document.activeElement ?? document.body, { key });
    };
    const tab = (name: string) => screen.getByRole('tab', { name });

    expect(screen.queryByRole('button', { name: 'Use blue-green' })).not.toBeInTheDocument();
    // One tab is in the Tab order: the selected one.
    expect([tab('Canary').tabIndex, tab('Blue-green').tabIndex]).toEqual([0, -1]);
    tab('Canary').focus();

    press('ArrowRight');

    expect(tab('Blue-green')).toHaveFocus();
    expect(tab('Blue-green')).toHaveAttribute('aria-selected', 'true');
    expect([tab('Canary').tabIndex, tab('Blue-green').tabIndex]).toEqual([-1, 0]);
    expect(within(screen.getByRole('tabpanel', { name: 'Blue-green' })).getByRole('button', { name: 'Use blue-green' })).toBeEnabled();
    expect(screen.queryByText('Canary hosts ready')).not.toBeInTheDocument();

    press('ArrowRight');
    expect(tab('Canary')).toHaveFocus();
    press('ArrowLeft');
    expect(tab('Blue-green')).toHaveFocus();
    press('Home');
    expect(tab('Canary')).toHaveFocus();
    press('End');
    expect(tab('Blue-green')).toHaveFocus();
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

  it('sends what the newer inputs hold, never the filter text, and leaves the tabs on after it', () => {
    const fake = new FakeSend();
    renderItem(fixtureTool('events_card_more_blocks'), fake.send);
    const type = (field: HTMLElement, value: string) => {
      fireEvent.change(field, { target: { value } });
    };
    const search = screen.getByRole('searchbox', { name: 'Search in Regions' });
    const regions = within(screen.getByRole('group', { name: 'Regions' }));
    const shown = () => regions.queryAllByRole('checkbox').map((box) => box.closest('label')?.textContent);

    const slider = screen.getByRole('slider', { name: 'Share of users in %' });
    type(slider, '50');
    // A touch that turns out to be a scroll has moved the slider before the browser cancels it.
    fireEvent.pointerDown(slider);
    type(slider, '80');
    fireEvent.pointerCancel(slider);
    expect(slider).toHaveValue('50');
    type(screen.getByLabelText('Start'), '2027-02-01T18:05');
    fireEvent.click(regions.getByRole('checkbox', { name: 'US East' }));
    type(search, ' TO ');
    expect(shown()).toEqual(['Stockholm', 'Tokyo', 'Cape Town']);
    fireEvent.click(regions.getByRole('checkbox', { name: 'Tokyo' }));
    type(search, 'canada');
    fireEvent.click(regions.getByRole('checkbox', { name: 'Canada' }));
    type(search, 'mars');
    expect(shown()).toEqual([]);
    expect(regions.getByRole('status')).toHaveTextContent('No option matches.');
    type(screen.getByRole('textbox', { name: 'Budget in $' }), '250.75');
    type(screen.getByRole('textbox', { name: 'Notes' }), 'Tell support first.\nThen start.');
    fireEvent.click(screen.getByRole('button', { name: 'Start the rollout' }));

    // Frankfurt was chosen from the start and stays so, also while the filter hides it.
    expect(fake.sent).toEqual([
      'Start the rollout\nShare of users in %: 50\nStart: 2027-02-01T18:05\n' +
        'Regions: Canada, Frankfurt, Tokyo\nBudget in $: 250.75\nNotes: Tell support first. Then start.',
    ]);
    expect(slider).toBeDisabled();
    expect(screen.getByLabelText('Start')).toBeDisabled();
    expect(screen.getByRole('textbox', { name: 'Notes' })).toBeDisabled();
    // The filter is no input of the card: a sent card's options can still be read.
    type(search, 'canada');
    expect(shown()).toEqual(['Canada']);
    expect(regions.getByRole('checkbox', { name: 'Canada' })).toBeDisabled();
    fireEvent.click(screen.getByRole('tab', { name: 'Blue-green' }));
    expect(screen.getByRole('button', { name: 'Use blue-green' })).toBeDisabled();
  });

  it('keeps the buttons off without a way to send', () => {
    renderItem(fixtureTool('events_card'));

    expect(screen.getByRole('button', { name: 'Continue' })).toBeDisabled();
  });
});

describe('RichCardView — the limit of a field', () => {
  /** A card with one field, limited to 500 characters as code points. */
  const renderField = (start: string): { field: HTMLInputElement; press: () => string[] } => {
    const fake = new FakeSend();
    renderItem(
      cardTool(
        [
          { id: 'root', component: 'Column', children: ['note', 'go'] },
          { id: 'note', component: 'TextField', label: 'Note', value: { '@path': '/note' } },
          { id: 'go', component: 'Button', label: 'Send' },
        ],
        '',
        { note: start },
      ),
      fake.send,
    );
    return {
      field: screen.getByRole('textbox', { name: 'Note' }),
      press: () => {
        fireEvent.click(screen.getByRole('button', { name: 'Send' }));
        return fake.sent;
      },
    };
  };

  it('counts an emoji as one character, from a long start value up to the limit', () => {
    const { field, press } = renderField('😀'.repeat(260));

    fireEvent.change(field, { target: { value: `${'😀'.repeat(260)}!` } });
    expect(field).toHaveValue(`${'😀'.repeat(260)}!`);
    fireEvent.change(field, { target: { value: '😀'.repeat(501) } });

    expect(field).toHaveValue('😀'.repeat(500));
    expect(press()).toEqual([`Send\nNote: ${'😀'.repeat(500)}`]);
  });

  it('cuts the end of a paste, not the text after it, and leaves the caret between the two', () => {
    const { field } = renderField('a'.repeat(299) + 'z'.repeat(199));

    // The caret as the browser puts it: after the pasted text.
    fireEvent.change(field, {
      target: { value: `${'a'.repeat(299)}😀🎉🚀${'z'.repeat(199)}`, selectionEnd: 299 + 6 },
    });

    expect(field).toHaveValue(`${'a'.repeat(299)}😀🎉${'z'.repeat(199)}`);
    expect([field.selectionStart, field.selectionEnd]).toEqual([299 + 4, 299 + 4]);
  });

  it('keeps the caret in place when a full field of equal characters takes no more', () => {
    const { field } = renderField('a'.repeat(500));

    fireEvent.change(field, { target: { value: 'a'.repeat(501), selectionEnd: 251 } });

    expect(field).toHaveValue('a'.repeat(500));
    expect([field.selectionStart, field.selectionEnd]).toEqual([250, 250]);
  });

  it('leaves the word of an input method alone until its composition ends', () => {
    const { field, press } = renderField('a'.repeat(499));

    fireEvent.compositionStart(field);
    fireEvent.input(field, { target: { value: `${'a'.repeat(499)}にほ` }, isComposing: true });
    expect(field).toHaveValue(`${'a'.repeat(499)}にほ`);
    fireEvent.compositionEnd(field);

    expect(field).toHaveValue(`${'a'.repeat(499)}に`);
    expect(press()).toEqual([`Send\nNote: ${'a'.repeat(499)}に`]);
  });

  it.each([0, 100])('cuts only the composed word after a tap elsewhere in the field, at %i, ends it', (tapped) => {
    const old = 'a'.repeat(249) + 'z'.repeat(249);
    const { field } = renderField(old);

    fireEvent.compositionStart(field);
    fireEvent.input(field, { target: { value: `${old}hello` }, isComposing: true });
    // The tap moves the caret first; the composition ends after it.
    field.setSelectionRange(tapped, tapped);
    fireEvent.compositionEnd(field);

    expect(field).toHaveValue(`${old}he`);
    expect(field.selectionEnd).toBe(tapped);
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
