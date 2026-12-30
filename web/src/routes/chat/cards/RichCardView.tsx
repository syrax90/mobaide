import {
  memo,
  useId,
  useMemo,
  useRef,
  useState,
  type ChangeEvent,
  type CompositionEvent,
  type KeyboardEvent,
  type ReactNode,
} from 'react';
import type { ChatResult } from '../../../chat/chatModel';
import type { ToolItem } from '../../../chat/chatWire';
import {
  actionMessage,
  dateTimeValue,
  fieldLimit,
  fitFieldText,
  sliderStep,
  sliderValue,
  type CardBlock,
  type CardInput,
  type CardNode,
  type ChoicePickerBlock,
  type DateTimeBlock,
  type RichCard,
  type SliderBlock,
  type TableBlock,
  type TabsBlock,
  type TextFieldBlock,
} from '../../../chat/cards/cardModel';
import { useToastStore } from '../../../stores/toastStore';
import { copyText } from '../copyText';
import { toastFailure } from '../DockPanels';
import { Markdown } from '../Markdown';
import { CardIcon } from './CardIcons';

/** What every block of one card shares while it is drawn. */
interface CardScope {
  /** Unique per drawn card: radio groups and description ids hang off it. */
  idPrefix: string;
  /** Each input's value by path name: what the user changed, else the start value. */
  valueOf: (path: string) => unknown;
  setValue: (path: string, value: unknown) => void;
  /** The id of the block that a Tabs shows, once the user has picked one. */
  shownTab: (tabsId: string) => string | undefined;
  showTab: (tabsId: string, childId: string) => void;
  /** A tap was sent, or there is nothing to send it with. */
  locked: boolean;
  onPress: (buttonId: string) => void;
}

function a11yOf(block: CardBlock) {
  return block['@accessibility'];
}

function descriptionId(scope: CardScope, block: CardBlock): string | undefined {
  return a11yOf(block)?.description === undefined ? undefined : `${scope.idPrefix}-${block.id}-desc`;
}

/** The block's `@accessibility` description, read by screen readers only. */
function Description({ scope, block }: { scope: CardScope; block: CardBlock }) {
  const description = a11yOf(block)?.description;
  if (description === undefined) return null;
  return (
    <span className="visually-hidden" id={descriptionId(scope, block)}>
      {description}
    </span>
  );
}

/** Visible text that an `@accessibility` label replaces for screen readers. */
function Spoken({
  block,
  wrapper = 'span',
  children,
}: {
  block: CardBlock;
  /** `div` around block content such as Markdown. */
  wrapper?: 'span' | 'div';
  children: ReactNode;
}) {
  const label = a11yOf(block)?.label;
  if (label === undefined) return <>{children}</>;
  const Hidden = wrapper;
  return (
    <>
      <Hidden aria-hidden="true">{children}</Hidden>
      <span className="visually-hidden">{label}</span>
    </>
  );
}

function ChildNodes({ nodes, scope }: { nodes: readonly CardNode[]; scope: CardScope }) {
  return (
    <>
      {nodes.map((child) => (
        <BlockView key={child.block.id} node={child} scope={scope} />
      ))}
    </>
  );
}

/** A container labelled through `@accessibility` becomes a named group. */
function groupProps(block: CardBlock) {
  const label = a11yOf(block)?.label;
  return label === undefined ? {} : { role: 'group', 'aria-label': label };
}

