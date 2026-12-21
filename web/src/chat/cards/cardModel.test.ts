// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { readFixture } from '../../protocol/__fixtures__/load';
import { CHAT_FRAME_TYPE, decodeChatInbound } from '../chatWire';
import { actionMessage, decodeCard, type RichCard } from './cardModel';

interface ActionCase {
  name: string;
  card: unknown;
  values: Record<string, unknown>;
  button: string;
  text: string;
}

interface Component {
  id: string;
  component: string;
  children?: string[];
  child?: string;
  [key: string]: unknown;
}

interface Card {
  version: string;
  catalogId: string;
  title: string;
  components: Component[];
  dataModel: Record<string, unknown>;
  [key: string]: unknown;
}

interface ServerCase {
  name: string;
  frame: { events: { item?: { card?: Card } }[] };
}

const actions = readFixture<{ cases: ActionCase[] }>('cards/actions.json');
const frames = readFixture<{ server: ServerCase[] }>('frames/chat_frames.json');

/** A fresh copy of the `events_card` golden card: every block of the catalog. */
function goldenCard(): Card {
  const entry = frames.server.find((candidate) => candidate.name === 'events_card');
  const card = entry?.frame.events.find((event) => event.item?.card !== undefined)?.item?.card;
  if (card === undefined) throw new Error('events_card has no card');
  return JSON.parse(JSON.stringify(card)) as Card;
}

function component(card: Card, id: string): Component {
  const found = card.components.find((entry) => entry.id === id);
  if (found === undefined) throw new Error(`no component ${id}`);
  return found;
}

function withRootChildren(card: Card, ...added: Component[]): Card {
  card.components.push(...added);
  component(card, 'root').children?.push(...added.map((entry) => entry.id));
  return card;
}

/** `depth` levels: the root, then Cards one inside the other, then a Divider. */
function nested(depth: number): Card {
  const card = goldenCard();
  const chain: Component[] = [];
  for (let level = 2; level < depth; level += 1) {
    chain.push({ id: `level${String(level)}`, component: 'Card', child: `level${String(level + 1)}` });
  }
  chain.push({ id: `level${String(depth)}`, component: 'Divider' });
  const [first, ...rest] = chain;
  if (first === undefined) throw new Error('depth below 2');
  withRootChildren(card, first);
  card.components.push(...rest);
  return card;
}

function toolFrame(card: unknown): Uint8Array {
  const frame = {
    t: 'events',
    epoch: 'e1',
    seq: 1,
    events: [
      {
        type: 'item',
        seq: 1,
        item: {
          id: 'toolu_1',
          type: 'tool',
          title: 'Release check',
          kind: 'other',
          status: 'completed',
          subtitle: null,
          locations: [],
          content: [{ type: 'text', text: 'Release check: 128 passed, 2 failed.' }],
          input: null,
          card,
        },
      },
    ],
  };
  const json = new TextEncoder().encode(JSON.stringify(frame));
  const out = new Uint8Array(json.length + 1);
  out[0] = CHAT_FRAME_TYPE.frame;
  out.set(json, 1);
  return out;
}

describe('actionMessage — golden fixtures', () => {
  it.each(actions.cases)('$name', ({ card, values, button, text }) => {
    const decoded = decodeCard(card);

    expect(decoded).toBeDefined();
    expect(decoded === undefined ? null : actionMessage(decoded, button, values)).toBe(text);
  });

  it('sends nothing for an id that names no drawn Button', () => {
    const card = decodeCard(goldenCard());
    if (card === undefined) throw new Error('the golden card did not decode');

    expect(actionMessage(card, 'head', {})).toBeNull();
    expect(actionMessage(card, 'missing', {})).toBeNull();
  });
});

/** The ids the card draws, depth first from the root: the order the renderer walks. */
function drawnIds(card: RichCard | undefined): string[] {
  if (card === undefined) return [];
  const out: string[] = [];
  const walk = (node: RichCard['root']) => {
    out.push(node.block.id);
    node.children.forEach(walk);
  };
  walk(card.root);
  return out;
}

const GOLDEN_IDS = [
  'root',
  'head',
  'summary',
  'stats',
  'passed',
  'failed',
  'box',
  'docs_row',
  'docs_icon',
  'docs',
  'rule',
  'fails',
  'fail_login',
  'fail_upload',
  'next',
  'notify',
  'note',
  'go',
];
const without = (...ids: string[]) => GOLDEN_IDS.filter((id) => !ids.includes(id));
const GOLDEN_MESSAGE = 'Continue\nNext step: Fix the failures\nTell the team: Yes';

