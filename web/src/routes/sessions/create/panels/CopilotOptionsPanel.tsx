import { CheckboxField } from '../../../../components/form/CheckboxField';
import { SelectField, type SelectOption } from '../../../../components/form/SelectField';
import type { CopilotFusionTier } from '../../../../protocol/dto/sessionCreate';
import type { AgentBucketTarget, CopilotBucket, WizardAction } from '../wizardState';
import { ScanAskHint } from './ScanAskHint';

const COPILOT_SANDBOX_HINT =
  'Copilot runs shell commands in an OS sandbox. A command that needs to leave the sandbox ' +
  'asks first, even with Allow all. Uses your Copilot sandbox settings. ' +
  'Needs Copilot 1.0.103+; on Linux, bwrap and slirp4netns.';

const COPILOT_FUSION_HINT =
  'Copilot picks the model for each task. High and Max can use more than one model and more ' +
  'AI credits, and need a Copilot plan that includes them. Off uses the model set in Copilot. ' +
  'Needs Copilot 1.0.124+.';

const COPILOT_FUSION_OPTIONS: readonly SelectOption[] = [
  { value: null, label: 'Off' },
  { value: 'standard', label: 'Standard' },
  { value: 'high', label: 'High' },
  { value: 'max', label: 'Max' },
];

interface CopilotOptionsPanelProps {
  bucket: CopilotBucket;
  dispatch: (action: WizardAction) => void;
  /** Auto Scan edits its own copy of the options. */
  target?: AgentBucketTarget;
  /** `capabilities.cli.copilot.sandbox`: offer the sandbox switch. */
  sandboxSupported?: boolean;
  /** `capabilities.cli.copilot.fusion_tier`: offer the Copilot Fusion choice. */
  fusionSupported?: boolean;
}

/**
 * Copilot has no model list at launch: the models depend on the account's
 * plan, and the model is picked inside the session. Only its Copilot Fusion
 * tier is a launch choice.
 */
export function CopilotOptionsPanel({
  bucket,
  dispatch,
  target,
  sandboxSupported = false,
  fusionSupported = false,
}: CopilotOptionsPanelProps) {
  return (
    <div className="option-group">
      <CheckboxField
        label="Allow all tools, paths and URLs (dangerous)"
        checked={bucket.allowAll}
        hint="When on, Copilot does not ask before it runs commands, edits files or opens URLs."
        onChange={(value) => {
          dispatch({ type: 'setCopilotAllowAll', value, target });
        }}
      />
      <ScanAskHint show={target === 'autoScan' && !bucket.allowAll} />
      {target !== 'autoScan' && sandboxSupported && (
        <CheckboxField
          label="Sandbox shell commands"
          checked={bucket.sandbox}
          hint={COPILOT_SANDBOX_HINT}
          onChange={(value) => {
            dispatch({ type: 'setCopilotSandbox', value });
          }}
        />
      )}
      {target !== 'autoScan' && fusionSupported && (
        <SelectField
          label="Copilot Fusion"
          value={bucket.fusionTier}
          options={COPILOT_FUSION_OPTIONS}
          hint={COPILOT_FUSION_HINT}
          onChange={(tier) => {
            dispatch({ type: 'setCopilotFusionTier', tier: tier as CopilotFusionTier | null });
          }}
        />
      )}
    </div>
  );
}
