/**
 * Rich-answer cards (PROTOCOL.md, "Rich answers (cards)"): the `card` of a
 * chat `tool` item, decoded once into a tree the renderer walks, and the
 * message a tap on one of its buttons sends.
 *
 * A card is model output that the PC agent has checked; this is the client's
 * own guard, so it enforces the protocol limits again. What fails decides what
 * is left out, the same on every client:
 *
 * - another `version` or `catalogId`, a block this client does not know, no
 *   `root`, or a card over a size, count or text limit: no card at all, and
 *   the item shows as a tool row with its text version;
 * - a component that does not parse on its own, a second component with an id
 *   already used, a second input on a path already used, or an input or a Tabs
 *   under a Tabs: that component, and the blocks under it;
 * - a child that names no component, a second parent, a cycle or a node deeper
 *   than {@link MAX_DEPTH} levels: that child;
 * - a block that no container names: that block.
 *
 * A tap sends only the inputs that are drawn, so the message matches what the
 * user sees.
 *
 * Keys this client does not know are ignored everywhere: a newer agent can add
 * some. The card holds text only: nothing here builds a link or HTML.
 */
import { z } from 'zod';
import { codePointLength as codePoints } from '../../protocol/dto/customAgentTypes';

export const CARD_VERSION = '1.0';
export const CARD_CATALOG_ID = 'mobaide.com:cards.v1';
const ROOT_ID = 'root';

/** Of the card as compact JSON in UTF-8. */
const MAX_CARD_BYTES = 32 * 1024;
const MAX_COMPONENTS = 60;
/** The root is level 1. */
export const MAX_DEPTH = 8;
const MAX_CHILDREN = 20;
const MAX_BUTTONS = 4;
const MAX_PRIMARY_BUTTONS = 1;
const MAX_LABEL = 120;
/** The text of a Tag and of a Stat, and the title of a tab. */
const MAX_SHORT_TEXT = 40;
const MAX_TEXT_BLOCK = 2000;
const MAX_TOTAL_TEXT = 8000;
const MAX_TITLE = 80;
const MIN_OPTIONS = 2;
const MAX_OPTIONS = 12;
const MAX_FILTERABLE_OPTIONS = 30;
const MAX_FIELD_VALUE = 500;
const MAX_LONG_FIELD_VALUE = 2000;
/** The stops of a Slider after the first one. */
const MAX_STEPS = 100;
const MAX_SLIDER_NUMBER = 1_000_000_000;
const MIN_TABS = 2;
const MAX_TABS = 6;
const MIN_COLUMNS = 2;
const MAX_COLUMNS = 5;
const MAX_ROWS = 15;
/** Of a header and of a cell of a Table. */
const MAX_CELL = 80;
/** Of a component id, a path name and an option value. */
const MAX_NAME = 64;
/** Of the message a tap sends. */
const MAX_MESSAGE = 4000;

export const CARD_ICONS = [
  'add',
  'arrowForward',
  'attachFile',
  'check',
  'close',
  'delete',
  'download',
  'edit',
  'error',
  'folder',
  'help',
  'info',
  'lock',
  'play',
  'refresh',
  'search',
  'settings',
  'star',
  'stop',
  'warning',
] as const;
export type CardIconName = (typeof CARD_ICONS)[number];

const TONES = ['neutral', 'ok', 'warn', 'bad'] as const;
export type CardTone = (typeof TONES)[number];

/**
 * The characters the PC agent's checker refuses: control characters but tab
 * and line breaks, the Unicode line separators, the bidi overrides and
 * isolates (they can reorder the words on a button), lone surrogates and the
 * invisible tag characters.
 */
// eslint-disable-next-line no-control-regex -- matching control characters is the point.
const UNSAFE = /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f\u2028-\u202e\u2066-\u2069\ud800-\udfff\u{e0000}-\u{e007f}]/u;
const LINE_BREAK = /\r\n|\r|\n/g;
/** What the checker takes for a URL, once the invisible format marks are out of the text. */
const URL_TEXT =
  /[a-z][a-z0-9+.-]{1,31}:\/\/|(?:^|[^a-z])(?:www\.[a-z0-9-]|(?:mailto|javascript|vbscript):\S|data:[a-z]+\/[a-z0-9.+-]+[;,])/i;
