import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { matchPreviewLink } from '../../previews/previewLink';
import { PreviewLinkContext } from '../../previews/previewLinkContext';
import { PreviewAwareLink } from './PreviewAwareLink';

/** What the session screen's handler was asked, and whether it took the click. */
let asked: string[] = [];
const takeLocalhost = (href: string): boolean => {
  asked.push(href);
  return matchPreviewLink(href) !== null;
};

function chatLink(href: string, handler: ((href: string) => boolean) | null = takeLocalhost) {
  render(
    <PreviewLinkContext.Provider value={handler}>
      <PreviewAwareLink href={href}>link</PreviewAwareLink>
    </PreviewLinkContext.Provider>,
  );
  return screen.getByRole('link', { name: 'link' });
}

afterEach(() => {
  cleanup();
  asked = [];
});

describe('PreviewAwareLink', () => {
  it('hands a plain click on a localhost link to the session and keeps the browser off it', () => {
    const link = chatLink('http://localhost:5173/x');

    const wentThrough = fireEvent.click(link);

    expect(wentThrough).toBe(false);
    expect(asked).toEqual(['http://localhost:5173/x']);
  });

  it.each([
    ['a Cmd click', { metaKey: true }],
    ['a Ctrl click', { ctrlKey: true }],
    ['a Shift click', { shiftKey: true }],
    ['an Alt click', { altKey: true }],
    ['a middle click', { button: 1 }],
  ])('leaves %s on a localhost link to the browser', (_label, init) => {
    const link = chatLink('http://localhost:5173/x');

    expect(fireEvent.click(link, init)).toBe(true);
    expect(asked).toEqual([]);
  });

  it('leaves a link the session does not take to the browser', () => {
    expect(fireEvent.click(chatLink('https://example.com/'))).toBe(true);
  });

  it('opens every link as before where previews cannot be offered', () => {
    const link = chatLink('http://localhost:5173/x', null);

    expect(fireEvent.click(link)).toBe(true);
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
  });
});
