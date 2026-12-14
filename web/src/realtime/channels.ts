/**
 * The four realtime channels, wired to WEB-03's credential seams.
 *
 * The SPA is same-origin with the relay (WEB-02), so every URL is built from
 * `window.location.origin`. The axis split is the one the fixtures encode:
 * agent channels go through the relay path rewrite, while the user-events
 * channel is built in `direct` mode *against the same origin* and is therefore
 * never rewritten.
 *
 * Tokens are resolved per connect attempt, inside `buildUrl`, because a WS URL
 * carries its credential in the query string and cannot be re-authenticated
 * mid-handshake. That is also the only place a dead session can be noticed on
 * this axis: browsers expose no upgrade status, so a rejected token arrives as
 * an ordinary abnormal close.
 */
import { getAccessToken } from '../auth/sessionTransport';
import { clearAgentToken } from '../auth/agentTokens';
import { useSessionStore } from '../auth/sessionStore';
import { ensureFreshUserToken } from '../auth/userTokens';
import { AutoScanCursor, buildSubscribeMessage } from '../protocol/autoscanFrames';
import { buildWebSocketUrl } from '../protocol/relayUrls';
import {
  encodeTerminalFrame,
  type TerminalOutboundFrame,
} from '../protocol/terminalCodec';
import { WS_CLOSE } from '../protocol/closeCodes';
import { onAgentSecurityChange } from '../securechannel/runtime';
import {
  notePlaintextAnswer,
  noteStrictRefusal,
  onStrictHintChange,
} from '../securechannel/strictMode';
import { Purpose } from '../securechannel/secureChannel';
import { agentChannelTarget } from '../securechannel/secureConnect';
import { useConnectionStore } from './connectionStore';
import { registerDisposable, unregisterDisposable } from './liveChannels';
import {
  WebSocketChannel,
  type ChannelSend,
  type ChannelState,
  type WebSocketChannelOptions,
} from './webSocketChannel';

/** Same-origin base; the Vite dev proxy and the production Caddy site both front the relay. */
function originBase(): string {
  return window.location.origin;
}

function publishState(name: string, state: ChannelState): void {
  useConnectionStore.getState().setChannelState(name, state);
}

/**
 * Close a channel and drop its connection-store entry.
 *
 * Both halves matter: without the disconnect a PTY or auto-scan socket outlives
 * sign-out still authorised (the relay only authenticates at handshake), and
 * without `forgetChannel` the store accumulates one dead entry per session ever
 * opened, for the life of the tab.
 */
function disposeChannel(owner: { dispose: () => void }, channel: WebSocketChannel): void {
  unregisterDisposable(owner);
  channel.disconnect();
  useConnectionStore.getState().forgetChannel(channel.name);
}

type ChannelOverrides = Partial<
  Pick<WebSocketChannelOptions, 'socketFactory' | 'scheduler' | 'random'>
>;

/**
 * Connect again when the route of this agent changed between plaintext and
 * secure, or when the list hint of strict mode changed for it.
 */
function agentResumeSignal(agentId: string): (listener: () => void) => () => void {
  return (listener) => {
    const stopSecurity = onAgentSecurityChange((changed) => {
      if (changed === null || changed === agentId) listener();
    });
    const stopHint = onStrictHintChange((changed) => {
      if (changed === agentId) listener();
    });
    return () => {
      stopSecurity();
      stopHint();
    };
  };
}

/**
 * PROTOCOL.md "Secure channel strict mode": `4026` says that the agent takes
 * only secure connections. Not an auth failure: the channel keeps its token
 * and reconnects, and `agentChannelTarget` spaces the plaintext tries.
 */
function agentCloseHook(agentId: string): (code: number) => void {
  return (code) => {
    if (code === WS_CLOSE.secureChannelRequired) noteStrictRefusal(agentId);
  };
}

/** Traffic from the agent proves that it is not in strict mode now. */
function watchAgentTraffic(channel: WebSocketChannel, agentId: string): void {
  channel.subscribe((event) => {
    if (event.kind === 'message' || event.kind === 'binary') notePlaintextAnswer(agentId);
  });
}