const FORMAT_MARKS = /\p{Cf}/gu;
const DECIMAL = /^-?[0-9]+(?:\.[0-9]+)?$/;
const DATE = /^([0-9]{4})-([0-9]{2})-([0-9]{2})$/;
const TIME = /^(?:[01][0-9]|2[0-3]):[0-5][0-9]$/;

function hasUrl(text: string): boolean {
  return URL_TEXT.test(text.replace(FORMAT_MARKS, ''));
}

function isDate(text: string): boolean {
  const parts = DATE.exec(text);
  if (parts === null) return false;
  const [year, month, day] = parts.slice(1).map(Number) as [number, number, number];
  if (year < 1 || month < 1 || month > 12 || day < 1) return false;
  const leap = year % 4 === 0 && (year % 100 !== 0 || year % 400 === 0);
  const days = month === 2 ? (leap ? 29 : 28) : [4, 6, 9, 11].includes(month) ? 30 : 31;
  return day <= days;
}

/** `text` cut to its first `max` code points. */
function cutToCodePoints(text: string, max: number): string {
  if (text.length <= max) return text;
  let count = 0;
  let end = 0;
  for (const point of text) {
    if (count === max) break;
    count += 1;
    end += point.length;
  }
  return text.slice(0, end);
}

/**
 * Text of at most `max` code points with none of the {@link UNSAFE}
 * characters, and visible unless `blank` is set.
 */
function shownText(max: number, oneLine: boolean, blank = false) {
  // The unit bound first: it keeps the count below cheap on any input.
  return z
    .string()
    .max(max * 2)
    .refine(
      (value) =>
        (blank || value.trim() !== '') &&
        codePoints(value) <= max &&
        !UNSAFE.test(value) &&
        !(oneLine && /[\r\n]/.test(value)),
    );
}

const title = shownText(MAX_TITLE, true);
const label = shownText(MAX_LABEL, true);
const shortText = shownText(MAX_SHORT_TEXT, true);
/**
 * Without a URL, as the checker asks of every text. The blocks of the first
 * catalog do not use it: they draw a URL as plain text.
 */
const withoutUrl = (text: z.ZodString) => text.refine((value) => !hasUrl(value));
const plainLabel = withoutUrl(label);
const name = z.string().min(1).max(MAX_NAME);
const children = z.array(name).min(1).max(MAX_CHILDREN);

/** `{"@path": "/name"}` → `name`: where an input keeps its value. */
const binding = z
  .object({ '@path': z.string().max(MAX_NAME + 1) })
  .transform((ref) => (ref['@path'].startsWith('/') ? ref['@path'].slice(1) : ''))
  .pipe(name);

/** A bad `@accessibility` is dropped, not the component it describes. */
const accessibility = z
  .object({
    label: label.optional().catch(undefined),
    description: label.optional().catch(undefined),
  })
  .optional()
  .catch(undefined);

const tone = z.enum(TONES).catch('neutral');

const base = { id: name, '@accessibility': accessibility };

const textBlock = z.object({
  ...base,
  component: z.literal('Text'),
  text: shownText(MAX_TEXT_BLOCK, false),
  variant: z.enum(['body', 'caption']).catch('body'),
});
const headingBlock = z.object({
  ...base,
  component: z.literal('Heading'),
  text: label,
  level: z.union([z.literal(1), z.literal(2), z.literal(3)]).catch(2),
});
const rowBlock = z.object({ ...base, component: z.literal('Row'), children });
const columnBlock = z.object({ ...base, component: z.literal('Column'), children });
const listBlock = z.object({ ...base, component: z.literal('List'), children });
const cardBlock = z.object({ ...base, component: z.literal('Card'), child: name });
const dividerBlock = z.object({ ...base, component: z.literal('Divider') });
/** Any name: one this client has no icon for draws nothing. `svgPath` is never read. */
const iconBlock = z.object({ ...base, component: z.literal('Icon'), name: z.string().max(MAX_NAME) });
const buttonBlock = z.object({
  ...base,
  component: z.literal('Button'),
  label,
  variant: z.enum(['default', 'primary']).catch('default'),
});
const optionSchema = z.object({ label, value: name });
const choicePickerBlock = z
  .object({
    ...base,
    component: z.literal('ChoicePicker'),
    label,
    variant: z.enum(['mutuallyExclusive', 'multipleSelection']).catch('mutuallyExclusive'),
    displayStyle: z.enum(['checkbox', 'chips']).catch('checkbox'),
    filterable: z.boolean().catch(false),
    options: z
      .array(optionSchema)
      .min(MIN_OPTIONS)
      .max(MAX_FILTERABLE_OPTIONS)
      .refine(
        (options) =>
          new Set(options.map((option) => option.value)).size === options.length &&
          new Set(options.map((option) => option.label)).size === options.length,
      ),
    value: binding,
  })
  .refine((block) => block.filterable || block.options.length <= MAX_OPTIONS);
