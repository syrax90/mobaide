import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { cloudVoiceSchema, type VoiceEngine } from '../protocol/dto/cloudVoice';
import { voiceStatusSchema } from '../protocol/dto/voice';
import { stubLocalStorage } from '../test/localStorageStub';

// Before importing the store, so zustand's
// `createJSONStorage(() => window.localStorage)` captures the stand-in.
stubLocalStorage();

const { VoiceEngineChooser } = await import('./VoiceEngineChooser');

const CLOUD = cloudVoiceSchema.parse({
  state: 'ready',
  limits: { sample_rate: 16000, max_seconds: 120, max_chunk_bytes: 65536 },
  usage: { used_seconds: 0, limit_seconds: 1800, resets_at: '2026-11-23T00:00:00Z' },
  engines: {},
});

const READY = voiceStatusSchema.parse({
  state: 'ready',
  enabled: true,
  repairing: false,
  model: {
    id: 'parakeet',
    name: 'Parakeet',
    languages: ['en'],
    download_bytes: 670_000_000,
    disk_bytes: 700_000_000,
    ram_bytes: 1_200_000_000,
    notice: 'CC-BY-4.0',
  },
  progress: null,
  host: { recommendation: 'ok', reasons: [] },
  speed_factor: null,
  error: null,
});

afterEach(() => {
  cleanup();
});

describe('VoiceEngineChooser', () => {
  it('says which engine is end-to-end encrypted before the user can choose the cloud', () => {
    const chosen: VoiceEngine[] = [];
    render(
      <VoiceEngineChooser
        agentId="a1"
        agentName="laptop"
        cloud={CLOUD}
        localSupported
        status={READY}
        loadFailed={false}
        onChoose={(engine) => {
          chosen.push(engine);
        }}
        saving={false}
        saveFailed={false}
        onDismiss={() => undefined}
      />,
    );

    expect(screen.getByRole('radio', { name: /Mobaide Cloud/ }).closest('label')).toHaveTextContent(
      'Mobaide Cloud audio is not end-to-end encrypted',
    );
    expect(
      screen.getByRole('radio', { name: /On this computer/ }).closest('label'),
    ).toHaveTextContent('The audio goes to laptop end-to-end encrypted and is never stored.');
    expect(chosen).toEqual([]);

    fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
    expect(chosen).toEqual(['cloud']);
  });
});