function FieldView({ block, scope }: { block: TextFieldBlock; scope: CardScope }) {
  const raw = scope.valueOf(block.value);
  const value = typeof raw === 'string' ? raw : '';
  /** The text before the word that an input method composes now. */
  const composedFrom = useRef<string | null>(null);
  // Not `maxLength`: it counts UTF-16 units, and the card limits count code points.
  const takeEdit = (field: HTMLInputElement | HTMLTextAreaElement, old: string) => {
    const typed = field.value;
    const fitted = fitFieldText(old, typed, field.selectionEnd ?? typed.length, fieldLimit(block));
    if (fitted.text !== typed) {
      // Set here, because React would move the caret to the end.
      field.value = fitted.text;
      field.setSelectionRange(fitted.caret, fitted.caret);
    }
    scope.setValue(block.value, fitted.text);
  };
  const shared = {
    className: 'field-input',
    value,
    placeholder: block.placeholder,
    disabled: scope.locked,
    onChange: (event: ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => {
      // A cut inside a composition would break its word, so the end of it cuts.
      if (composedFrom.current === null) takeEdit(event.target, value);
      else scope.setValue(block.value, event.target.value);
    },
    onCompositionStart: () => {
      composedFrom.current = value;
    },
    onCompositionEnd: (event: CompositionEvent<HTMLInputElement | HTMLTextAreaElement>) => {
      const old = composedFrom.current ?? value;
      composedFrom.current = null;
      takeEdit(event.currentTarget, old);
    },
    'aria-label': a11yOf(block)?.label,
    'aria-describedby': descriptionId(scope, block),
  };
  return (
    <>
      <label className="card-field">
        <span className="card-field-label">{block.label}</span>
        {block.variant === 'longText' ? (
          <textarea {...shared} rows={4} />
        ) : (
          <input
            {...shared}
            type="text"
            // Not `type="number"`: it drops what it cannot read, and the text is sent as typed.
            inputMode={block.variant === 'number' ? 'decimal' : undefined}
          />
        )}
      </label>
      <Description scope={scope} block={block} />
    </>
  );
}

function SliderView({ block, scope }: { block: SliderBlock; scope: CardScope }) {
  const value = sliderValue(block, scope.valueOf(block.value));
  const pressedAt = useRef(value);
  return (
    <>
      <label className="card-field">
        <span className="card-field-label card-figure-row">
          <span>{block.label}</span>
          <span className="card-figure">{value}</span>
        </span>
        <input
          type="range"
          className="card-slider"
          min={block.min}
          max={block.max}
          step={sliderStep(block)}
          value={value}
          disabled={scope.locked}
          // The label above also holds the number, which a slider says itself.
          aria-label={a11yOf(block)?.label ?? block.label}
          aria-describedby={descriptionId(scope, block)}
          onPointerDown={() => {
            pressedAt.current = value;
          }}
          // A touch sets the value at once; the browser cancels it when it turns out to be a scroll.
          onPointerCancel={() => {
            scope.setValue(block.value, pressedAt.current);
          }}
          onChange={(event) => {
            scope.setValue(block.value, event.target.valueAsNumber);
          }}
        />
      </label>
      <Description scope={scope} block={block} />
    </>
  );
}

function DateTimeView({ block, scope }: { block: DateTimeBlock; scope: CardScope }) {
  const type = !block.enableTime ? 'date' : block.enableDate ? 'datetime-local' : 'time';
  // It keeps the year to four digits while the user types.
  const max = { date: '9999-12-31', 'datetime-local': '9999-12-31T23:59', time: undefined }[type];
  return (
    <>
      <label className="card-field">
        <span className="card-field-label">{block.label}</span>
        <input
          type={type}
          className="field-input card-date-time"
          max={max}
          value={dateTimeValue(block, scope.valueOf(block.value))}
          disabled={scope.locked}
          aria-label={a11yOf(block)?.label}
          aria-describedby={descriptionId(scope, block)}
          onChange={(event) => {
            scope.setValue(block.value, event.target.value);
          }}
        />
      </label>
      <Description scope={scope} block={block} />
    </>
  );
}

function ChoicesView({ block, scope }: { block: ChoicePickerBlock; scope: CardScope }) {
  const [filter, setFilter] = useState('');
  const raw = scope.valueOf(block.value);
  const chosen: readonly unknown[] = Array.isArray(raw) ? raw : [];
  const single = block.variant === 'mutuallyExclusive';
  const chips = block.displayStyle === 'chips';
  const wanted = block.filterable ? filter.trim().toLowerCase() : '';
  const options = block.options.filter((option) => option.label.toLowerCase().includes(wanted));
  return (
    // A fieldset is a plain group: a radio group has to say so.
    <fieldset
      className="card-choices"
      role={single ? 'radiogroup' : undefined}
      aria-label={a11yOf(block)?.label}
      aria-describedby={descriptionId(scope, block)}
    >
      <legend className="card-field-label">{block.label}</legend>
      {block.filterable && (
        <input
          type="search"
          className="field-input card-filter"
          placeholder="Search"
          aria-label={`Search in ${block.label}`}
          value={filter}
          onChange={(event) => {
            setFilter(event.target.value);
          }}
        />
      )}
      <div className={chips ? 'chip-row card-chips' : 'card-options'}>
        {options.map((option) => (
          <label key={option.value} className={chips ? 'chip' : 'card-check'}>
            <input
              type={single ? 'radio' : 'checkbox'}
              name={single ? `${scope.idPrefix}-${block.value}` : undefined}
              checked={chosen.includes(option.value)}
              disabled={scope.locked}
              onChange={(event) => {
                if (single) {
                  scope.setValue(block.value, [option.value]);
                  return;
                }
                const rest = chosen.filter((value) => value !== option.value);
                scope.setValue(block.value, event.target.checked ? [...rest, option.value] : rest);
              }}
            />
            <span>{option.label}</span>
          </label>
        ))}
      </div>
      {block.filterable && (
        <p className="card-no-match" role="status">
          {options.length === 0 ? 'No option matches.' : ''}
        </p>
      )}
      <Description scope={scope} block={block} />
    </fieldset>
  );
}

/** The WAI-ARIA tabs pattern: one tab in the Tab order, and the arrow keys move and select. */
function TabsView({ node, block, scope }: { node: CardNode; block: TabsBlock; scope: CardScope }) {
  const shown = node.children.find((child) => child.block.id === scope.shownTab(block.id)) ?? node.children[0];
  // Every child was left out.
  if (shown === undefined) return null;
  const tabId = (child: CardNode) => `${scope.idPrefix}-${block.id}-tab-${child.block.id}`;
  const panelId = `${scope.idPrefix}-${block.id}-panel`;
  const count = node.children.length;
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    const at = node.children.indexOf(shown);
    const targets: Partial<Record<string, number>> = {
      ArrowLeft: (at - 1 + count) % count,
      ArrowRight: (at + 1) % count,
      Home: 0,
      End: count - 1,
    };
    const next = targets[event.key];
    const child = next === undefined ? undefined : node.children[next];
    if (next === undefined || child === undefined) return;
    event.preventDefault();
    scope.showTab(block.id, child.block.id);
    event.currentTarget.querySelectorAll<HTMLElement>('[role="tab"]')[next]?.focus();
  };
  return (
    <div className="card-tabs">
      <div
        className="card-tab-strip"
        role="tablist"
        aria-label={a11yOf(block)?.label}
        aria-describedby={descriptionId(scope, block)}
        onKeyDown={onKeyDown}
      >
        {node.children.map((child) => {
          const selected = child === shown;
          return (
            <button
              key={child.block.id}
              type="button"
              role="tab"
              id={tabId(child)}
              className="card-tab"
              aria-selected={selected}
              aria-controls={selected ? panelId : undefined}
              tabIndex={selected ? 0 : -1}
              onClick={() => {
                scope.showTab(block.id, child.block.id);
              }}
            >
              {block.tabs.find((tab) => tab.child === child.block.id)?.title}
            </button>
          );
        })}
      </div>
      <div className="card-tab-panel" role="tabpanel" id={panelId} aria-labelledby={tabId(shown)} tabIndex={0}>
        <BlockView key={shown.block.id} node={shown} scope={scope} />
      </div>
      <Description scope={scope} block={block} />
    </div>
  );
}

