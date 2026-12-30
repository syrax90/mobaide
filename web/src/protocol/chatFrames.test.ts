// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { readFixture } from './__fixtures__/load';
import { chatSupport, agentVersionSchema } from './dto/agentVersion';
import {
  CHAT_FRAME_TYPE,
  decodeChatInbound,
  encodeChatCommand,
  formResponseCommand,
  promptCommand,
  parseForkResult,
  syncCommand,
  type ChatCommand,
  type ChatFrame,
  type EventsFrame,
  type SnapshotFrame,
  normalizeStatePatch,
} from '../chat/chatWire';
import { INITIAL_CHAT_TIMELINE, applyEvents, applySnapshot, chatOpened } from '../chat/chatTimeline';
import { subagentTree } from '../chat/focusView';
import { actionMessage } from '../chat/cards/cardModel';

interface CommandCase {
  name: string;
  command: Record<string, unknown> & { id: string };
}

interface ServerCase {
  name: string;
  frame: unknown;
}

interface ChatFramesFixture {
  commands: CommandCase[];
  server: ServerCase[];
}

const fixture = readFixture<ChatFramesFixture>('frames/chat_frames.json');
const encoder = new TextEncoder();
const decoder = new TextDecoder();

/** Each golden command, rebuilt through the client's own builders. */
const BUILDERS: Readonly<Record<string, () => ChatCommand>> = {
  sync_fresh: () => syncCommand(null),
  sync_resume: () => syncCommand({ epoch: '9f3a1c2b7d4e', seq: 41 }),
  prompt_text: () => promptCommand('Fix the failing test', []),
  prompt_with_image: () =>
    promptCommand('What is on this screen?', [{ mime: 'image/png', data: 'iVBORw0KGgo=' }]),
  prompt_with_mentions: () =>
    promptCommand('Explain @src/app.py and @docs/', [], ['src/app.py', 'docs/']),
  cancel: () => ({ op: 'cancel' }),
  set_config_select: () => ({ op: 'set_config', config_id: 'model', value: 'sonnet' }),
  set_config_boolean: () => ({ op: 'set_config', config_id: 'fast', value: true }),
  respond_permission: () => ({ op: 'respond', request_id: 'r:9', option_id: 'allow' }),
  respond_form_accept: () =>
    formResponseCommand('r:12', 'accept', { framework: 'vue', extras: ['lint'], strict: false }),
  respond_form_decline: () => formResponseCommand('r:12', 'decline'),
  dequeue: () => ({ op: 'dequeue', queue_id: 'q:14' }),
  restart: () => ({ op: 'restart' }),
  steer: () => ({ op: 'steer', queue_id: 'q:14' }),
  sign_in_start: () => ({ op: 'sign_in', action: 'start', method: 'claude_ai' }),
  sign_in_submit: () => ({ op: 'sign_in', action: 'submit', value: 'ab12-cd34' }),
  sign_in_cancel: () => ({ op: 'sign_in', action: 'cancel' }),
  new_conversation: () => ({ op: 'new_conversation' }),
  cancel_subagent: () => ({ op: 'cancel_subagent', subagent_id: 'sess-7f2a-agent-1' }),
  fork_chat: () => ({ op: 'fork' }),
  fork_at_answer: () => ({ op: 'fork', item_id: 'm:4' }),
};

function agentBytes(frame: unknown): Uint8Array {
  const json = encoder.encode(JSON.stringify(frame));
  const out = new Uint8Array(json.length + 1);
  out[0] = CHAT_FRAME_TYPE.frame;
  out.set(json, 1);
  return out;
}

function decodeServer(name: string): ChatFrame {
  const entry = fixture.server.find((candidate) => candidate.name === name);
  if (entry === undefined) throw new Error(`no server case ${name}`);
  const inbound = decodeChatInbound(agentBytes(entry.frame));
  if (inbound?.kind !== 'frame') throw new Error(`${name} did not decode`);
  return inbound.frame;
}

