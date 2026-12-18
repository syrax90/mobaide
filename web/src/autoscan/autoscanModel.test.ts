import { describe, expect, it } from 'vitest';
import type { AutoScanEvent } from '../protocol/autoscanFrames';
import {
  initialAutoScanDetailState,
  LOG_RING_MAX,
  orderedPhases,
  PHASE_ORDER,
  reduceAutoScanFrame,
  reduceAutoScanFrames,
  resumeFromState,
  type AutoScanDetailState,
  type DetailFrame,
} from './autoscanModel';

const WORKSPACE = 'proj-a';

function event(
  seq: bigint,
  type: string,
  payload: Record<string, unknown>,
  workspaceName = WORKSPACE,
): AutoScanEvent {
  return { workspaceName, seq, ts: '2026-07-08T12:00:00Z', type, payload };
}

function frame(scanEvent: AutoScanEvent): DetailFrame {
  return { kind: 'event', event: scanEvent };
}

function texts(state: AutoScanDetailState): string[] {
  return state.logLines.map((line) => line.text);
}

function drive(frames: readonly DetailFrame[], from = initialAutoScanDetailState(WORKSPACE)) {
  return frames.reduce(reduceAutoScanFrame, from);
}

const BUSY_CYCLE: DetailFrame[] = [
  frame(event(1n, 'phase', { phase: 'scan_started', cycle_number: 4 })),
  frame(
    event(2n, 'issue', {
      identifier: 'ISS-1',
      title: 'Fix bug',
      step: 'state_update',
      status: 'started',
    }),
  ),
  frame(
    event(3n, 'issue', {
      identifier: 'ISS-1',
      title: 'Fix bug',
      step: 'state_update',
      status: 'ok',
    }),
  ),
  frame(event(4n, 'worktree', { identifier: 'ISS-1', path: '/w/ISS-1' })),
  frame(event(5n, 'session', { identifier: 'ISS-1', session_id: 's-1', pid: 4242 })),
  frame(
    event(6n, 'phase', {
      phase: 'scan_completed',
      cycle_number: 4,
      issues_processed: 1,
      next_scan_at: '2026-07-08T12:05:00Z',
    }),
  ),
];

describe('reduction cursor', () => {
  it('applies each event exactly once when the whole stream is replayed', () => {
    // The acceptance criterion: reconnect-and-resume must not duplicate a line.
    // The wire cursor covers one socket's replay; this covers reducing the same
    // frames twice, which is what a snapshot overlapping live events produces.
    const once = drive(BUSY_CYCLE);
    const twice = drive(BUSY_CYCLE, once);

    expect(twice.logLines).toEqual(once.logLines);
    expect(twice.recentIssues).toEqual(once.recentIssues);
    expect(twice).toBe(once);
  });

  it('drops an out-of-order lower seq', () => {
    const state = drive([
      frame(event(5n, 'log', { line: 'five' })),
      frame(event(3n, 'log', { line: 'three' })),
      frame(event(6n, 'log', { line: 'six' })),
    ]);
    expect(texts(state)).toEqual(['five', 'six']);
  });

  it('ignores events for another workspace on the shared channel', () => {
    const state = drive([frame(event(1n, 'log', { line: 'elsewhere' }, 'proj-b'))]);
    expect(state.logLines).toHaveLength(0);
    expect(state.lastSeq).toBe(0n);
  });

  it('keeps discriminating past 2 ** 53', () => {
    // A `number` cursor would compare these two as equal and drop the newer
    // event, stranding the resume mark for the rest of the connection.
    const high = 9007199254740993n;
    const state = drive([
      frame(event(high, 'log', { line: 'first' })),
      frame(event(high - 1n, 'log', { line: 'replayed' })),
      frame(event(high + 1n, 'log', { line: 'second' })),
    ]);
    expect(texts(state)).toEqual(['first', 'second']);
    expect(state.lastSeq).toBe(high + 1n);
    expect(resumeFromState(state)).toEqual({ [WORKSPACE]: high + 1n });
  });
});

