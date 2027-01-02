import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { stubLocalStorage } from '../../test/localStorageStub';

// A token that never resolves to a value keeps the real model off the network.
vi.mock('../../auth/agentTokens', () => ({
  ensureAgentToken: () => Promise.resolve(null),
  clearAgentToken: () => undefined,
}));

/** jsdom has neither layout nor `ResizeObserver`: the test reports each resize itself. */
class FakeResizeObserver {
  static readonly live = new Set<FakeResizeObserver>();
  private readonly callback: () => void;
  private readonly targets = new Set<Element>();

  constructor(callback: () => void) {
    this.callback = callback;
    FakeResizeObserver.live.add(this);
  }

  observe(target: Element): void {
    this.targets.add(target);
  }

  disconnect(): void {
    FakeResizeObserver.live.delete(this);
  }

  static resized(target: Element): void {
    for (const observer of [...FakeResizeObserver.live]) {
      if (observer.targets.has(target)) observer.callback();
    }
  }
}
vi.stubGlobal('ResizeObserver', FakeResizeObserver);

// Before any persisted store is imported.
stubLocalStorage();

const { ChatSessionModel } = await import('../../chat/chatModel');
const { ChatTimelineView } = await import('./ChatTimelineView');

const CONTENT_HEIGHT = 2000;

const cleanups: (() => void)[] = [];

afterEach(() => {
  cleanup();
  for (const undo of cleanups.splice(0)) undo();
});

/** The timeline at its end, 500 px high over 2000 px of content. */
function renderTimeline() {
  const model = new ChatSessionModel('a1', 's1');
  cleanups.push(() => {
    model.dispose();
  });
  render(<ChatTimelineView model={model} kindLabel="Claude Code" onRestart={() => undefined} />);
  const scroller = screen.getByRole('region', { name: 'Conversation' });
  let height = 500;
  let contentHeight = CONTENT_HEIGHT;
  let top = contentHeight - height;
  Object.defineProperties(scroller, {
    scrollHeight: { get: () => contentHeight },
    clientHeight: { get: () => height },
    scrollTop: {
      get: () => top,
      set: (next: number) => {
        top = Math.min(next, contentHeight - height);
      },
    },
  });
  const content = scroller.firstElementChild;
  if (content === null) throw new Error('the timeline has no content element');
  return {
    scroller,
    addItem: (id: string) => {
      act(() => {
        model.store.setState(({ timeline }) => ({
          timeline: {
            ...timeline,
            loaded: true,
            items: [...timeline.items, { id, type: 'user', text: 'Pick', attachments: [], at: null }],
          },
        }));
      });
    },
    /** A row takes its real height, or the user opens a card. */
    growContent: (by: number) => {
      contentHeight += by;
      act(() => {
        FakeResizeObserver.resized(content);
      });
    },
    /** A card in the dock below takes height from the timeline; its content keeps its size. */
    growDock: (by: number) => {
      height -= by;
      act(() => {
        FakeResizeObserver.resized(scroller);
      });
    },
  };
}

describe('ChatTimelineView when the dock below it grows', () => {
  it('keeps the end in view, also just after a press in the list', () => {
    // The lines a permission card asks about are the newest ones, and nothing
    // new arrives to correct the view while the request waits.
    const { scroller, growDock } = renderTimeline();

    growDock(200);
    expect(scroller.scrollTop).toBe(CONTENT_HEIGHT - 300);

    fireEvent.pointerDown(scroller);
    growDock(100);
    expect(scroller.scrollTop).toBe(CONTENT_HEIGHT - 200);
  });

  it('leaves a user who scrolled up where they read', () => {
    const { scroller, growDock } = renderTimeline();
    fireEvent.wheel(scroller);
    scroller.scrollTop = 400;
    fireEvent.scroll(scroller);

    growDock(200);

    expect(scroller.scrollTop).toBe(400);
  });
});

describe('ChatTimelineView when its content grows just after a press in the list', () => {
  it('follows a new item, whose row gets its real height only after it is added', () => {
    const { scroller, addItem, growContent } = renderTimeline();

    fireEvent.pointerDown(scroller);
    addItem('u:1');
    growContent(150);
    addItem('u:2');
    growContent(300);

    expect(scroller.scrollTop).toBe(CONTENT_HEIGHT + 450 - 500);
    expect(screen.queryByRole('button', { name: 'Jump to latest' })).toBeNull();
  });

  it('leaves a card that the user opened where it is, also when an item came before it', () => {
    const { scroller, addItem, growContent } = renderTimeline();

    // The focus view hides some items: nothing grows for this one.
    addItem('u:1');
    fireEvent.pointerDown(scroller);
    growContent(300);

    expect(scroller.scrollTop).toBe(CONTENT_HEIGHT - 500);
  });
});