describe('chat command golden fixtures', () => {
  it('has a builder for every golden command', () => {
    expect(fixture.commands.map((entry) => entry.name).sort()).toEqual(Object.keys(BUILDERS).sort());
  });

  it.each(fixture.commands)('encodes $name', ({ name, command }) => {
    const build = BUILDERS[name];
    expect(build, name).toBeDefined();
    const bytes = encodeChatCommand(command.id, build?.() ?? { op: 'cancel' });
    expect(bytes[0]).toBe(0x63);
    expect(JSON.parse(decoder.decode(bytes.subarray(1)))).toEqual(command);
  });
});

describe('chat frame golden fixtures', () => {
  it('decodes every server frame', () => {
    for (const entry of fixture.server) {
      expect(decodeChatInbound(agentBytes(entry.frame))?.kind, entry.name).toBe('frame');
    }
  });

  it('decodes the full snapshot into view state', () => {
    const frame = decodeServer('snapshot_full') as SnapshotFrame;
    expect(frame.t).toBe('snapshot');
    expect(frame.epoch).toBe('9f3a1c2b7d4e');
    expect(frame.seq).toBe(41);
    expect(frame.items.map((item) => item.type)).toEqual([
      'user',
      'thought',
      'agent',
      'tool',
      'tool',
      'notice',
      'compaction',
      'turn_end',
      'error',
    ]);
    const state = frame.state;
    expect(state.status).toBe('running');
    expect(state.agent?.title).toBe('Claude Agent');
    expect(state.config.map((option) => [option.id, option.type, option.value])).toEqual([
      ['mode', 'select', 'default'],
      ['model', 'select', 'opus'],
      ['fast', 'boolean', false],
    ]);
    expect(state.commands.map((command) => command.name)).toEqual(['review', 'compact']);
    expect(state.usage).toEqual({ used: 53000, size: 200000, cost: { amount: 0.045, currency: 'USD' } });
    expect(state.plan.map((entry) => entry.status)).toEqual(['completed', 'in_progress', 'pending']);
    expect(state.requests.map((request) => request.kind)).toEqual(['permission', 'form']);
    const form = state.requests[1];
    expect(form?.kind === 'form' ? form.fields.map((field) => field.type) : []).toEqual([
      'select',
      'multiselect',
      'text',
      'boolean',
      'integer',
    ]);
    expect(state.queue).toEqual([{ id: 'q:14', text: 'Also update the README', images: 0 }]);
    expect(state.prompt_caps).toEqual({ image: true, mentions: true });
    expect(state.steering).toBe(true);
    expect(state.new_conversation).toBe(true);
    const tool = frame.items[3];
    expect(tool?.type === 'tool' ? tool.content[0]?.type : null).toBe('diff');
  });

  it('applies the events batch on top of the snapshot', () => {
    const snapshot = decodeServer('snapshot_full') as SnapshotFrame;
    const events = decodeServer('events_batch') as EventsFrame;
    const loaded = applySnapshot(INITIAL_CHAT_TIMELINE, snapshot).timeline;
    const { timeline, sync } = applyEvents(loaded, events);
    expect(sync).toBeUndefined();
    expect(timeline.seq).toBe(45);
    expect(timeline.items).toHaveLength(snapshot.items.length + 2);
    const streamed = timeline.items[timeline.positions.get('m:8') ?? -1];
    expect(streamed?.type === 'agent' ? streamed.text : null).toBe('Done: the tests pass.');
    expect(timeline.state.status).toBe('ready');
    expect(timeline.state.requests).toEqual([]);
    expect(timeline.state.queue).toHaveLength(1);

    const ack = decodeServer('events_empty_ack') as EventsFrame;
    expect(applyEvents(timeline, ack).timeline).toBe(timeline);
  });

  it('removes an item, ignores an unknown id and keeps later events on the right item', () => {
    const snapshot = decodeServer('snapshot_full') as SnapshotFrame;
    const batch = decodeServer('events_batch') as EventsFrame;
    const loaded = applyEvents(applySnapshot(INITIAL_CHAT_TIMELINE, snapshot).timeline, batch).timeline;

    const { timeline, sync } = applyEvents(loaded, decodeServer('events_remove') as EventsFrame);

    expect(sync).toBeUndefined();
    expect(timeline.seq).toBe(48);
    expect(timeline.items).toHaveLength(loaded.items.length - 1);
    expect(timeline.items.some((item) => item.id === 'n:5')).toBe(false);
    expect(timeline.positions.has('n:5')).toBe(false);
    const streamed = timeline.items[timeline.positions.get('m:8') ?? -1];
    expect(streamed?.type === 'agent' ? streamed.text : null).toBe('Done: the tests pass. All green.');
    timeline.items.forEach((item, index) => {
      expect(timeline.positions.get(item.id), item.id).toBe(index);
    });
  });

  it('follows the sync rules', () => {
    const snapshot = decodeServer('snapshot_full') as SnapshotFrame;
    const events = decodeServer('events_batch') as EventsFrame;
    const loaded = applySnapshot(INITIAL_CHAT_TIMELINE, snapshot).timeline;

    const opened = chatOpened(loaded);
    expect(opened.sync).toEqual({ epoch: '9f3a1c2b7d4e', seq: 41 });

    const replayed = applyEvents(applyEvents(loaded, events).timeline, events);
    expect(replayed.timeline.seq).toBe(45);
    expect(replayed.sync).toBeUndefined();

    const gap = applyEvents(loaded, { ...events, events: events.events.slice(1) });
    expect(gap.sync).toEqual({ epoch: '9f3a1c2b7d4e', seq: 41 });
    expect(gap.timeline.seq).toBe(41);
    expect(applyEvents(gap.timeline, { ...events, events: events.events.slice(2) }).sync).toBeUndefined();

    const otherEpoch = applyEvents(loaded, { ...events, epoch: 'other' });
    expect(otherEpoch.sync).toBeNull();
    expect(otherEpoch.timeline.items).toBe(loaded.items);
  });

  it('decodes the sign-in request in both stages', () => {
    const frame = decodeServer('events_sign_in') as EventsFrame;
    const [choose, waiting] = frame.events.map((event) =>
      event.type === 'state' ? event.patch.requests?.[0] : undefined,
    );

    expect(choose).toEqual({
      id: 'sign-in',
      kind: 'sign_in',
      tool_call_id: null,
      title: 'Sign in to Claude Code',
      text: 'Claude Code is not signed in on your PC. Sign in here to continue.',
      stage: 'choose',
      methods: [
        { id: 'claude_ai', name: 'Claude subscription', description: 'Pro, Max, Team or Enterprise plan' },
        { id: 'console', name: 'Anthropic Console', description: 'API usage billing' },
      ],
      url: null,
      user_code: null,
      input: null,
      busy: false,
      error: null,
    });
    expect(waiting).toMatchObject({
      kind: 'sign_in',
      stage: 'waiting',
      url: 'https://auth.openai.com/codex/device',
      user_code: 'CIQN-Y66ME',
      input: { label: 'Code from the sign-in page', secret: false },
      busy: true,
      error: 'That code did not work. Try again.',
    });
  });

  it('applies the sign-in request to the timeline state', () => {
    const snapshot = decodeServer('snapshot_full') as SnapshotFrame;
    const batch = decodeServer('events_batch') as EventsFrame;
    const removed = decodeServer('events_remove') as EventsFrame;
    let timeline = applySnapshot(INITIAL_CHAT_TIMELINE, snapshot).timeline;
    timeline = applyEvents(applyEvents(timeline, batch).timeline, removed).timeline;

    const { timeline: signedOut, sync } = applyEvents(timeline, decodeServer('events_sign_in') as EventsFrame);

    expect(sync).toBeUndefined();
    expect(signedOut.seq).toBe(50);
    expect(signedOut.state.requests.map((request) => [request.kind, request.title])).toEqual([
      ['sign_in', 'Sign in to Codex'],
    ]);
  });

  it('keeps the background work until a patch clears it', () => {
    let timeline = applySnapshot(INITIAL_CHAT_TIMELINE, decodeServer('snapshot_full') as SnapshotFrame).timeline;
    for (const name of ['events_batch', 'events_remove', 'events_sign_in']) {
      timeline = applyEvents(timeline, decodeServer(name) as EventsFrame).timeline;
    }
    expect(timeline.state.background).toBe('working');

    const { timeline: cleared, sync } = applyEvents(
      timeline,
      decodeServer('events_background_cleared') as EventsFrame,
    );

    expect(sync).toBeUndefined();
    expect(cleared.seq).toBe(51);
    expect(cleared.state.status).toBe('running');
    expect(cleared.state.background).toBeNull();
  });

  it('shows the usage-limit continue until a patch clears it', () => {
    let timeline = applySnapshot(INITIAL_CHAT_TIMELINE, decodeServer('snapshot_full') as SnapshotFrame).timeline;
    for (const name of ['events_batch', 'events_remove', 'events_sign_in', 'events_background_cleared']) {
      timeline = applyEvents(timeline, decodeServer(name) as EventsFrame).timeline;
    }

    const waiting = applyEvents(timeline, decodeServer('events_limit_wait') as EventsFrame);

    expect(waiting.sync).toBeUndefined();
    expect(waiting.timeline.seq).toBe(53);
    expect(waiting.timeline.state.queue).toEqual([
      { id: 'q:20', text: 'Continue from where you stopped. The usage limit has reset.', images: 0 },
    ]);
    expect(waiting.timeline.state.limit_wait).toEqual({
      queue_id: 'q:20',
      resets_at: '2026-11-07T17:00:00+00:00',
      continues_at: '2026-11-07T17:01:00+00:00',
      limit_type: 'five_hour',
    });

    const { timeline: cleared } = applyEvents(
      waiting.timeline,
      decodeServer('events_limit_wait_cleared') as EventsFrame,
    );

    expect(cleared.seq).toBe(54);
    expect(cleared.state.queue).toEqual([]);
    expect(cleared.state.limit_wait).toBeNull();
  });

  it('applies a subagent card, its tool call and a nested card, then the end of the card', () => {
    let timeline = applySnapshot(INITIAL_CHAT_TIMELINE, decodeServer('snapshot_full') as SnapshotFrame).timeline;
    for (const name of [
      'events_batch',
      'events_remove',
      'events_sign_in',
      'events_background_cleared',
      'events_limit_wait',
      'events_limit_wait_cleared',
    ]) {
      timeline = applyEvents(timeline, decodeServer(name) as EventsFrame).timeline;
    }

    const running = applyEvents(timeline, decodeServer('events_subagent_running') as EventsFrame);

    expect(running.sync).toBeUndefined();
    expect(running.timeline.seq).toBe(57);
    const byId = (id: string) => running.timeline.items[running.timeline.positions.get(id) ?? -1];
    expect(byId('sa:sess-7f2a-agent-1')).toEqual({
      id: 'sa:sess-7f2a-agent-1',
      type: 'subagent',
      subagent_id: 'sess-7f2a-agent-1',
      parent_subagent_id: null,
      title: 'Find the login code',
      description: 'Explore',
      task: 'Find where the login handler checks the user.',
      state: 'running',
      stop_reason: null,
      result: null,
      can_cancel: true,
      plan: [
        { content: 'Find the handler', status: 'completed', priority: 'medium' },
        { content: 'Check the user test', status: 'in_progress', priority: 'medium' },
      ],
    });
    expect(byId('sess-7f2a-agent-1:toolu_07')).toMatchObject({ type: 'tool', subagent_id: 'sess-7f2a-agent-1' });
    expect(byId('sa:sess-7f2a-agent-2')).toMatchObject({
      parent_subagent_id: 'sess-7f2a-agent-1',
      state: 'requires_action',
      can_cancel: false,
    });
    const tree = subagentTree(running.timeline.items);
    expect(tree.visible.map((item) => item.id)).not.toContain('sess-7f2a-agent-1:toolu_07');
    expect(tree.visible.map((item) => item.id)).not.toContain('sa:sess-7f2a-agent-2');
    expect(tree.tools.get('sess-7f2a-agent-1')?.map((item) => item.id)).toEqual(['sess-7f2a-agent-1:toolu_07']);
    expect(tree.children.get('sess-7f2a-agent-1')?.map((item) => item.id)).toEqual(['sa:sess-7f2a-agent-2']);

    const done = applyEvents(running.timeline, decodeServer('events_subagent_done') as EventsFrame).timeline;

    expect(done.seq).toBe(58);
    expect(done.items).toHaveLength(running.timeline.items.length);
    expect(done.items[done.positions.get('sa:sess-7f2a-agent-1') ?? -1]).toMatchObject({
      state: 'idle',
      stop_reason: 'end_turn',
      result: 'The login handler checks the user in login.py, line 12.',
      can_cancel: false,
      plan: [],
    });
  });

  it('decodes a suggested next prompt and the turn start that withdraws it', () => {
    let timeline = applySnapshot(INITIAL_CHAT_TIMELINE, decodeServer('snapshot_full') as SnapshotFrame).timeline;
    for (const name of [
      'events_batch',
      'events_remove',
      'events_sign_in',
      'events_background_cleared',
      'events_limit_wait',
      'events_limit_wait_cleared',
      'events_subagent_running',
      'events_subagent_done',
    ]) {
      timeline = applyEvents(timeline, decodeServer(name) as EventsFrame).timeline;
    }
    const frame = decodeServer('events_prompt_suggestions') as EventsFrame;

    expect(frame.events[0]).toEqual({
      type: 'state',
      seq: 59,
      patch: { prompt_suggestions: [{ text: 'Run the tests and fix what breaks' }] },
    });
    const { timeline: started, sync } = applyEvents(timeline, frame);
    expect(sync).toBeUndefined();
    expect(started.seq).toBe(60);
    expect(started.state.status).toBe('running');
    expect(started.state.prompt_suggestions).toEqual([]);
  });

  it('decodes the fork support, a fork point and the fork result', () => {
    let timeline = applySnapshot(INITIAL_CHAT_TIMELINE, decodeServer('snapshot_full') as SnapshotFrame).timeline;
    // The snapshot is from an agent without fork: it offers none.
    expect(timeline.state.fork).toEqual({ chat: false, at_answer: false });
    const older = timeline.items[timeline.positions.get('m:3') ?? -1];
    expect(older?.type === 'agent' ? older.fork_point : null).toBeUndefined();
    for (const name of [
      'events_batch',
      'events_remove',
      'events_sign_in',
      'events_background_cleared',
      'events_limit_wait',
      'events_limit_wait_cleared',
      'events_subagent_running',
      'events_subagent_done',
      'events_prompt_suggestions',
    ]) {
      timeline = applyEvents(timeline, decodeServer(name) as EventsFrame).timeline;
    }

    const { timeline: forkable, sync } = applyEvents(timeline, decodeServer('events_fork') as EventsFrame);

    expect(sync).toBeUndefined();
    expect(forkable.seq).toBe(62);
    expect(forkable.state.fork).toEqual({ chat: true, at_answer: true });
    expect(forkable.items[forkable.positions.get('m:4') ?? -1]).toMatchObject({ type: 'agent', fork_point: true });

    const result = decodeServer('result_fork');
    if (result.t !== 'result') throw new Error('result_fork is not a result');
    const forked = parseForkResult(result.data);
    expect(forked?.sessionId).toBe('5e0c7a9b21f4');
    expect(forked?.session).toMatchObject({ session_id: '5e0c7a9b21f4', ui: 'chat', kind: 'claude' });
    // A row of another session is not the new one's: the client opens the id alone.
    const row = (result.data as { session: Record<string, unknown> }).session;
    expect(parseForkResult({ session_id: '5e0c7a9b21f4', session: { ...row, session_id: 'other' } })).toEqual({
      sessionId: '5e0c7a9b21f4',
      session: null,
    });
    expect(parseForkResult({ session: row })).toBeNull();
  });

  it('shows the model retry wait until a patch clears it', () => {
    let timeline = applySnapshot(INITIAL_CHAT_TIMELINE, decodeServer('snapshot_full') as SnapshotFrame).timeline;
    for (const name of [
      'events_batch',
      'events_remove',
      'events_sign_in',
      'events_background_cleared',
      'events_limit_wait',
      'events_limit_wait_cleared',
      'events_subagent_running',
      'events_subagent_done',
      'events_prompt_suggestions',
      'events_fork',
    ]) {
      timeline = applyEvents(timeline, decodeServer(name) as EventsFrame).timeline;
    }

    const waiting = applyEvents(timeline, decodeServer('events_retry') as EventsFrame);

    expect(waiting.sync).toBeUndefined();
    expect(waiting.timeline.seq).toBe(63);
    expect(waiting.timeline.state.retry).toEqual({
      attempt: 2,
      retry_at: '2026-11-07T17:05:00+00:00',
      reason: 'rate_limit',
      message: 'Rate limit exceeded',
    });

    const { timeline: cleared } = applyEvents(waiting.timeline, decodeServer('events_retry_cleared') as EventsFrame);

    expect(cleared.seq).toBe(64);
    expect(cleared.state.retry).toBeNull();
  });

  it('shows the plan limits until a patch clears them', () => {
    const loaded = applySnapshot(INITIAL_CHAT_TIMELINE, decodeServer('snapshot_full') as SnapshotFrame).timeline;
    expect(loaded.state.plan_usage).toEqual([]);
    const before = { ...loaded, seq: 64 };

    const shown = applyEvents(before, decodeServer('events_plan_usage') as EventsFrame);

    expect(shown.sync).toBeUndefined();
    expect(shown.timeline.seq).toBe(65);
    expect(shown.timeline.state.plan_usage).toEqual([
      {
        label: '5-hour limit',
        percent: 91,
        window_minutes: 300,
        level: 'warning',
        resets_at: '2026-11-07T17:00:00+00:00',
      },
      {
        label: 'Weekly limit',
        percent: 64,
        window_minutes: 10080,
        level: 'ok',
        resets_at: '2026-11-10T09:00:00+00:00',
      },
      { label: 'Opus weekly', percent: 0, window_minutes: 10080, level: 'ok', resets_at: null },
    ]);

    const { timeline: cleared } = applyEvents(
      shown.timeline,
      decodeServer('events_plan_usage_cleared') as EventsFrame,
    );

    expect(cleared.seq).toBe(66);
    expect(cleared.state.plan_usage).toEqual([]);
  });

  it('reads an agent that does not say mentions as one without them', () => {
    // An agent from before `@` mentions has no files route and ignores `mentions`.
    const patch = normalizeStatePatch({ prompt_caps: { image: true } });

    expect(patch.prompt_caps).toEqual({ image: true, mentions: false });
  });

  it('drops a blank suggested prompt', () => {
    const patch = normalizeStatePatch({ prompt_suggestions: [{ text: '  ' }, { text: 'Commit it' }] });

    expect(patch.prompt_suggestions).toEqual([{ text: 'Commit it' }]);
  });

  it('decodes results', () => {
    expect(decodeServer('result_ok')).toEqual({
      t: 'result',
      id: 'c-3',
      ok: true,
      data: { queued: true, queue_id: 'q:14' },
      error: null,
    });
    expect(decodeServer('result_error')).toMatchObject({
      ok: false,
      error: 'This request was already answered',
    });
  });

  it('ignores the PTY replay frames sent for older clients', () => {
    for (const type of [0x62, 0x6f, 0x65]) {
      expect(decodeChatInbound(new Uint8Array([type, 0x41]))).toBeNull();
    }
  });
});

