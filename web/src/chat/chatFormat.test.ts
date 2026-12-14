import { describe, expect, it } from 'vitest';
import { chatStatusLine } from './chatFormat';
import { INITIAL_CHAT_STATE, type ChatRetry, type ChatState } from './chatWire';

const NOW = Date.parse('2026-11-07T17:00:00+00:00');

function running(retry: ChatRetry | null): ChatState {
  return {
    ...INITIAL_CHAT_STATE,
    status: 'running',
    turn_started_at: '2026-11-07T16:59:00+00:00',
    background: 'waiting',
    retry,
  };
}

describe('chatStatusLine', () => {
  it('shows a model retry wait in place of the running turn, read out in full', () => {
    const line = chatStatusLine(
      running({ attempt: 2, retry_at: '2026-11-07T17:05:00+00:00', reason: 'rate_limit', message: 'Too many' }),
      true,
      false,
      NOW,
    );

    expect(line.text).toMatch(/^Retry 2 at \S.* · Rate limit$/);
    expect(line.spoken).toBe(line.text);
    expect(chatStatusLine(running(null), true, false, NOW).text).toMatch(/^Background task/);
  });

  it('names an unknown reason as a model error, never by its message, with no time it lacks', () => {
    const unknown = { attempt: 3, retry_at: null, reason: 'quota', message: 'Gateway timeout' };

    expect(chatStatusLine(running(unknown), true, false, NOW).text).toBe('Retry 3 · Model error');
    expect(chatStatusLine(running({ ...unknown, message: null }), true, false, NOW).text).toBe(
      'Retry 3 · Model error',
    );
  });
});
