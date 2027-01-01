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

/** A fresh copy of the `events_card` golden card: the first 14 blocks of the catalog. */
function goldenCard(name = 'events_card'): Card {
  const entry = frames.server.find((candidate) => candidate.name === name);
  const card = entry?.frame.events.find((event) => event.item?.card !== undefined)?.item?.card;
  if (card === undefined) throw new Error(`${name} has no card`);
  return JSON.parse(JSON.stringify(card)) as Card;
}

/** The golden card with the other five blocks and every option of a block, with one change. */
function newerCard(change: (block: (id: string) => Component, card: Card) => void = () => undefined): Card {
  const card = goldenCard('events_card_more_blocks');
  change((id) => component(card, id), card);
  return card;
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
    // Its text is exactly at the limit, in each field of the newer blocks: one character more is over.
    ['one character over the limit of a card with text in every newer field', () => {
      const fullest = actions.cases.find((entry) => entry.name === 'text_at_the_limit_of_8000');
      const card = JSON.parse(JSON.stringify(fullest?.card)) as Card;
      component(card, 'send').label = 'Send!';
      return card;
    }],
    ['a second primary button', () =>
      newerCard((block) => {
        block('blue_green_go').variant = 'primary';
      })],
  ])('%s: the tool row keeps its text version', (_name, make) => {
    const card = make();

    expect(decodeCard(card)).toBeUndefined();
    const inbound = decodeChatInbound(toolFrame(card));
    const event = inbound?.kind === 'frame' && inbound.frame.t === 'events' ? inbound.frame.events[0] : undefined;
    const item = event?.type === 'item' ? event.item : undefined;
    expect(item?.type).toBe('tool');
    // `null`, not `undefined`: a card object it cannot draw is still part of the answer, not a step.
    expect(item?.type === 'tool' ? [item.card, item.content[0]] : null).toEqual([
      typeof card === 'object' ? null : undefined,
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

const NEWER_IDS = [
  'root',
  'ready',
  'compare',
  'plans',
  'canary',
  'canary_text',
  'canary_ready',
  'blue_green',
  'blue_green_text',
  'blue_green_go',
  'share',
  'start',
  'regions',
  'budget',
  'notes',
  'go',
];
const withoutNewer = (...ids: string[]) => NEWER_IDS.filter((id) => !ids.includes(id));
const TABS_IDS = NEWER_IDS.slice(3, 10);
const NEWER_LINES = [
  'Start the rollout',
  'Share of users in %: 25',
  'Start: 2027-01-15T09:30',
  'Regions: US East, Frankfurt',
  'Notes: Watch the error rate. Stop at 1%.',
];
const withoutLine = (label: string) => NEWER_LINES.filter((line) => !line.startsWith(`${label}:`));

describe('decodeCard — the newer blocks and options', () => {
  it.each<[string, Card, string[], string[]]>([
    ['the golden card', newerCard(), NEWER_IDS, NEWER_LINES],
    [
      'a slider whose steps do not divide its range',
      newerCard((block) => (block('share').steps = 7)),
      withoutNewer('share'),
      withoutLine('Share of users in %'),
    ],
    [
      'a slider over 100 wide without steps',
      newerCard((block) => {
        block('share').max = 101;
        delete block('share').steps;
      }),
      withoutNewer('share'),
      withoutLine('Share of users in %'),
    ],
    [
      'a slider with an end that is no whole number',
      newerCard((block) => (block('share').min = 0.5)),
      withoutNewer('share'),
      withoutLine('Share of users in %'),
    ],
    [
      'an input for neither a date nor a time',
      newerCard((block) => Object.assign(block('start'), { enableDate: false, enableTime: false })),
      withoutNewer('start'),
      withoutLine('Start'),
    ],
    [
      'more than 12 options without a search field',
      newerCard((block) => (block('regions').filterable = false)),
      withoutNewer('regions'),
      withoutLine('Regions'),
    ],
    ['a progress over 100', newerCard((block) => (block('ready').percent = 101)), withoutNewer('ready'), NEWER_LINES],
    [
      'a table row with a cell too few',
      newerCard((block) => (block('compare').rows as string[][])[2]?.pop()),
      withoutNewer('compare'),
      NEWER_LINES,
    ],
    [
      'a table with a blank header',
      newerCard((block) => ((block('compare').columns as string[])[1] = ' ')),
      withoutNewer('compare'),
      NEWER_LINES,
    ],
    [
      'a Tabs with one tab, with the blocks under it',
      newerCard((block) => (block('plans').tabs as unknown[]).pop()),
      withoutNewer(...TABS_IDS),
      NEWER_LINES,
    ],
    [
      'a tab whose block is left out',
      newerCard((block) => (block('canary').children = [])),
      withoutNewer('canary', 'canary_text', 'canary_ready'),
      NEWER_LINES,
    ],
    // A tap would send a value the user does not see.
    [
      'an input and a Tabs under a tab, at any depth',
      newerCard((block, card) => {
        block('canary').children?.push('box', 'inner');
        card.components.push(
          { id: 'box', component: 'Card', child: 'ask' },
          { id: 'ask', component: 'CheckBox', label: 'Hidden', value: { '@path': '/ask' } },
          { id: 'inner', component: 'Tabs', tabs: [{ title: 'A', child: 'line' }, { title: 'B', child: 'line2' }] },
          { id: 'line', component: 'Divider' },
          { id: 'line2', component: 'Divider' },
        );
      }),
      [...NEWER_IDS.slice(0, 7), 'box', ...NEWER_IDS.slice(7)],
      NEWER_LINES,
    ],
  ])('%s', (_name, raw, drawn, lines) => {
    const card = decodeCard(raw);

    expect(drawnIds(card)).toEqual(drawn);
    expect(card === undefined ? null : actionMessage(card, 'go', {})).toBe(lines.join('\n'));
  });

  it.each([
    ['a URL', 'See https://example.com'],
    ['a hidden character that reorders the text', 'Cancel \u202eteleD'],
    ['a line break', 'Two\nlines'],
  ])('refuses %s in every newer text field', (_name, text) => {
    const left: [string, (block: (id: string) => Component) => void, string[]][] = [
      ['Slider label', (block) => (block('share').label = text), ['share']],
      ['DateTimeInput label', (block) => (block('start').label = text), ['start']],
      ['Progress label', (block) => (block('ready').label = text), ['ready']],
      ['header', (block) => ((block('compare').columns as string[])[0] = text), ['compare']],
      ['cell', (block) => (((block('compare').rows as string[][])[1] ?? [])[1] = text), ['compare']],
      ['tab title', (block) => (((block('plans').tabs as { title: string }[])[1] ?? { title: '' }).title = text), TABS_IDS],
    ];
    for (const [field, change, out] of left) {
      expect(drawnIds(decodeCard(newerCard(change))), field).toEqual(withoutNewer(...out));
    }
    // A hint is not worth the field: only the hint goes.
    const hint = decodeCard(newerCard((block) => (block('budget').placeholder = text)));
    expect(drawnIds(hint)).toEqual(NEWER_IDS);
    expect(hint?.blocks.get('budget')).toMatchObject({ variant: 'number', placeholder: undefined });
  });

  it('takes the default of a fixed value it does not know', () => {
    const card = decodeCard(
      newerCard((block) => {
        block('regions').displayStyle = 'dropdown';
        block('budget').variant = 'obscured';
        block('go').variant = 'borderless';
        block('ready').tone = 'great';
      }),
    );

    expect(card?.blocks.get('regions')).toMatchObject({ displayStyle: 'checkbox' });
    expect(card?.blocks.get('budget')).toMatchObject({ variant: 'shortText' });
    expect(card?.blocks.get('go')).toMatchObject({ variant: 'default' });
    expect(card?.blocks.get('ready')).toMatchObject({ tone: 'neutral' });
  });

  it.each<[string, Record<string, unknown>, unknown[]]>([
    [
      'values that fit',
      { share: 100, start: '2028-02-29T00:00', budget: '-2.50', notes: 'One\ntwo' },
      [100, '2028-02-29T00:00', [], '-2.50', 'One\ntwo'],
    ],
    [
      'a number between two stops, a day that does not exist, no decimal number and a URL',
      { share: 27, start: '2027-02-29T09:30', budget: '2,5', notes: 'One\nhttps://example.com' },
      [0, '', [], '', ''],
    ],
    [
      'a number past the end, a date with no time, a number that is no text',
      { share: 105, start: '2027-01-15', budget: 5, notes: 'x'.repeat(2001) },
      [0, '', [], '', ''],
    ],
  ])('starts the inputs only from values they can hold: %s', (_name, dataModel, starts) => {
    const card = decodeCard({ ...newerCard(), dataModel });

    expect(card?.inputs.map((input) => input.start)).toEqual(starts);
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
