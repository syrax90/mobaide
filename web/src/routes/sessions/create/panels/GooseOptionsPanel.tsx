import { useId } from 'react';

import type { GooseBucket, GooseMode, WizardAction } from '../wizardState';

interface GooseOptionsPanelProps {
  bucket: GooseBucket;
  dispatch: (action: WizardAction) => void;
}

const GOOSE_MODE_CHOICES: readonly { value: GooseMode; title: string; hint: string }[] = [
  {
    value: 'smart_approve',
    title: 'Ask for risky actions',
    hint: 'Goose asks before tool calls it finds sensitive and runs read-only ones without asking.',
  },
  {
    value: 'approve',
    title: 'Ask every time',
    hint: 'Goose asks before every tool call.',
  },
  {
    value: 'auto',
    title: 'Never ask (dangerous)',
    hint: 'Goose runs commands and changes files without asking.',
  },
];

/**
 * Goose opens in the chat view only. Its model provider comes from
 * `goose configure` on the PC, and the model is picked inside the session.
 */
export function GooseOptionsPanel({ bucket, dispatch }: GooseOptionsPanelProps) {
  const name = useId();
  return (
    <div className="option-group">
      <fieldset className="autoscan-choices">
        <legend className="field-label">Approvals</legend>
        {GOOSE_MODE_CHOICES.map((choice) => (
          <label key={choice.value} className="autoscan-choice">
            <input
              type="radio"
              name={name}
              value={choice.value}
              checked={bucket.mode === choice.value}
              onChange={() => {
                dispatch({ type: 'setGooseMode', value: choice.value });
              }}
            />
            <span className="autoscan-choice-text">
              <strong>{choice.title}</strong>
              <small>{choice.hint}</small>
            </span>
          </label>
        ))}
      </fieldset>
      <p className="field-hint">
        Goose opens in the chat view. It uses the model provider you set up with{' '}
        <code>goose configure</code> on your PC. Pick the model in the session.
      </p>
    </div>
  );
}