describe('snapshot', () => {
  const snapshot = (
    scans: unknown[],
    events: Record<string, AutoScanEvent[]> = {},
  ): DetailFrame => ({ kind: 'snapshot', scans, events });

  it('adopts the matching instance and replays its buffered events', () => {
    const state = drive([
      snapshot(
        [
          { project_name: 'other', status: 'idle', started_at: 1, last_activity_at: 1 },
          {
            project_name: WORKSPACE,
            status: 'scanning',
            started_at: 1751800000.5,
            last_activity_at: 1751800005.5,
            cycle_number: 5,
            next_scan_at: '2026-07-08T12:05:00Z',
          },
        ],
        { [WORKSPACE]: [event(1n, 'log', { line: 'buffered' })] },
      ),
    ]);

    expect(state.instance?.status).toBe('scanning');
    expect(state.cycleNumber).toBe(5);
    expect(state.nextScanAt).toBe('2026-07-08T12:05:00Z');
    expect(texts(state)).toEqual(['buffered']);
    expect(state.connection).toBe('replaying');
  });

  it('converges when the agent replays its whole ring past the cursor', () => {
    // The hole-in-ring case: the server skips its trim filter and resends
    // everything it still holds, so events the client already has come back.
    const live = drive([
      frame(event(10n, 'log', { line: 'ten' })),
      frame(event(11n, 'log', { line: 'eleven' })),
    ]);
    const resynced = reduceAutoScanFrame(
      live,
      snapshot([], {
        [WORKSPACE]: [
          event(9n, 'log', { line: 'nine' }),
          event(10n, 'log', { line: 'ten' }),
          event(11n, 'log', { line: 'eleven' }),
          event(12n, 'log', { line: 'twelve' }),
        ],
      }),
    );

    expect(texts(resynced)).toEqual(['ten', 'eleven', 'twelve']);
    expect(resynced.lastSeq).toBe(12n);
  });

  it('skips a scan row that fails its schema', () => {
    const state = drive([snapshot([{ project_name: WORKSPACE }, null, 7])]);
    expect(state.instance).toBeUndefined();
  });

  it('clears the instance once a snapshot stops carrying the workspace', () => {
    // A stopped scan drops out of `scans`. Holding the last row would leave the
    // screen rendering "Scanning" and a frozen count for the rest of its life,
    // with the connection-state fallback permanently shadowed.
    const running = drive([
      snapshot([
        {
          project_name: WORKSPACE,
          status: 'scanning',
          started_at: 1,
          last_activity_at: 1,
          cycle_number: 5,
          next_scan_at: '2026-07-08T12:05:00Z',
        },
      ]),
    ]);
    expect(running.instance?.status).toBe('scanning');

    const gone = reduceAutoScanFrame(running, snapshot([]));

    expect(gone.instance).toBeUndefined();
    expect(gone.nextScanAt).toBeUndefined();
    // The cycle survives: phase events drive it too, so a missing row is not a
    // reason to forget which cycle the log is showing.
    expect(gone.cycleNumber).toBe(5);
  });

  it('does not read buffered events off the prototype chain', () => {
    // `workspaceName` is a URL path segment. `events['__proto__']` and friends
    // resolve to a *non-nullish* inherited value, so `?? []` never fires and the
    // `for…of` would throw out of a React render — taking the whole app down via
    // the router's root error boundary.
    for (const hostile of ['__proto__', 'toString', 'constructor', 'valueOf']) {
      const state = initialAutoScanDetailState(hostile);
      expect(() =>
        reduceAutoScanFrame(state, { kind: 'snapshot', scans: [], events: {} }),
      ).not.toThrow();
      expect(reduceAutoScanFrame(state, { kind: 'snapshot', scans: [], events: {} }).logLines)
        .toHaveLength(0);
    }
  });

  describe('after a reconnect', () => {
    const row = (startedAt: number) => ({
      project_name: WORKSPACE,
      status: 'scanning',
      started_at: startedAt,
      last_activity_at: startedAt,
      cycle_number: 1,
    });
    const followed = () =>
      drive([
        snapshot([row(100)], {
          [WORKSPACE]: [event(1n, 'log', { line: 'old one' }), event(2n, 'log', { line: 'old two' })],
        }),
        { kind: 'caughtUp' },
        frame(event(3n, 'log', { line: 'old three' })),
        { kind: 'disconnected' },
        { kind: 'connected' },
      ]);

    it('asks for a restart when the snapshot lists a different run, and ignores what follows', () => {
      // The new run's seq starts at 1 again: reduced on the old cursor, every
      // event up to seq 3 would vanish.
      const before = followed();
      const resnapshot = reduceAutoScanFrame(
        before,
        snapshot([row(200)], { [WORKSPACE]: [event(1n, 'log', { line: 'new one' })] }),
      );

      expect(resnapshot.restartRequired).toBe(true);
      expect(texts(resnapshot)).toEqual(['old one', 'old two', 'old three']);

      const after = drive(
        [{ kind: 'caughtUp' }, frame(event(4n, 'log', { line: 'new four' }))],
        resnapshot,
      );
      expect(after).toBe(resnapshot);
    });

    it('asks for a restart when a new run follows a snapshot that dropped the row', () => {
      const stopped = reduceAutoScanFrame(followed(), snapshot([]));
      expect(stopped.restartRequired).toBe(false);

      const restarted = reduceAutoScanFrame(stopped, snapshot([row(200)]));

      expect(restarted.restartRequired).toBe(true);
    });

    it('keeps following the same run with no restart and no duplicate line', () => {
      const resnapshot = reduceAutoScanFrame(
        followed(),
        snapshot([row(100)], {
          [WORKSPACE]: [
            event(2n, 'log', { line: 'old two' }),
            event(3n, 'log', { line: 'old three' }),
            event(4n, 'log', { line: 'old four' }),
          ],
        }),
      );

      expect(resnapshot.restartRequired).toBe(false);
      expect(texts(resnapshot)).toEqual(['old one', 'old two', 'old three', 'old four']);
      expect(resnapshot.lastSeq).toBe(4n);
    });

    it('does not restart a fresh mount whose first snapshot lists the run', () => {
      // A remount starts with no cursor: its first snapshot is the run to follow.
      const state = drive([
        snapshot([row(200)], { [WORKSPACE]: [event(1n, 'log', { line: 'new one' })] }),
        snapshot([row(200)]),
      ]);

      expect(state.restartRequired).toBe(false);
      expect(texts(state)).toEqual(['new one']);
    });
  });

  it('still replays buffered events for a workspace literally named __proto__', () => {
    // Hardening must not silently drop a workspace the agent really reported —
    // `autoscanFrames.ts` goes out of its way to keep that key.
    const state = initialAutoScanDetailState('__proto__');
    const replayed = reduceAutoScanFrame(state, {
      kind: 'snapshot',
      scans: [],
      events: Object.fromEntries([
        ['__proto__', [event(1n, 'log', { line: 'hostile' }, '__proto__')]],
      ]),
    });

    expect(texts(replayed)).toEqual(['hostile']);
  });
});