describe('rich-answer card frames', () => {
  const toolOf = (frame: ChatFrame) => {
    const event = frame.t === 'events' ? frame.events.find((entry) => entry.type === 'item') : undefined;
    const item = event?.type === 'item' ? event.item : undefined;
    if (item?.type !== 'tool') throw new Error('no tool item');
    return item;
  };

  it('decodes a card with the first 14 blocks of the catalog, its inputs in tree order', () => {
    const card = toolOf(decodeServer('events_card')).card;

    expect(card?.title).toBe('Release check');
    expect(new Set([...(card?.blocks.values() ?? [])].map((block) => block.component))).toEqual(
      new Set([
        'Column',
        'Heading',
        'Text',
        'Row',
        'Stat',
        'Card',
        'Icon',
        'Tag',
        'Divider',
        'List',
        'ChoicePicker',
        'CheckBox',
        'TextField',
        'Button',
      ]),
    );
    expect(card?.inputs.map((input) => [input.kind, input.path, input.start])).toEqual([
      ['choice', 'next', ['fix']],
      ['checkbox', 'notify', true],
      ['text', 'note', ''],
    ]);
  });

  it('decodes a card with the newer blocks and options, its inputs in tree order', () => {
    const card = toolOf(decodeServer('events_card_more_blocks')).card;

    expect(new Set([...(card?.blocks.values() ?? [])].map((block) => block.component))).toEqual(
      new Set([
        'Column',
        'Text',
        'Progress',
        'Table',
        'Tabs',
        'Slider',
        'DateTimeInput',
        'ChoicePicker',
        'TextField',
        'Button',
      ]),
    );
    expect(card?.blocks.get('regions')).toMatchObject({ displayStyle: 'chips', filterable: true });
    expect(card?.blocks.get('budget')).toMatchObject({ variant: 'number', placeholder: 'For example 250' });
    expect(card?.blocks.get('go')).toMatchObject({ variant: 'primary' });
    expect(card?.inputs.map((input) => [input.kind, input.path, input.start])).toEqual([
      ['slider', 'share', 25],
      ['dateTime', 'start', '2027-01-15T09:30'],
      ['choice', 'regions', ['frankfurt', 'us_east']],
      ['text', 'budget', ''],
      ['text', 'notes', 'Watch the error rate.\nStop at 1%.'],
    ]);
  });

  it('ignores the keys it does not know and still draws the card', () => {
    const card = toolOf(decodeServer('events_card_unknown_fields')).card;

    expect(card?.blocks.get('moons')?.['@accessibility']).toEqual({ label: 'Show the moons' });
    expect(card === undefined ? null : actionMessage(card, 'pick', { planet: ['mercury'] })).toBe(
      'Pick\nPlanet: Mercury\nShow moons: Yes',
    );
  });

  it('keeps a refused call as a tool row with its text version', () => {
    const tool = toolOf(decodeServer('events_card_failed'));

    expect(tool.card).toBeUndefined();
    expect(tool.content).toEqual([{ type: 'text', text: 'A map of the office.', truncated: false }]);
  });

  it('draws a card replayed in a reloaded chat', () => {
    const { timeline } = applySnapshot(
      INITIAL_CHAT_TIMELINE,
      decodeServer('snapshot_card_replayed') as SnapshotFrame,
    );

    const tool = timeline.items[timeline.positions.get('toolu_c3') ?? -1];
    expect(tool?.type === 'tool' ? tool.card?.title : null).toBe('Pick a planet');
  });
});

describe('chat capability', () => {
  const versions = readFixture<{ cases: { name: string; wire: unknown }[] }>(
    'dto/agent/VersionInfoResponse.json',
  );

  it('reads capabilities.chat', () => {
    const withChat = versions.cases.find((entry) => entry.name === 'chat_capability');
    const info = agentVersionSchema.parse(withChat?.wire);
    expect(chatSupport(info, 'claude')).toEqual({
      kind: 'available',
      resume: true,
      live: false,
      codeMode: true,
    });
    expect(chatSupport(info, 'codex')).toEqual({
      kind: 'available',
      resume: true,
      live: true,
      codeMode: false,
    });
    expect(chatSupport(info, 'antigravity')).toEqual({ kind: 'unavailable' });
    expect(chatSupport(agentVersionSchema.parse({ ...info, capabilities: {} }), 'claude')).toEqual({
      kind: 'outdated',
    });
    expect(chatSupport(undefined, 'claude')).toEqual({ kind: 'unknown' });
  });
});