const checkBoxBlock = z.object({ ...base, component: z.literal('CheckBox'), label, value: binding });
const textFieldBlock = z.object({
  ...base,
  component: z.literal('TextField'),
  label,
  variant: z.enum(['shortText', 'longText', 'number']).catch('shortText'),
  /** A hint in the empty field: never a value, never sent. A bad one is dropped. */
  placeholder: plainLabel.optional().catch(undefined),
  value: binding,
});
const sliderNumber = z.number().int().min(-MAX_SLIDER_NUMBER).max(MAX_SLIDER_NUMBER);
const sliderBlock = z
  .object({
    ...base,
    component: z.literal('Slider'),
    label: plainLabel,
    min: sliderNumber.default(0),
    max: sliderNumber,
    /** The number of equal parts between the ends; without it every whole number is a stop. */
    steps: z.number().int().min(1).max(MAX_STEPS).optional(),
    value: binding,
  })
  .refine(({ min, max, steps }) => {
    const width = max - min;
    return width > 0 && (steps === undefined ? width <= MAX_STEPS : width % steps === 0);
  });
const dateTimeBlock = z
  .object({
    ...base,
    component: z.literal('DateTimeInput'),
    label: plainLabel,
    enableDate: z.boolean().catch(false),
    enableTime: z.boolean().catch(false),
    value: binding,
  })
  .refine((block) => block.enableDate || block.enableTime);
const tabsBlock = z.object({
  ...base,
  component: z.literal('Tabs'),
  tabs: z.array(z.object({ title: withoutUrl(shortText), child: name })).min(MIN_TABS).max(MAX_TABS),
});
const progressBlock = z.object({
  ...base,
  component: z.literal('Progress'),
  label: plainLabel,
  percent: z.number().int().min(0).max(100),
  tone,
});
const tableBlock = z
  .object({
    ...base,
    component: z.literal('Table'),
    columns: z.array(withoutUrl(shownText(MAX_CELL, true))).min(MIN_COLUMNS).max(MAX_COLUMNS),
    rows: z.array(z.array(withoutUrl(shownText(MAX_CELL, true, true)))).min(1).max(MAX_ROWS),
  })
  .refine(({ columns, rows }) => rows.every((row) => row.length === columns.length));
const statBlock = z.object({ ...base, component: z.literal('Stat'), text: shortText, label, tone });
const tagBlock = z.object({ ...base, component: z.literal('Tag'), text: shortText, tone });

const blockSchema = z.discriminatedUnion('component', [
  textBlock,
  headingBlock,
  rowBlock,
  columnBlock,
  listBlock,
  cardBlock,
  dividerBlock,
  iconBlock,
  buttonBlock,
  choicePickerBlock,
  checkBoxBlock,
  textFieldBlock,
  statBlock,
  tagBlock,
  sliderBlock,
  dateTimeBlock,
  tabsBlock,
  progressBlock,
  tableBlock,
]);

export type CardBlock = z.infer<typeof blockSchema>;
export type CardBlockName = CardBlock['component'];
export type ButtonBlock = z.infer<typeof buttonBlock>;
export type ChoicePickerBlock = z.infer<typeof choicePickerBlock>;
export type TextFieldBlock = z.infer<typeof textFieldBlock>;
export type SliderBlock = z.infer<typeof sliderBlock>;
export type DateTimeBlock = z.infer<typeof dateTimeBlock>;
export type TabsBlock = z.infer<typeof tabsBlock>;
export type TableBlock = z.infer<typeof tableBlock>;

