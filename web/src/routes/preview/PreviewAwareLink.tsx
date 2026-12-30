import { useContext, type ReactNode } from 'react';
import { PreviewLinkContext } from '../../previews/previewLinkContext';

/**
 * A chat output link. A plain click on a `localhost` link goes to the
 * session's preview choice when previews can be offered; a modified click
 * (new tab, new window) and every other link open as before.
 */
export function PreviewAwareLink({
  href,
  className,
  children,
}: {
  href: string;
  className?: string;
  children: ReactNode;
}) {
  const onPreviewLink = useContext(PreviewLinkContext);
  return (
    <a
      className={className}
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      onClick={(event) => {
        if (onPreviewLink === null || event.defaultPrevented || event.button !== 0) return;
        if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        if (onPreviewLink(href)) event.preventDefault();
      }}
    >
      {children}
    </a>
  );
}
