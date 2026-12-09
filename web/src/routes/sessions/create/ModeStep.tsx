import { useId } from 'react';
import { useDragReorder } from '../../../lib/useDragReorder';
import { RadarIcon, TerminalIcon } from '../../chat/ChatIcons';
import { CUSTOM_TYPES_COPY } from './CustomTypeDialogs';
import { DragHandle, REORDER_HINT } from './DragHandle';
import type { ModeCard } from './modeCatalog';
import type { WizardMode } from './wizardState';

interface ModeStepProps {
  cards: readonly ModeCard[];
  onSelect: (mode: WizardMode) => void;
  onAddCustomType: () => void;
  onDeleteCustomType: (mode: WizardMode) => void;
  /** Move a card; the container saves the account's mode order. */
  onMoveCard: (from: number, to: number) => void;
  onBack: () => void;
  /** The computer keeps its own custom agent types, not the account list. */
  localCustomTypes?: boolean;
  /** Present while the account list has types to import into this computer. */
  onImportCustomTypes?: () => void;
}

/**
 * One click both selects the mode and advances — no confirm button, matching
 * both mobile clients.
 *
 * Each card has a drag handle. The order is saved to the account, so every
 * device shows the cards the same way; "Add custom agent…" stays last.
 */
export function ModeStep({
  cards,
  onSelect,
  onAddCustomType,
  onDeleteCustomType,
  onMoveCard,
  onBack,
  localCustomTypes = false,
  onImportCustomTypes,
}: ModeStepProps) {
  const reasonIdPrefix = useId();
  const sortable = useDragReorder({
    keys: cards.map((card) => card.mode),
    onMove: onMoveCard,
  });

  return (
    <div className="wizard-body">
      <h2>What should it run?</h2>
      <p className="field-hint">{REORDER_HINT}</p>

      <ul className="mode-list" {...sortable.listProps}>
        {cards.map((card, index) => {
          const reasonId = `${reasonIdPrefix}-${card.mode}`;
          return (
            <li key={card.mode} className="mode-item" {...sortable.itemProps(index)}>
              <DragHandle label={card.title} {...sortable.handleProps(index)} />
              {/*
                `aria-disabled` rather than `disabled`: a disabled button cannot
                be focused, so a keyboard or screen-reader user would never hear
                why the mode is unavailable. The click is guarded instead.
              */}
              <button
                type="button"
                className={`mode-card${modeIcon(card.mode) !== null ? ' mode-card-with-icon' : ''}`}
                aria-disabled={!card.enabled}
                aria-describedby={card.disabledReason !== undefined ? reasonId : undefined}
                onClick={() => {
                  if (card.enabled) onSelect(card.mode);
                }}
              >
                {modeIcon(card.mode)}
                <span className="mode-text">
                  <span className="mode-title">{card.title}</span>
                  {card.command !== undefined ? (
                    <span className="mode-command">{card.command}</span>
                  ) : (
                    <span className="mode-subtitle">{card.subtitle}</span>
                  )}
                  {card.disabledReason !== undefined && (
                    <span className="mode-subtitle-warning" id={reasonId}>
                      {card.disabledReason}
                    </span>
                  )}
                </span>
              </button>
              {card.command !== undefined && (
                <button
                  type="button"
                  className="button mode-delete"
                  onClick={() => {
                    onDeleteCustomType(card.mode);
                  }}
                >
                  Delete
                </button>
              )}
            </li>
          );
        })}

        <li className="mode-item">
          <span className="drag-handle-spacer" aria-hidden="true" />
          <button type="button" className="mode-card" onClick={onAddCustomType}>
            <span className="mode-title">Add custom agent…</span>
            <span className="mode-subtitle">
              {localCustomTypes
                ? CUSTOM_TYPES_COPY.addHintLocal
                : CUSTOM_TYPES_COPY.addHintAccount}
            </span>
          </button>
        </li>
        {onImportCustomTypes !== undefined && (
          <li className="mode-item">
            <span className="drag-handle-spacer" aria-hidden="true" />
            <button type="button" className="mode-card" onClick={onImportCustomTypes}>
              <span className="mode-title">{CUSTOM_TYPES_COPY.importAction}</span>
              <span className="mode-subtitle">{CUSTOM_TYPES_COPY.importActionCaption}</span>
            </button>
          </li>
        )}
      </ul>

      <div className="wizard-actions">
        <button type="button" className="button" onClick={onBack}>
          Back
        </button>
      </div>
    </div>
  );
}

/** The leading glyph of a mode card, as on Android: Terminal and Auto Scan have one. */
function modeIcon(mode: WizardMode) {
  switch (mode) {
    case 'shell':
      return <TerminalIcon className="chat-icon mode-icon" />;
    case 'auto_scan':
      return <RadarIcon className="chat-icon mode-icon" />;
    default:
      return null;
  }
}