const BLOCK_NAMES: ReadonlySet<string> = new Set<CardBlockName>([
  'Text',
  'Heading',
  'Row',
  'Column',
  'List',
  'Card',
  'Divider',
  'Icon',
  'Button',
  'ChoicePicker',
  'CheckBox',
  'TextField',
  'Stat',
  'Tag',
  'Slider',
  'DateTimeInput',
  'Tabs',
  'Progress',
  'Table',
]);

/** Characters the user can type into a field. */
export function fieldLimit(block: TextFieldBlock): number {
  return block.variant === 'longText' ? MAX_LONG_FIELD_VALUE : MAX_FIELD_VALUE;
}

/**
 * `next`, an edit of `old`, cut to `limit` code points: what was put in loses
 * its end, the text around it stays. `caret` is an offset into `next`; the
 * returned one is the same place in the cut text.
 */
export function fitFieldText(
  old: string,
  next: string,
  caret: number,
  limit: number,
): { text: string; caret: number } {
  const from = [...old];
  const to = [...next];
  const over = to.length - limit;
  if (over <= 0) return { text: next, caret };
  let head = 0;
  while (head < from.length && from[head] === to[head]) head += 1;
  let tail = 0;
  while (tail < from.length && from.at(-1 - tail) === to.at(-1 - tail)) tail += 1;
  // Among equal characters the edit fits in several places: take the one that ends at the caret.
  const at = codePoints(next.slice(0, caret));
  const start = Math.min(head, Math.max(at - (to.length - from.length), from.length - tail));
  const end = to.length - Math.min(tail, from.length - start);
  const cut = end - over;
  const before = to.slice(0, cut);
  const after = to.slice(end);
  const kept = [...before, ...after];
  return {
    text: kept.join(''),
    caret: kept.slice(0, Math.min(at, cut) + Math.max(at - end, 0)).join('').length,
  };
}

/** The distance between two stops of a Slider. */
export function sliderStep({ min, max, steps }: SliderBlock): number {
  return steps === undefined ? 1 : (max - min) / steps;
}

/** `value` when it is a stop of the Slider, else the lowest one. */
export function sliderValue(block: SliderBlock, value: unknown): number {
  const isStop =
    typeof value === 'number' &&
    value >= block.min &&
    value <= block.max &&
    (value - block.min) % sliderStep(block) === 0;
  return isStop ? value : block.min;
}

/** `value` when it is in the one form of the input's flags and names a real date, else empty. */
export function dateTimeValue(block: DateTimeBlock, value: unknown): string {
  if (typeof value !== 'string') return '';
  const split = value.indexOf('T');
  const valid =
    block.enableDate && block.enableTime
      ? isDate(value.slice(0, Math.max(split, 0))) && TIME.test(value.slice(split + 1))
      : block.enableDate
        ? isDate(value)
        : TIME.test(value);
  return valid ? value : '';
}

export interface CardNode {
  block: CardBlock;
  /** The children that are drawn, in order; empty for a block that holds none. */
  children: readonly CardNode[];
}

/** What a tap reports about one input. */
export type CardInput =
  | { kind: 'checkbox'; path: string; label: string; start: boolean }
  | { kind: 'text'; path: string; label: string; start: string }
  | { kind: 'slider'; path: string; label: string; start: number; block: SliderBlock }
  | { kind: 'dateTime'; path: string; label: string; start: string; block: DateTimeBlock }
  | { kind: 'choice'; path: string; label: string; start: readonly string[]; block: ChoicePickerBlock };