describe('stopped', () => {
  const listed = (nextScanAt: string): DetailFrame => ({
    kind: 'snapshot',
    scans: [
      {
        project_name: WORKSPACE,
        status: 'scanning',
        started_at: 1,
        last_activity_at: 1,
        cycle_number: 5,
        next_scan_at: nextScanAt,
      },
    ],
    events: {},
  });
  const scanning = () =>
    drive([
      listed('2026-07-08T12:05:00Z'),
      frame(event(1n, 'phase', { phase: 'scan_started', cycle_number: 5 })),
    ]);

  it.each<[string, DetailFrame]>([
    [
      'a scan_stopped event',
      frame(event(2n, 'phase', { phase: 'scan_stopped', cycle_number: 5, next_scan_at: null })),
    ],
    // The Stop this screen sent succeeded, but its event may never arrive.
    ['a local stopped frame', { kind: 'stopped' }],
  ])('%s leaves no countdown and no phase running', (_, stop) => {
    const before = scanning();
    expect(before.activePhase).toBe('scan');

    const after = reduceAutoScanFrame(before, stop);

    expect(after.stopped).toBe(true);
    expect(after.nextScanAt).toBeUndefined();
    expect(after.activePhase).toBeUndefined();
  });

  it('starts stopped when the first snapshot does not list the scan', () => {
    // A reload of a stopped scan's page: no Stop ran here and no scan_stopped
    // event will come, so the snapshot alone must hide the countdown and controls.
    const reloaded = reduceAutoScanFrame(initialAutoScanDetailState(WORKSPACE), {
      kind: 'snapshot',
      scans: [],
      events: {},
    });

    expect(reloaded.stopped).toBe(true);
    expect(reloaded.nextScanAt).toBeUndefined();
  });

  it('takes the countdown from a Run now answer, unless the scan is stopped', () => {
    const rescheduled = reduceAutoScanFrame(scanning(), {
      kind: 'rescheduled',
      nextScanAt: '2026-07-08T12:01:00Z',
    });
    expect(rescheduled.nextScanAt).toBe('2026-07-08T12:01:00Z');

    // A late answer must not bring a countdown back to a stopped scan.
    const stopped = reduceAutoScanFrame(rescheduled, { kind: 'stopped' });
    const late = reduceAutoScanFrame(stopped, {
      kind: 'rescheduled',
      nextScanAt: '2026-07-08T12:02:00Z',
    });
    expect(late.nextScanAt).toBeUndefined();
  });

  it('is cleared only by a snapshot that lists the scan again', () => {
    const stopped = reduceAutoScanFrame(scanning(), { kind: 'stopped' });

    // A reconnect while the scan stays stopped: the agent no longer lists it.
    const reconnected = reduceAutoScanFrame(stopped, { kind: 'snapshot', scans: [], events: {} });
    expect(reconnected.stopped).toBe(true);

    // Started again elsewhere.
    const restarted = reduceAutoScanFrame(reconnected, listed('2026-07-08T12:10:00Z'));
    expect(restarted.stopped).toBe(false);
    expect(restarted.nextScanAt).toBe('2026-07-08T12:10:00Z');
  });
});

