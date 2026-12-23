import { PREVIEW_TEXT } from '../../previews/previewText';
import { useAgentEncryption } from '../../securechannel/encryptionState';
import {
  AgentEncryptionDetails,
  useApprovalDialog,
  useEncryptionSubject,
} from '../agents/AgentEncryption';

/**
 * In place of a refusal text: the computer has enrolled devices and this one
 * is not encrypted. It says why, and offers the steps that enrol this device.
 */
export function PreviewSecureFirst({ agentId }: { agentId: string }) {
  const subject = useEncryptionSubject(agentId);
  const state = useAgentEncryption(subject);
  // Held here: the details go away once an approval pins the computer.
  const approval = useApprovalDialog();
  return (
    <>
      {state.kind === 'encrypted' ? (
        <p role="status">{PREVIEW_TEXT.secured}</p>
      ) : (
        <div className="preview-secure">
          <div role="alert">
            <h3 className="field-label">{PREVIEW_TEXT.secureFirstTitle}</h3>
            <p>{PREVIEW_TEXT.secureFirst}</p>
          </div>
          <AgentEncryptionDetails agent={subject} onApproveFromOtherDevice={approval.open} />
        </div>
      )}
      {approval.dialog}
    </>
  );
}
