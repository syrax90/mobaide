import { memo, useId, useMemo, useState, type ReactNode } from 'react';
import type { ChatResult } from '../../../chat/chatModel';
import type { ToolItem } from '../../../chat/chatWire';
import {
  actionMessage,
  type CardBlock,
  type CardInput,
  type CardNode,
  type RichCard,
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
            className="button card-button"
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
    case 'TextField': {
      const value = scope.valueOf(block.value);
      return (
        <>
          <label className="card-field">
            <span className="card-field-label">{block.label}</span>
            <input
              type="text"
              className="field-input"
              value={typeof value === 'string' ? value : ''}
              disabled={scope.locked}
              aria-label={a11y?.label}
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
    case 'ChoicePicker': {
      const raw = scope.valueOf(block.value);
      const chosen: readonly unknown[] = Array.isArray(raw) ? raw : [];
      const single = block.variant === 'mutuallyExclusive';
      return (
        // A fieldset is a plain group: a radio group has to say so.
        <fieldset
          className="card-choices"
          role={single ? 'radiogroup' : undefined}
          aria-label={a11y?.label}
          aria-describedby={descriptionId(scope, block)}
        >
          <legend className="card-field-label">{block.label}</legend>
          {block.options.map((option) => (
            <label key={option.value} className="card-check">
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
          <Description scope={scope} block={block} />
        </fieldset>
      );
    }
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
}: RichCardViewProps) {
  const idPrefix = useId();
  const titleId = `${idPrefix}-title`;
  const [asText, setAsText] = useState(false);
  const [changed, setChanged] = useState<Readonly<Record<string, unknown>>>({});
  const [sent, setSent] = useState(false);
  /** The queue id of a tap that was queued: removing it from the queue undoes the tap. */
  const [queueId, setQueueId] = useState<string | null>(null);
  // The queued tap was removed: nothing was sent. Undone for good, so a later
  // change of the removal set (a new epoch) cannot lock the card again.
  if (sent && queueId !== null && removedFromQueue?.has(queueId) === true) {
    setSent(false);
    setQueueId(null);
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
    locked,
    onPress: (buttonId) => {
      if (locked) return;
      const message = actionMessage(card, buttonId, changed);
      if (message === null) return;
      setSent(true);
      setQueueId(null);
      void onSend(message).then((result) => {
        if (result.ok) {
          setQueueId(queuedId(result.data));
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