export interface RichCard {
  title: string;
  root: CardNode;
  /** The inputs that are drawn, in tree order: depth first from the root, children in order. */
  inputs: readonly CardInput[];
  /** The drawn components by id. */
  blocks: ReadonlyMap<string, CardBlock>;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/** Bytes of `value` as compact JSON in UTF-8, or `Infinity` when it is no JSON. */
function jsonBytes(value: unknown): number {
  let json: string;
  try {
    json = JSON.stringify(value);
  } catch {
    return Number.POSITIVE_INFINITY;
  }
  // UTF-8 never takes fewer bytes than UTF-16 units: a long string is over without encoding it.
  if (json.length > MAX_CARD_BYTES) return json.length;
  return new TextEncoder().encode(json).length;
}

function childIds(block: CardBlock): readonly string[] {
  switch (block.component) {
    case 'Row':
    case 'Column':
    case 'List':
      return block.children;
    case 'Card':
      return [block.child];
    case 'Tabs':
      return block.tabs.map((tab) => tab.child);
    default:
      return [];
  }
}

/** Characters of text the card shows, counted as the PC agent's checker counts them. */
function textSize(block: CardBlock): number {
  let size = 0;
  switch (block.component) {
    case 'Text':
    case 'Heading':
    case 'Tag':
      size += codePoints(block.text);
      break;
    case 'Stat':
      size += codePoints(block.text) + codePoints(block.label);
      break;
    case 'Button':
    case 'CheckBox':
    case 'Slider':
    case 'DateTimeInput':
    case 'Progress':
      size += codePoints(block.label);
      break;
    case 'TextField':
      size += codePoints(block.label) + codePoints(block.placeholder ?? '');
      break;
    case 'Tabs':
      for (const tab of block.tabs) size += codePoints(tab.title);
      break;
    case 'Table':
      for (const cell of [...block.columns, ...block.rows.flat()]) size += codePoints(cell);
      break;
    case 'ChoicePicker':
      size += codePoints(block.label);
      for (const option of block.options) size += codePoints(option.label);
      break;
    default:
      break;
  }
  const a11y = block['@accessibility'];
  if (a11y !== undefined) {
    size += codePoints(a11y.label ?? '') + codePoints(a11y.description ?? '');
  }
  return size;
}

/** The path an input block is bound to, or `null` for a block that is no input. */
function inputPath(block: CardBlock): string | null {
  switch (block.component) {
    case 'CheckBox':
    case 'TextField':
    case 'ChoicePicker':
    case 'Slider':
    case 'DateTimeInput':
      return block.value;
    default:
      return null;
  }
}

/** The start value an input gets from `dataModel`, or its empty value. */
function startInput(block: CardBlock, dataModel: Record<string, unknown>): CardInput | null {
  switch (block.component) {
    case 'CheckBox': {
      const raw = dataModel[block.value];
      return { kind: 'checkbox', path: block.value, label: block.label, start: raw === true };
    }
    case 'TextField': {
      const raw = dataModel[block.value];
      const fits =
        typeof raw === 'string' &&
        codePoints(raw) <= fieldLimit(block) &&
        !UNSAFE.test(raw) &&
        !hasUrl(raw) &&
        (block.variant !== 'number' || DECIMAL.test(raw));
      const start = !fits ? '' : block.variant === 'longText' ? raw : raw.replace(LINE_BREAK, ' ');
      return { kind: 'text', path: block.value, label: block.label, start };
    }
    case 'Slider': {
      const start = sliderValue(block, dataModel[block.value]);
      return { kind: 'slider', path: block.value, label: block.label, start, block };
    }
    case 'DateTimeInput': {
      const start = dateTimeValue(block, dataModel[block.value]);
      return { kind: 'dateTime', path: block.value, label: block.label, start, block };
    }
    case 'ChoicePicker': {
      const raw = dataModel[block.value];
      const known = new Set(block.options.map((option) => option.value));
      const chosen = Array.isArray(raw)
        ? [...new Set(raw.filter((value): value is string => typeof value === 'string' && known.has(value)))]
        : [];
      const start = block.variant === 'mutuallyExclusive' ? chosen.slice(0, 1) : chosen;
      return { kind: 'choice', path: block.value, label: block.label, start, block };
    }
    default:
      return null;
  }
}

/**
 * The `card` of a tool item as a tree to draw, or `undefined` when it must
 * not be drawn: the item then shows its text version.
 */
export function decodeCard(raw: unknown): RichCard | undefined {
  if (!isRecord(raw)) return undefined;
  if (raw.version !== CARD_VERSION || raw.catalogId !== CARD_CATALOG_ID) return undefined;
  if (jsonBytes(raw) > MAX_CARD_BYTES) return undefined;
  const parsedTitle = title.safeParse(raw.title);
  if (!parsedTitle.success) return undefined;
  const components = raw.components;
  if (!Array.isArray(components) || components.length === 0 || components.length > MAX_COMPONENTS) {
    return undefined;
  }

  const blocks = new Map<string, CardBlock>();
  let buttons = 0;
  let primaryButtons = 0;
  let text = 0;
  for (const entry of components) {
    if (isRecord(entry) && typeof entry.component === 'string' && !BLOCK_NAMES.has(entry.component)) {
      return undefined;
    }
    const parsed = blockSchema.safeParse(entry);
    if (!parsed.success || blocks.has(parsed.data.id)) continue;
    blocks.set(parsed.data.id, parsed.data);
    if (parsed.data.component === 'Button') {
      buttons += 1;
      if (parsed.data.variant === 'primary') primaryButtons += 1;
    }
    text += textSize(parsed.data);
  }
  const dataModel = isRecord(raw.dataModel) ? raw.dataModel : {};
  for (const value of Object.values(dataModel)) {
    if (typeof value === 'string') text += codePoints(value);
  }
  if (buttons > MAX_BUTTONS || primaryButtons > MAX_PRIMARY_BUTTONS || text > MAX_TOTAL_TEXT) return undefined;

  const rootBlock = blocks.get(ROOT_ID);
  if (rootBlock === undefined) return undefined;
  const drawn = new Map<string, CardBlock>();
  const inputs: CardInput[] = [];
  const paths = new Set<string>();
  const build = (block: CardBlock, depth: number, inTabs: boolean): CardNode => {
    drawn.set(block.id, block);
    const input = startInput(block, dataModel);
    if (input !== null) {
      paths.add(input.path);
      inputs.push(input);
    }
    const nodes: CardNode[] = [];
    const underTabs = inTabs || block.component === 'Tabs';
    if (depth < MAX_DEPTH) {
      for (const id of childIds(block)) {
        const child = blocks.get(id);
        // A missing child, a second parent or a cycle: the id is unknown or drawn.
        if (child === undefined || drawn.has(id)) continue;
        const path = inputPath(child);
        if (path !== null && paths.has(path)) continue;
        // A tap sends what the user sees, and only one tab is seen at a time.
        if (underTabs && (path !== null || child.component === 'Tabs')) continue;
        nodes.push(build(child, depth + 1, underTabs));
      }
    }
    return { block, children: nodes };
  };
  const root = build(rootBlock, 1, false);
  // A root whose every child was left out would draw an empty frame.
  if (root.children.length === 0 && childIds(rootBlock).length > 0) return undefined;
  return { title: parsedTitle.data, root, inputs, blocks: drawn };
}

/** `value` as the input it belongs to holds it; anything else reads as the empty value. */
function inputText(input: CardInput, value: unknown): string | null {
  switch (input.kind) {
    case 'checkbox':
      return value === true ? 'Yes' : 'No';
    case 'text': {
      const line = typeof value === 'string' ? value.replace(LINE_BREAK, ' ').trim() : '';
      return line === '' ? null : line;
    }
    case 'slider':
      return String(sliderValue(input.block, value));
    case 'dateTime': {
      const text = dateTimeValue(input.block, value);
      return text === '' ? null : text;
    }
    case 'choice': {
      const chosen = new Set(Array.isArray(value) ? (value as unknown[]) : []);
      const labels = input.block.options
        .filter((option) => chosen.has(option.value))
        .map((option) => option.label);
      return labels.length === 0 ? 'None' : labels.join(', ');
    }
  }
}

/**
 * The text of the `prompt` a tap on the Button `buttonId` sends (PROTOCOL.md,
 * "Action message rule"): its label, then `<label>: <value>` for each input in
 * tree order. `values` holds what the user changed, by path name; an input it
 * does not name keeps its start value. `null` when no drawn Button has that id.
 */
export function actionMessage(
  card: RichCard,
  buttonId: string,
  values: Readonly<Record<string, unknown>>,
): string | null {
  const button = card.blocks.get(buttonId);
  if (button?.component !== 'Button') return null;
  const lines = [button.label];
  for (const input of card.inputs) {
    const value = Object.hasOwn(values, input.path) ? values[input.path] : input.start;
    const shown = inputText(input, value);
    if (shown !== null) lines.push(`${input.label}: ${shown}`);
  }
  return cutToCodePoints(lines.join('\n'), MAX_MESSAGE);
}
