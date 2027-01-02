import { useState } from 'react';
import { useNavigate } from 'react-router';
import { TextAreaField } from '../../components/form/TextAreaField';
import { encodePairingFragment, readPairingInput } from '../../protocol/pairingPayload';
import { MALFORMED_PAYLOAD_MESSAGE } from '../pair/pairCopy';
import { AddAgentGuide } from './AddAgentGuide';

/** What an account with no agents sees instead of the list: the guide of "Add an agent". */
export function AgentsEmptyState() {
  return (
    <section className="setup-guide" aria-labelledby="agents-setup-title">
      <h2 id="agents-setup-title" className="setup-title">
        No agents yet
      </h2>
      <p className="page-note">
        An agent is the Mobaide process running on the computer you want to work on.
      </p>
      <AddAgentGuide stepHeading="h3" pasteForm={<PairingPasteForm />} />
    </section>
  );
}

/**
 * The paste box, which hands off to `/pair` rather than pairing here.
 *
 * `/pair` already owns the confirm → claim → wait machine and the trust-pin
 * ordering that machine's tests pin; a second copy of it on this screen is the
 * kind of duplicate that drifts into a security bug. So this validates only far
 * enough to avoid navigating on garbage, then re-encodes the payload into the
 * fragment shape the agent's own printed link uses — the deep-link path `/pair`
 * already captures, stashes and scrubs.
 */
function PairingPasteForm() {
  const navigate = useNavigate();
  const [pasted, setPasted] = useState('');
  const [error, setError] = useState<string | undefined>(undefined);

  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        // Accepts the payload, the whole link, or a bare fragment — all three
        // land on clipboards, because the agent prints two of them together.
        const payload = readPairingInput(pasted);
        if (payload === null) {
          setError(MALFORMED_PAYLOAD_MESSAGE);
          return;
        }
        setError(undefined);
        void navigate(`/pair#${encodePairingFragment(payload)}`);
      }}
    >
      <TextAreaField
        label="Pairing code or link"
        value={pasted}
        onChange={(value) => {
          setPasted(value);
          setError(undefined);
        }}
        error={error}
        placeholder="MOBA2|https://…"
        hint="Paste the MOBA2|… line (or MOBA1|… from an older agent), or the link — either works. Line breaks from a wrapped terminal are fine."
        className="pair-input"
        autoCapitalize="off"
        autoCorrect="off"
      />
      <div className="button-row">
        <button
          type="submit"
          className="button button-primary"
          disabled={pasted.trim() === ''}
        >
          Pair
        </button>
      </div>
    </form>
  );
}
