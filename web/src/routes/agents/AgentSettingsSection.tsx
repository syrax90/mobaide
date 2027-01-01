import { useId, type ReactNode } from 'react';

/** One titled block of the agent settings: the title, then a plate with its controls. */
export function AgentSettingsSection({ title, children }: { title: string; children: ReactNode }) {
  const titleId = useId();
  return (
    <section className="agent-settings-section" aria-labelledby={titleId}>
      <h3 className="field-label" id={titleId}>
        {title}
      </h3>
      <div className="agent-settings-plate">{children}</div>
    </section>
  );
}