async function userToken(): Promise<string | null> {
  // Pre-emptive, like the mobile URL providers: a token that expires seconds
  // after the handshake would strand the socket until the next close.
  //
  // The outcome has to be honoured, not discarded. `/api/auth/refresh` is in
  // `UNAUTHENTICATED_PATHS`, so its 401 never reaches the REST teardown — and
  // the close code that would say so never reaches a browser either (4001 is
  // sent pre-accept and arrives as 1006). This is the only place a dead
  // session is observable on this axis; without it the channel would reconnect
  // forever presenting a token the server has already rejected, behind a UI
  // that still looks signed in. Only `terminal` acts: `transient` is a flaky
  // network and must not sign anyone out.
  const outcome = await ensureFreshUserToken();
  if (outcome.kind === 'terminal') {
    useSessionStore.getState().invalidateUserSession('tokenRejected');
    return null;
  }
  return getAccessToken();
}

export const USER_EVENTS_CHANNEL = 'user-events';

export function createUserEventsChannel(overrides: ChannelOverrides = {}): WebSocketChannel {
  return new WebSocketChannel({
    name: USER_EVENTS_CHANNEL,
    axis: 'user',
    buildUrl: async () => {
      const token = await userToken();
      if (token === null) return null;
      return buildWebSocketUrl({
        base: originBase(),
        mode: 'direct',
        path: 'ws/user-events',
        token,
      });
    },
    onStateChange: publishState,
    ...overrides,
  });
}

export function agentEventsChannelName(agentId: string): string {
  return `agent-events:${agentId}`;
}

export function createAgentEventsChannel(
  agentId: string,
  overrides: ChannelOverrides = {},
): WebSocketChannel {
  const channel = new WebSocketChannel({
    name: agentEventsChannelName(agentId),
    axis: 'agent',
    buildUrl: () =>
      agentChannelTarget(originBase(), {
        agentId,
        purpose: Purpose.events,
      }),
    resumeSignal: agentResumeSignal(agentId),
    onStateChange: publishState,
    onClearAgentToken: () => {
      clearAgentToken(agentId);
    },
    onClose: agentCloseHook(agentId),
    ...overrides,
  });
  watchAgentTraffic(channel, agentId);
  return channel;
}

export function sessionChannelName(agentId: string, sessionId: string): string {
  return `session:${agentId}:${sessionId}`;
}

/** The per-session socket's URL builder, shared by the PTY and chat channels. */
function sessionSocketUrl(
  agentId: string,
  sessionId: string,
): WebSocketChannelOptions['buildUrl'] {
  return () =>
    agentChannelTarget(originBase(), {
      agentId,
      purpose: Purpose.sessionIo,
      sessionId,
    });
}

/**
 * Binary PTY channel.
 *
 * The client is the sole PTY size authority: the agent spawns every session at
 * 24×80 and never reports a size back, so the measured grid has to be
 * re-asserted on every open or a reconnect silently leaves a full-screen TUI
 * drawing into 24 rows. `onOpen` covers the socket-open case from this channel's
 * own cache; WEB-05 owns the replay state machine and its two extra re-assert
 * points (first inbound binary while reconnecting, and `replayEnd`), which it
 * drives through `setSize` because its model caches the measured grid *before*
 * the resize debounce and can therefore be ahead of this cache.
 */
export class SessionIoChannel {
  readonly channel: WebSocketChannel;
  private rows = 0;
  private cols = 0;

  constructor(agentId: string, sessionId: string, overrides: ChannelOverrides = {}) {
    this.channel = new WebSocketChannel({
      name: sessionChannelName(agentId, sessionId),
      axis: 'agent',
      binary: true,
      buildUrl: sessionSocketUrl(agentId, sessionId),
      resumeSignal: agentResumeSignal(agentId),
      onOpen: () => {
        this.resendCachedSize();
      },
      onStateChange: publishState,
      onClearAgentToken: () => {
        clearAgentToken(agentId);
      },
      onClose: agentCloseHook(agentId),
      ...overrides,
    });
    watchAgentTraffic(this.channel, agentId);
    registerDisposable(this);
  }

  send(frame: TerminalOutboundFrame): boolean {
    return this.channel.send(encodeTerminalFrame(frame));
  }

  /** Cache the measured grid and push it now. Callers debounce; this does not. */
  setSize(rows: number, cols: number): void {
    this.rows = Math.max(1, rows);
    this.cols = Math.max(1, cols);
    this.resendCachedSize();
  }