describe('decodeCard — no card at all', () => {
  it('draws the golden card it starts from', () => {
    const card = decodeCard(goldenCard());

    expect(drawnIds(card)).toEqual(GOLDEN_IDS);
    expect(card === undefined ? null : actionMessage(card, 'go', {})).toBe(GOLDEN_MESSAGE);
  });

  it.each<[string, () => unknown]>([
    ['not an object', () => 'Release check'],
    ['another version', () => ({ ...goldenCard(), version: '1.1' })],
    ['another catalog', () => ({ ...goldenCard(), catalogId: 'example.com:cards.v1' })],
    ['a block this client does not know', () => withRootChildren(goldenCard(), { id: 'map', component: 'Map' })],
    // Unknown keys are ignored, but they still count against the size.
    ['over 32 KB as JSON', () => ({ ...goldenCard(), notes: 'x'.repeat(33 * 1024) })],
    ['over 32 KB in UTF-8, under it in UTF-16 units', () => ({ ...goldenCard(), notes: 'é'.repeat(17_000) })],
    ['a title on two lines', () => ({ ...goldenCard(), title: 'Release\ncheck' })],
    ['no root', () => {
      const card = goldenCard();
      component(card, 'root').id = 'top';
      return card;
    }],
    ['a root that does not parse', () => {
      const card = goldenCard();
      component(card, 'root').children = [];
      return card;
    }],
    // It would draw an empty frame.
    ['a root whose every child is left out', () => ({
      ...goldenCard(),
      components: [
        { id: 'root', component: 'Column', children: ['ghost', 'bad'] },
        { id: 'bad', component: 'Tag', text: 'x'.repeat(41) },
      ],
    })],
    ['more than 60 components', () => {
      const card = goldenCard();
      for (let column = 0; column < 3; column += 1) {
        const ids = Array.from({ length: 15 }, (_, index) => `d${String(column)}_${String(index)}`);
        withRootChildren(card, { id: `col${String(column)}`, component: 'Column', children: ids });
        card.components.push(...ids.map((id) => ({ id, component: 'Divider' })));
      }
      return card;
    }],
    ['more than 4 buttons', () =>
      withRootChildren(
        goldenCard(),
        ...['b1', 'b2', 'b3', 'b4'].map((id) => ({ id, component: 'Button', label: id })),
      )],
    ['more than 8,000 characters of text', () =>
      withRootChildren(
        goldenCard(),
        ...['t1', 't2', 't3', 't4'].map((id) => ({ id, component: 'Text', text: 'a'.repeat(2000) })),
      )],
  ])('%s: the tool row keeps its text version', (_name, make) => {
    const card = make();

    expect(decodeCard(card)).toBeUndefined();
    const inbound = decodeChatInbound(toolFrame(card));
    const event = inbound?.kind === 'frame' && inbound.frame.t === 'events' ? inbound.frame.events[0] : undefined;
    const item = event?.type === 'item' ? event.item : undefined;
    expect(item?.type).toBe('tool');
    expect(item?.type === 'tool' ? [item.card, item.content[0]] : null).toEqual([
      undefined,
      { type: 'text', text: 'Release check: 128 passed, 2 failed.', truncated: false },
    ]);
  });
});

