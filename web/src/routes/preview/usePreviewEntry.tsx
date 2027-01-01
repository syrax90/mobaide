import { useQuery } from '@tanstack/react-query';
import { useCallback, useMemo, useState, type ReactNode } from 'react';
import { listAgents } from '../../api/agentRepository';
import type { MenuItem } from '../../components/MenuButton';
import { queryKeys, wsBackedQueryOptions } from '../../lib/queryKeys';
import { matchPreviewLink, type PreviewLink } from '../../previews/previewLink';
import { PREVIEW_TEXT } from '../../previews/previewText';
import { PREVIEWS_OFF_REASON } from '../../protocol/dto/previews';
import { useAgentBlock } from '../agents/AgentEncryption';
import { AgentSettingsDialog } from '../agents/AgentSettingsDialog';
import { CompassIcon } from '../chat/ChatIcons';
import { PreviewDialog } from './PreviewDialog';
import { PreviewLinkDialog } from './PreviewLinkDialog';
import { usePreviewsReason, usePreviewSupport } from './usePreviewSupport';

type Open =
  | { kind: 'dialog' }
  | { kind: 'link'; href: string; link: PreviewLink }
  | { kind: 'settings' }
  | null;

/**
 * Preview for one session screen: the ⋯ menu entry (only when the relay
 * offers previews), the dialogs it opens, and the handler for `localhost`
 * links in chat output (only when the agent offers previews too). While the
 * secure channel keeps this browser out there is none of them: the access
 * notice of the screen says why.
 */
export function usePreviewEntry(agentId: string, sessionId: string): {
  menuItem: MenuItem | null;
  onPreviewLink: ((href: string) => boolean) | null;
  dialog: ReactNode;
} {
  const support = usePreviewSupport(agentId);
  const [open, setOpen] = useState<Open>(null);
  const blocked = useAgentBlock(agentId) !== null;
  const offered = support.relay && !blocked;
  // Closed, not only hidden: it must not come back over the approval dialog
  // once this browser gets access. The agent settings show the block themselves.
  if (blocked && (open?.kind === 'dialog' || open?.kind === 'link')) setOpen(null);
  const agents = useQuery({
    queryKey: queryKeys.agents(),
    queryFn: listAgents,
    ...wsBackedQueryOptions,
    enabled: support.relay,
  });
  const agent = agents.data?.find((row) => row.agentId === agentId);
  const reason = usePreviewsReason(agentId);
  const linksOffered =
    offered && support.agent.data?.offered === true && reason !== PREVIEWS_OFF_REASON.strictMode;

  const close = useCallback(() => {
    setOpen(null);
  }, []);

  const onPreviewLink = useCallback((href: string) => {
    const link = matchPreviewLink(href);
    if (link === null) return false;
    setOpen({ kind: 'link', href, link });
    return true;
  }, []);

  const menuItem = useMemo<MenuItem | null>(
    () =>
      offered
        ? {
            id: 'preview',
            label: PREVIEW_TEXT.menu,
            icon: <CompassIcon />,
            description: 'Open a dev server of this computer in a browser tab',
            onSelect: () => {
              setOpen({ kind: 'dialog' });
            },
          }
        : null,
    [offered],
  );

  let dialog: ReactNode = null;
  if (open?.kind === 'dialog') {
    dialog = (
      <PreviewDialog
        agentId={agentId}
        sessionId={sessionId}
        agentSupport={support.agent}
        onOpenAgentSettings={
          agent === undefined
            ? null
            : () => {
                setOpen({ kind: 'settings' });
              }
        }
        onClose={close}
      />
    );
  } else if (open?.kind === 'link') {
    dialog = (
      <PreviewLinkDialog
        agentId={agentId}
        sessionId={sessionId}
        href={open.href}
        link={open.link}
        onClose={close}
      />
    );
  } else if (open?.kind === 'settings' && agent !== undefined) {
    dialog = <AgentSettingsDialog agent={agent} onClose={close} />;
  }

  return { menuItem, onPreviewLink: linksOffered ? onPreviewLink : null, dialog };
}