  /** Re-push the last measured grid. No-op before the first measurement. */
  private resendCachedSize(): void {
    if (this.rows <= 0 || this.cols <= 0) return;
    this.send({ kind: 'resize', rows: this.rows, cols: this.cols });
  }

  dispose(): void {
    disposeChannel(this, this.channel);
  }
}

/** Distinct from {@link sessionChannelName}: a chat model and a PTY model never share a key. */
export function chatChannelName(agentId: string, sessionId: string): string {
  return `chat:${agentId}:${sessionId}`;
}

/**
 * The same per-session socket as {@link SessionIoChannel}, carrying chat
 * commands and frames instead of PTY bytes. No resize is ever sent on it;
 * `onOpen` is where the owner puts its `sync` so it is the first frame out.
 */
export class ChatSessionChannel {
  readonly channel: WebSocketChannel;

  constructor(
    agentId: string,
    sessionId: string,
    onOpen: (send: ChannelSend) => void,
    overrides: ChannelOverrides = {},
  ) {
    this.channel = new WebSocketChannel({
      name: chatChannelName(agentId, sessionId),
      axis: 'agent',
      binary: true,
      buildUrl: sessionSocketUrl(agentId, sessionId),
      resumeSignal: agentResumeSignal(agentId),
      onOpen,
      onStateChange: publishState,
      onClearAgentToken: () => {
        clearAgentToken(agentId);
      },
      onClose: agentCloseHook(agentId),
      ...overrides,
    });
    watchAgentTraffic(this.channel, agentId);
    registerDisposable(this);
  }

  send(frame: Uint8Array): boolean {
    return this.channel.send(frame);
  }

  dispose(): void {
    disposeChannel(this, this.channel);
  }
}

export function autoscanChannelName(agentId: string): string {
  return `autoscan:${agentId}`;
}

/**
 * Auto-scan stream.
 *
 * The subscribe frame is the first thing sent on every open — the agent only
 * waits 200 ms for it directly, 1 s through the relay — and it is rebuilt from
 * the live wire cursor, so a reconnect resumes at the true high-water mark
 * instead of the value captured when the channel was created.
 */
export class AutoScanChannel {
  readonly channel: WebSocketChannel;
  readonly cursor: AutoScanCursor;
  private subscribe: readonly string[] = [];

  constructor(
    agentId: string,
    options: {
      subscribe?: readonly string[];
      resumeFromSeq?: Readonly<Record<string, bigint>>;
    } & ChannelOverrides = {},
  ) {
    const { subscribe = [], resumeFromSeq = {}, ...overrides } = options;
    this.subscribe = subscribe;
    this.cursor = new AutoScanCursor(resumeFromSeq);
    this.channel = new WebSocketChannel({
      name: autoscanChannelName(agentId),
      axis: 'agent',
      buildUrl: () =>
        agentChannelTarget(originBase(), {
          agentId,
          purpose: Purpose.autoscan,
        }),
      resumeSignal: agentResumeSignal(agentId),
      onOpen: (send) => {
        send(buildSubscribeMessage(this.subscribe, this.cursor));
      },
      onStateChange: publishState,
      onClearAgentToken: () => {
        clearAgentToken(agentId);
      },
      onClose: agentCloseHook(agentId),
      ...overrides,
    });
    watchAgentTraffic(this.channel, agentId);
    registerDisposable(this);
  }

  /**
   * Open (or re-open) the socket, re-registering as a disposable first.
   *
   * The re-register is what makes reviving a disposed channel safe. Callers
   * re-arm this object after `stopAllRealtime()` rather than building a new one,
   * and `dispose()` has already removed it from the registry by then — so
   * reaching for `channel.connect()` directly would put a live, still-authorised
   * socket somewhere `stopAllRealtime()` can no longer see. `registerDisposable`
   * is a `Set.add`, so calling this on a healthy channel is a no-op.
   */
  connect(): void {
    registerDisposable(this);
    this.channel.connect();
  }

  /** Replace the subscription set; the server treats each frame as a full replace. */
  setSubscribe(workspaces: readonly string[]): void {
    this.subscribe = [...workspaces];
    this.channel.send(buildSubscribeMessage(this.subscribe, this.cursor));
  }

  dispose(): void {
    disposeChannel(this, this.channel);
  }
}