describe('phase timeline', () => {
  it('renders in the fixed order regardless of arrival order', () => {
    const state = drive([
      frame(
        event(1n, 'issue', {
          identifier: 'ISS-1',
          title: 't',
          step: 'session_spawn',
          status: 'ok',
        }),
      ),
      frame(
        event(2n, 'issue', {
          identifier: 'ISS-1',
          title: 't',
          step: 'state_update',
          status: 'failed',
        }),
      ),
    ]);

    expect(orderedPhases(state).map((phase) => phase.key)).toEqual([...PHASE_ORDER]);
    expect(state.phases.spawn).toBe('ok');
    expect(state.phases.state).toBe('failed');
  });

  it('resets every phase on a new cycle but keeps recent issues', () => {
    const afterBusy = drive(BUSY_CYCLE);
    expect(afterBusy.recentIssues).toHaveLength(2);

    const restarted = reduceAutoScanFrame(
      afterBusy,
      frame(event(7n, 'phase', { phase: 'scan_started', cycle_number: 5 })),
    );

    expect(restarted.phases).toEqual({
      scan: 'active',
      state: 'pending',
      label: 'pending',
      worktree: 'pending',
      spawn: 'pending',
    });
    expect(restarted.recentIssues).toHaveLength(2);
    expect(restarted.cycleNumber).toBe(5);
  });

  it('marks untouched phases skipped and logs twice on an idle cycle', () => {
    const state = drive([
      frame(event(1n, 'phase', { phase: 'scan_started', cycle_number: 9 })),
      frame(event(2n, 'phase', { phase: 'scan_completed', cycle_number: 9, issues_processed: 0 })),
    ]);

    expect(state.phases).toEqual({
      scan: 'ok',
      state: 'skipped',
      label: 'skipped',
      worktree: 'skipped',
      spawn: 'skipped',
    });
    // One event, two log lines — which is exactly why the line key cannot be `seq`.
    expect(texts(state).slice(1)).toEqual([
      '--- Scan #9 completed ---',
      'no matching issues — skipping remaining stages',
    ]);
    expect(new Set(state.logLines.map((line) => line.id)).size).toBe(state.logLines.length);
    expect(state.activePhase).toBeUndefined();
  });

  it('counts down to the next cycle after a failed one', () => {
    // The agent reschedules a failed cycle too; without this event the screen
    // counted down to a time already past.
    const state = drive([
      frame(event(1n, 'phase', { phase: 'scan_started', cycle_number: 6 })),
      frame(
        event(2n, 'phase', {
          phase: 'scan_failed',
          cycle_number: 6,
          next_scan_at: '2026-07-08T12:10:00Z',
        }),
      ),
    ]);

    expect(state.nextScanAt).toBe('2026-07-08T12:10:00Z');
    expect(state.activePhase).toBeUndefined();
    expect(state.phases.scan).toBe('failed');
    expect(state.phases.state).toBe('pending');
    expect(state.stopped).toBe(false);
  });

  it('leaves pending phases alone when the cycle did work', () => {
    const state = drive(BUSY_CYCLE);
    expect(state.phases.state).toBe('ok');
    expect(state.phases.label).toBe('pending');
    expect(state.nextScanAt).toBe('2026-07-08T12:05:00Z');
  });

  it('does not key the phase map by a wire-supplied step name', () => {
    // A member assignment keyed by `step` would reach Object.prototype's
    // `__proto__` setter and re-parent the map.
    const state = drive([
      frame(
        event(1n, 'issue', {
          identifier: 'ISS-1',
          title: 't',
          step: '__proto__',
          status: 'started',
        }),
      ),
    ]);

    expect(Object.getPrototypeOf(state.phases)).toBe(Object.prototype);
    expect(Object.keys(state.phases).sort()).toEqual([...PHASE_ORDER].sort());
    expect(state.recentIssues).toHaveLength(1);
  });
});