function TableView({ block, scope }: { block: TableBlock; scope: CardScope }) {
  return (
    <>
      {/* Focusable, so that the arrow keys can scroll a table wider than the card. */}
      <div
        className="card-table-wrap"
        role="region"
        aria-label={a11yOf(block)?.label ?? 'Table'}
        aria-describedby={descriptionId(scope, block)}
        tabIndex={0}
      >
        <table className="card-table">
          <thead>
            <tr>
              {block.columns.map((header, column) => (
                <th key={column} scope="col">
                  {header}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {block.rows.map((row, index) => (
              <tr key={index}>
                {row.map((cell, column) => (
                  <td key={column}>{cell}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <Description scope={scope} block={block} />
    </>
  );
}

function BlockView({ node, scope }: { node: CardNode; scope: CardScope }) {
  const { block } = node;
  const a11y = a11yOf(block);
  switch (block.component) {
    case 'Column':
      return (
        <div className="card-col" {...groupProps(block)}>
          <ChildNodes nodes={node.children} scope={scope} />
          <Description scope={scope} block={block} />
        </div>
      );
    case 'Row':
      return (
        <div className="card-row" {...groupProps(block)}>
          <ChildNodes nodes={node.children} scope={scope} />
          <Description scope={scope} block={block} />
        </div>
      );
    case 'List':
      return (
        <>
          <ul className="card-list" aria-label={a11y?.label} aria-describedby={descriptionId(scope, block)}>
            {node.children.map((child) => (
              <li key={child.block.id}>
                <BlockView node={child} scope={scope} />
              </li>
            ))}
          </ul>
          <Description scope={scope} block={block} />
        </>
      );
    case 'Card':
      return (
        <div className="card-box" {...groupProps(block)}>
          <ChildNodes nodes={node.children} scope={scope} />
          <Description scope={scope} block={block} />
        </div>
      );
    case 'Divider':
      return <hr className="card-divider" />;
    case 'Heading': {
      // Below the chat's own headings: Markdown in answers draws h3 and h4.
      const Level = block.level === 1 ? 'h3' : block.level === 2 ? 'h4' : 'h5';
      return (
        <>
          <Level
            className={`card-h card-h-${String(block.level)}`}
            aria-label={a11y?.label}
            aria-describedby={descriptionId(scope, block)}
          >
            {block.text}
          </Level>
          <Description scope={scope} block={block} />
        </>
      );
    }
    case 'Text':
      return (
        <div className={`card-text card-text-${block.variant}`}>
          <Spoken block={block} wrapper="div">
            <Markdown text={block.text} links={false} />
          </Spoken>
          <Description scope={scope} block={block} />
        </div>
      );
    case 'Stat':
      return (
        <div className={`card-stat card-tone-${block.tone}`}>
          <Spoken block={block}>
            <span className="card-stat-figure">{block.text}</span>
            <span className="card-stat-label">{block.label}</span>
          </Spoken>
          <Description scope={scope} block={block} />
        </div>
      );
    case 'Tag':
      return (
        <span className={`card-tag card-tone-${block.tone}`}>
          <Spoken block={block}>{block.text}</Spoken>
          <Description scope={scope} block={block} />
        </span>
      );
    case 'Icon':
      // A decorative icon (no label) says nothing, its description included.
      return (
        <>
          <CardIcon name={block.name} label={a11y?.label} />
          {a11y?.label !== undefined && <Description scope={scope} block={block} />}
        </>
      );
    case 'Button':
      return (
        <>
          <button
            type="button"
            className={`button card-button${block.variant === 'primary' ? ' button-primary' : ''}`}
            disabled={scope.locked}
            aria-label={a11y?.label}
            aria-describedby={descriptionId(scope, block)}
            onClick={() => {
              scope.onPress(block.id);
            }}
          >
            {block.label}
          </button>
          <Description scope={scope} block={block} />
        </>
      );
    case 'CheckBox':
      // The description stays out of the label, or it would join the input's name.
      return (
        <>
          <label className="card-check">
            <input
              type="checkbox"
              checked={scope.valueOf(block.value) === true}
              disabled={scope.locked}
              aria-label={a11y?.label}
              aria-describedby={descriptionId(scope, block)}
              onChange={(event) => {
                scope.setValue(block.value, event.target.checked);
              }}
            />
            <span>{block.label}</span>
          </label>
          <Description scope={scope} block={block} />
        </>
      );
    case 'TextField':
      return <FieldView block={block} scope={scope} />;
    case 'ChoicePicker':
      return <ChoicesView block={block} scope={scope} />;
    case 'Slider':
      return <SliderView block={block} scope={scope} />;
    case 'DateTimeInput':
      return <DateTimeView block={block} scope={scope} />;
    case 'Tabs':
      return <TabsView node={node} block={block} scope={scope} />;
    case 'Progress':
      return (
        <div className={`card-progress card-tone-${block.tone}`}>
          {/* The bar below says both. */}
          <span className="card-figure-row" aria-hidden="true">
            <span>{block.label}</span>
            <span className="card-figure">{block.percent}%</span>
          </span>
          <span
            className="card-progress-bar"
            role="progressbar"
            aria-label={a11y?.label ?? block.label}
            aria-describedby={descriptionId(scope, block)}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={block.percent}
          >
            <span className="card-progress-fill" style={{ width: `${String(block.percent)}%` }} />
          </span>
          <Description scope={scope} block={block} />
        </div>
      );
    case 'Table':
      return <TableView block={block} scope={scope} />;
  }
}

/** The `queue_id` of a `prompt` answer that queued the message, else `null`. */
function queuedId(data: unknown): string | null {
  if (typeof data !== 'object' || data === null) return null;
  const { queued, queue_id: id } = data as { queued?: unknown; queue_id?: unknown };
  return queued === true && typeof id === 'string' ? id : null;
}

/** The card's text version: the item's text parts, as the tool row shows them. */
function textVersion(item: ToolItem): string {
  return item.content
    .flatMap((part) => (part.type === 'text' ? [part.text] : []))
    .join('\n\n');
}

interface RichCardViewProps {
  item: ToolItem;
  card: RichCard;
  /** Sends the message of a tap; without it the buttons stay off. */
  onSend: ((text: string) => Promise<ChatResult>) | undefined;
  /** Queue ids the user removed from the queue. */
  removedFromQueue: ReadonlySet<string> | undefined;
  /** The timeline's epoch: a restarted agent counts its queue ids from the start. */
  epoch: string | null;
}

/**
 * A card an agent added to its answer (PROTOCOL.md, "Rich answers"). Inputs
 * are local to this view until a button is tapped; the tap sends one normal
 * message and turns the card's controls off here, and nowhere else.
 */
export const RichCardView = memo(function RichCardView({
  item,
  card,
  onSend,
  removedFromQueue,
  epoch,
}: RichCardViewProps) {
  const idPrefix = useId();
  const titleId = `${idPrefix}-title`;
  const [asText, setAsText] = useState(false);
  const [changed, setChanged] = useState<Readonly<Record<string, unknown>>>({});
  const [tabs, setTabs] = useState<ReadonlyMap<string, string>>(new Map());
  const [sent, setSent] = useState(false);
  /** A tap that was queued: removing it from the queue, in the same epoch, undoes the tap. */
  const [queued, setQueued] = useState<{ id: string; epoch: string | null } | null>(null);
  // The queued tap was removed: nothing was sent. Undone for good, so a later
  // change of the removal set (a new epoch) cannot lock the card again.
  if (sent && queued !== null && queued.epoch === epoch && removedFromQueue?.has(queued.id) === true) {
    setSent(false);
    setQueued(null);
  }
  const locked = sent || onSend === undefined;
  const starts = useMemo(
    () => new Map<string, CardInput['start']>(card.inputs.map((input) => [input.path, input.start])),
    [card],
  );
  const text = textVersion(item);

  const scope: CardScope = {
    idPrefix,
    valueOf: (path) => (Object.hasOwn(changed, path) ? changed[path] : starts.get(path)),
    setValue: (path, value) => {
      setChanged((current) => ({ ...current, [path]: value }));
    },
    shownTab: (tabsId) => tabs.get(tabsId),
    showTab: (tabsId, childId) => {
      setTabs((current) => new Map(current).set(tabsId, childId));
    },
    locked,
    onPress: (buttonId) => {
      if (locked) return;
      const message = actionMessage(card, buttonId, changed);
      if (message === null) return;
      setSent(true);
      setQueued(null);
      void onSend(message).then((result) => {
        if (result.ok) {
          const id = queuedId(result.data);
          setQueued(id === null ? null : { id, epoch });
          return;
        }
        setSent(false);
        // The agent may have queued it: a second tap would send it twice.
        if (result.lost) {
          useToastStore.getState().show('The connection dropped. Check that the message was sent.', 'error');
        } else {
          toastFailure(result, 'Could not send');
        }
      });
    },
  };

  return (
    <div className="chat-card" role="group" aria-labelledby={titleId}>
      <div className="chat-card-head">
        <span className="chat-card-title" id={titleId}>
          {card.title}
        </span>
        <button
          type="button"
          className="chat-link-button"
          onClick={() => {
            setAsText((value) => !value);
          }}
        >
          {asText ? 'Show card' : 'Show as text'}
        </button>
      </div>
      {asText ? (
        <div className="chat-card-plain">
          {text === '' ? (
            <p className="chat-part-note">No text version.</p>
          ) : (
            <>
              <Markdown text={text} links={false} />
              <button
                type="button"
                className="chat-link-button"
                onClick={() => {
                  copyText(text);
                }}
              >
                Copy
              </button>
            </>
          )}
        </div>
      ) : (
        <div className="chat-card-body">
          <BlockView node={card.root} scope={scope} />
        </div>
      )}
    </div>
  );
});
