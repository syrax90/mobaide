import type { ReactNode } from 'react';
import { CopyableCode } from '../../components/CopyableCode';
import { INSTALL_COMMANDS } from './installCommands';
import { pairingHintExample, pairingLinkPrefix, SHOW_QR_COMMAND } from './setupCopy';

/**
 * How to add a computer: install, show the pairing code, bring it here. The
 * same guide on the "Add an agent" page and on an empty agents list.
 *
 * Mobile's last step is "scan the QR"; a browser has no camera, so it takes the
 * two lines that the agent prints under that QR.
 */
export function AddAgentGuide({
  pasteForm,
  stepHeading,
}: {
  pasteForm: ReactNode;
  /** One level below the heading that the guide stands under. */
  stepHeading: 'h2' | 'h3';
}) {
  // The agent's `MOBAIDE_AGENT_PAIR_WEB_ORIGIN` names the web client its
  // printed link points at, which is this one — so a correctly configured
  // deployment prints exactly this origin, and a self-hoster is not told to
  // look for an `app.mobaide.com` line their agent never wrote.
  const webOrigin = window.location.origin;

  return (
    <ol className="setup-steps">
      <SetupStep number={1} heading={stepHeading} title="Install the agent on your computer">
        <p className="setup-step-body">
          Run one of these on the computer you want to work on — not here. Skip this step if
          Mobaide is on it already.
        </p>
        {INSTALL_COMMANDS.map((entry) => (
          <CopyableCode key={entry.label} label={entry.label} value={entry.command} />
        ))}
      </SetupStep>

      <SetupStep number={2} heading={stepHeading} title="Show the pairing code">
        <p className="setup-step-body">
          The installer shows it at the end. To show it again, run this on that computer:
        </p>
        <CopyableCode label="Show the pairing code" value={SHOW_QR_COMMAND} />
        <p className="setup-step-body">
          The QR code is for the Android and iOS apps. For this browser, use one of the two
          lines under it:
        </p>
        {/*
          A sample, never a control: no copy button, and the payload carries
          `<placeholders>` that the parser rejects outright, so copying it by
          hand cannot produce something that looks like a real code.
        */}
        <figure className="terminal-sample" data-testid="setup-example-output">
          <figcaption className="terminal-sample-label">Example output</figcaption>
          <pre className="terminal-sample-body">{pairingHintExample(webOrigin)}</pre>
        </figure>
      </SetupStep>

      <SetupStep number={3} heading={stepHeading} title="Paste the link or the code">
        <p className="setup-step-body">
          Paste one of the two lines here, or open the{' '}
          <code>{pairingLinkPrefix(webOrigin)}…</code> link in this browser. Both work for a few
          minutes.
        </p>
        {pasteForm}
      </SetupStep>
    </ol>
  );
}

interface SetupStepProps {
  number: number;
  heading: 'h2' | 'h3';
  title: string;
  children: ReactNode;
}

/**
 * One numbered step. The ordinal is its own element rather than `list-style`
 * text so it can be the filled brand square iOS `PixelNumberedStep` draws — the
 * pixel kit has no circles, and a CSS marker cannot be given a background.
 */
function SetupStep({ number, heading: Heading, title, children }: SetupStepProps) {
  return (
    <li className="setup-step">
      <span className="setup-step-ordinal" aria-hidden="true">
        {number}
      </span>
      <div className="setup-step-main">
        <Heading className="setup-step-title">
          <span className="visually-hidden">{`Step ${String(number)}: `}</span>
          {title}
        </Heading>
        {children}
      </div>
    </li>
  );
}