describe('log lines', () => {
  it('formats worktree, session and issue events like the mobile clients', () => {
    const state = drive([
      frame(event(1n, 'worktree', { identifier: 'ISS-1', path: '/w/ISS-1' })),
      frame(event(2n, 'session', { identifier: 'ISS-1', session_id: 's-1', pid: 4242 })),
      frame(event(3n, 'session', { identifier: 'ISS-2', session_id: 's-2' })),
      frame(
        event(4n, 'issue', {
          identifier: 'ISS-3',
          title: 't',
          step: 'label_removal',
          status: 'ok',
          error: "label 'AutoPipeline' not present on issue",
        }),
      ),
    ]);

    expect(texts(state)).toEqual([
      'worktree: /w/ISS-1',
      'session: s-1 (pid=4242)',
      'session: s-2',
      "ISS-3 label_removal ok [label 'AutoPipeline' not present on issue]",
    ]);
  });

  it('trims the oldest line past the ring cap and never recycles an id', () => {
    const overflow = LOG_RING_MAX + 5;
    const frames = Array.from({ length: overflow }, (_, index) =>
      frame(event(BigInt(index + 1), 'log', { line: `line-${String(index)}` })),
    );
    const state = reduceAutoScanFrames(initialAutoScanDetailState(WORKSPACE), frames);

    expect(state.logLines).toHaveLength(LOG_RING_MAX);
    expect(state.logLines[0]?.text).toBe('line-5');
    expect(state.logLines[0]?.id).toBe(5);
    expect(state.nextLogId).toBe(overflow);
  });

  it('ignores an event whose payload fails its schema', () => {
    const state = drive([
      frame(event(1n, 'log', { level: 'info' })),
      frame(event(2n, 'mystery', {})),
    ]);
    expect(state.logLines).toHaveLength(0);
    // The cursor still advances: the agent will not resend these, so holding the
    // mark back would make every reconnect replay them again.
    expect(state.lastSeq).toBe(2n);
  });
});

describe('connection state', () => {
  it('walks connecting → replaying → connected and back on a drop', () => {
    let state = initialAutoScanDetailState(WORKSPACE);
    expect(state.connection).toBe('connecting');

    state = reduceAutoScanFrame(state, { kind: 'connected' });
    expect(state.connection).toBe('connecting');

    state = reduceAutoScanFrame(state, { kind: 'snapshot', scans: [], events: {} });
    expect(state.connection).toBe('replaying');

    state = reduceAutoScanFrame(state, { kind: 'caughtUp' });
    expect(state.connection).toBe('connected');

    state = reduceAutoScanFrame(state, { kind: 'disconnected' });
    expect(state.connection).toBe('disconnected');
  });

  it('returns the same state object when a batch changes nothing', () => {
    const state = drive(BUSY_CYCLE);
    expect(reduceAutoScanFrames(state, [])).toBe(state);
    expect(reduceAutoScanFrames(state, [frame(event(1n, 'log', { line: 'old' }))])).toBe(state);
  });
});