describe('decodeCard — the card without the part that fails', () => {
  it.each<[string, () => Card, string[], string]>([
    [
      'a Tag that does not parse',
      () => {
        const card = goldenCard();
        component(card, 'docs').text = 'x'.repeat(41);
        return card;
      },
      without('docs'),
      GOLDEN_MESSAGE,
    ],
    [
      'a container that does not parse, with the blocks under it',
      () => {
        const card = goldenCard();
        component(card, 'docs_row').children = [];
        return card;
      },
      without('docs_row', 'docs_icon', 'docs'),
      GOLDEN_MESSAGE,
    ],
    [
      'a picker with 13 options, and its line in the message',
      () => {
        const card = goldenCard();
        component(card, 'next').options = Array.from({ length: 13 }, (_, index) => ({
          label: `Option ${String(index)}`,
          value: `o${String(index)}`,
        }));
        return card;
      },
      without('next'),
      'Continue\nTell the team: Yes',
    ],
    [
      'a check box with a hidden character that reorders its label',
      () => {
        const card = goldenCard();
        component(card, 'notify').label = 'Tell \u202emaet eht';
        return card;
      },
      without('notify'),
      'Continue\nNext step: Fix the failures',
    ],
    [
      'a second component with an id already used',
      () => {
        const card = goldenCard();
        card.components.push({ id: 'rule', component: 'Text', text: 'Not the divider' });
        return card;
      },
      GOLDEN_IDS,
      GOLDEN_MESSAGE,
    ],
    [
      'a child that names no component',
      () => {
        const card = goldenCard();
        component(card, 'root').children?.push('ghost');
        return card;
      },
      GOLDEN_IDS,
      GOLDEN_MESSAGE,
    ],
    [
      'a second parent: the first one in tree order keeps the child',
      () => {
        const card = goldenCard();
        component(card, 'stats').children?.push('docs');
        return card;
      },
      ['root', 'head', 'summary', 'stats', 'passed', 'failed', 'docs', 'box', 'docs_row', 'docs_icon', ...GOLDEN_IDS.slice(10)],
      GOLDEN_MESSAGE,
    ],
    [
      'a cycle',
      () => {
        const card = goldenCard();
        component(card, 'docs_row').children?.push('box');
        return card;
      },
      GOLDEN_IDS,
      GOLDEN_MESSAGE,
    ],
    [
      'a component that no container names',
      () => {
        const card = goldenCard();
        card.components.push({ id: 'lost', component: 'Divider' });
        return card;
      },
      GOLDEN_IDS,
      GOLDEN_MESSAGE,
    ],
    [
      'a second input on a path already used, and its line in the message',
      () => {
        const card = goldenCard();
        component(card, 'notify').value = { '@path': '/next' };
        return card;
      },
      without('notify'),
      'Continue\nNext step: Fix the failures',
    ],
    [
      'the levels past 8',
      () => nested(9),
      [...GOLDEN_IDS, 'level2', 'level3', 'level4', 'level5', 'level6', 'level7', 'level8'],
      GOLDEN_MESSAGE,
    ],
  ])('%s', (_name, make, drawn, message) => {
    const card = decodeCard(make());

    expect(drawnIds(card)).toEqual(drawn);
    expect([...(card?.blocks.keys() ?? [])].sort()).toEqual([...drawn].sort());
    expect(card === undefined ? null : actionMessage(card, 'go', {})).toBe(message);
  });

  it('draws a root that holds no children of its own', () => {
    const card = decodeCard({
      ...goldenCard(),
      components: [{ id: 'root', component: 'Text', text: 'All 128 tests pass.' }],
      dataModel: {},
    });

    expect(drawnIds(card)).toEqual(['root']);
  });

  it('keeps the first of two components with one id', () => {
    const raw = goldenCard();
    raw.components.push({ id: 'rule', component: 'Text', text: 'Not the divider' });

    expect(decodeCard(raw)?.blocks.get('rule')?.component).toBe('Divider');
  });

  it('draws a tree 8 levels deep', () => {
    expect(drawnIds(decodeCard(nested(8))).slice(-7)).toEqual([
      'level2',
      'level3',
      'level4',
      'level5',
      'level6',
      'level7',
      'level8',
    ]);
  });
});

describe('decodeCard — lenient fields', () => {
  it('falls back to the default of an unknown variant, tone or level, and drops a bad description', () => {
    const raw = goldenCard();
    component(raw, 'head').level = 7;
    component(raw, 'summary').variant = 'huge';
    component(raw, 'passed').tone = 'great';
    component(raw, 'next').variant = 'dropdown';
    component(raw, 'notify')['@accessibility'] = { label: 'Tell them', description: 'x'.repeat(200) };

    const card = decodeCard(raw);

    const block = (id: string) => card?.blocks.get(id);
    expect(block('head')).toMatchObject({ level: 2 });
    expect(block('summary')).toMatchObject({ variant: 'body' });
    expect(block('passed')).toMatchObject({ tone: 'neutral' });
    expect(block('next')).toMatchObject({ variant: 'mutuallyExclusive' });
    expect(block('notify')?.['@accessibility']).toEqual({ label: 'Tell them', description: undefined });
  });

  it.each<[string, Record<string, unknown>, string]>([
    [
      'one known option of a single choice, a non-boolean check and a field on one line',
      { next: ['nope', 'ship', 'fix'], notify: 'yes', note: 'Ship it\nnow' },
      'Continue\nNext step: Ship anyway\nTell the team: No\nNote: Ship it now',
    ],
    [
      'no start value for a field with a hidden character',
      { next: 'fix', notify: true, note: 'Ship \u202eit' },
      'Continue\nNext step: None\nTell the team: Yes',
    ],
  ])('takes only start values the inputs can hold: %s', (_name, dataModel, text) => {
    const card = decodeCard({ ...goldenCard(), dataModel });

    expect(card === undefined ? null : actionMessage(card, 'go', {})).toBe(text);
  });
});
