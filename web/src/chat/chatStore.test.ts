import { afterEach, describe, expect, it, vi } from 'vitest';
import type { ChatSessionModel } from './chatModel';

// Real models on a token that never resolves to a value, so no socket is ever
// constructed (as in `terminalStore.test.ts`).
vi.mock('../auth/agentTokens', () => ({
  ensureAgentToken: () => Promise.resolve(null),
  clearAgentToken: () => undefined,
}));

const { chatChannelName } = await import('../realtime/channels');
const { clearMountedTerminal, setMountedTerminal } = await import('../terminal/watchedTerminal');
const { acquireChat, useChatStore } = await import('./chatStore');

const key = (sessionId: string): string => chatChannelName('a1', sessionId);

const resident = (): string[] => useChatStore.getState().order;

const models = () => useChatStore.getState().models;

const IMAGE = { mime: 'image/png', data: 'AAAA', previewUrl: 'blob:shot', name: 'shot.png' };

afterEach(() => {
  clearMountedTerminal(key('s4'));
  for (const model of Object.values(models())) {
    // jsdom has no `revokeObjectURL` for the model to drop a preview with.
    model.draftImages = [];
    model.dispose();
  }
});

describe('acquireChat past the cap', () => {
  it.each([
    {
      draft: 'text',
      leave: (model: ChatSessionModel) => {
        model.draft = 'a long prompt';
      },
    },
    {
      draft: 'an image',
      leave: (model: ChatSessionModel) => {
        model.draftImages = [IMAGE];
      },
    },
    {
      draft: 'an image still being prepared',
      leave: (model: ChatSessionModel) => {
        model.notePreparingImages(1);
      },
    },
  ])('keeps a chat with $draft unsent and drops the oldest one without', ({ leave }) => {
    // The draft lives only in the model: evicting it loses what the user typed.
    const drafted = acquireChat('a1', 's1');
    leave(drafted);
    for (const id of ['s2', 's3', 's4', 's5']) acquireChat('a1', id);

    expect(models()[key('s1')]).toBe(drafted);
    expect(models()[key('s2')]).toBeUndefined();
    expect(resident()).toEqual([key('s1'), key('s3'), key('s4'), key('s5')]);
  });

  it('spares the chat on screen, and drops it once the user has moved on', () => {
    // The sessions panel acquires the next chat while this one is still
    // mounted, and here it is the only one that holds no draft.
    for (const id of ['s1', 's2', 's3']) acquireChat('a1', id).draft = 'unsent';
    const watched = acquireChat('a1', 's4');
    setMountedTerminal(key('s4'));

    acquireChat('a1', 's5').draft = 'unsent';

    expect(models()[key('s4')]).toBe(watched);

    clearMountedTerminal(key('s4'));
    acquireChat('a1', 's6');

    expect(resident()).toEqual([key('s1'), key('s2'), key('s3'), key('s5'), key('s6')]);
  });
});
