import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { create } from 'zustand';
import type { PreparedImage } from '../../chat/chatImages';
import type { ChatResult, ChatSessionModel } from '../../chat/chatModel';
import { stubLocalStorage } from '../../test/localStorageStub';

// Voice is not under test: a hidden mic keeps its capability and status
// queries off the wire.
vi.mock('../../voice/useComposerVoice', () => ({
  useComposerVoice: () => ({ micMode: 'hidden', dialogOpen: false }),
}));
vi.mock('../terminal/voice/ComposerVoiceDialogs', () => ({
  ComposerVoiceDialogs: () => null,
}));

// Before any persisted store is imported.
stubLocalStorage();

const { Composer } = await import('./Composer');

/** The draft fields the composer reads, and the prompts it sends. */
class FakeComposerModel {
  readonly agentId = 'a1';
  readonly sessionId = 's1';
  readonly store = create(() => ({
    draftImages: [] as readonly PreparedImage[],
    preparingImages: 0,
  }));
  draft = '';
  draftMentions: readonly string[] = [];
  readonly prompts: string[] = [];

  get draftImages(): readonly PreparedImage[] {
    return this.store.getState().draftImages;
  }

  set draftImages(next: readonly PreparedImage[]) {
    this.store.setState({ draftImages: next });
  }

  state() {
    return this.store.getState();
  }

  prompt(text: string): Promise<ChatResult> {
    this.prompts.push(text);
    return Promise.resolve({ ok: true, data: null });
  }
}

function renderComposer(): FakeComposerModel {
  const model = new FakeComposerModel();
  render(
    <QueryClientProvider client={new QueryClient()}>
      <Composer
        model={model as unknown as ChatSessionModel}
        kindLabel="Claude"
        sessionKind="claude"
        live
        closed={false}
        halted={false}
        running={false}
        cancelling={false}
        acceptsImages={false}
        commands={[]}
      />
    </QueryClientProvider>,
  );
  return model;
}

afterEach(() => {
  cleanup();
});

describe('Composer keyboard', () => {
  it('leaves the Enter that confirms an IME conversion to the IME', () => {
    // Safari fires `compositionend` before the keydown of that Enter, so
    // `isComposing` is already false and only keyCode 229 tells it apart.
    // Sending on it would send the half-written prompt.
    const model = renderComposer();
    const field = screen.getByRole('textbox', { name: 'Message Claude' });
    fireEvent.change(field, { target: { value: '日本語' } });

    fireEvent.keyDown(field, { key: 'Enter', keyCode: 229, isComposing: false });

    expect(model.prompts).toEqual([]);
    expect(field).toHaveValue('日本語');

    // The next Enter, once the IME has let go, sends: the guard alone held the
    // press above.
    fireEvent.keyDown(field, { key: 'Enter', keyCode: 13 });

    expect(model.prompts).toEqual(['日本語']);
    expect(field).toHaveValue('');
  });
});
