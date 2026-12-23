/**
 * One secure connection, shaped like the WebSocket that carries it.
 *
 * It runs the five steps of PROTOCOL.md "Secure channel connection order" on a
 * raw socket and then shows the layer above the same messages as a plaintext
 * route: `onopen` fires after the open result `ok`, `onmessage` gives each
 * decrypted message, and `send` encrypts. A check that fails closes the
 * connection. Nothing here ever falls back to plaintext.
 */
import { WS_CLOSE } from '../protocol/closeCodes';
import { onTabVisibility } from '../realtime/tabVisibility';
import { realScheduler, type Scheduler, type WebSocketLike } from '../realtime/webSocketChannel';
import { elapsedNow } from './clock';
import type { Bytes, X25519KeyPair } from './noiseIk';
import {
  DeviceHandshake,
  MAX_MESSAGE_LEN,
  Purpose,
  buildPrologue,
  type DeviceHello,
  type MessageSealer,
  type SecureChannel,
} from './secureChannel';

export const HANDSHAKE_TIMEOUT_MS = 10_000;
export const OPEN_RESULT_TIMEOUT_MS = 10_000;
export const PING_INTERVAL_MS = 30_000;
export const UNCONFIRMED_RECORD_LIMIT_MS = 90_000;

/**
 * PROTOCOL.md "Secure channel flow control". Sizes are whole records as they
 * are on the wire. A sender holds its message records back while this many
 * bytes are unconfirmed; a receiver confirms at once after this many bytes.
 */
export const FLOW_WINDOW_BYTES = 524_288;
export const FLOW_ACK_STEP_BYTES = 131_072;

/** The browser's own send buffer stays below this, so a hand-over is near the wire. */
const SOCKET_BUFFER_LIMIT_BYTES = 262_144;
const SOCKET_BUFFER_POLL_MS = 50;

const LIVENESS_TICK_MS = 5_000;
/** A tick or a timeout this late means that the browser held the timers back. */
const LATE_TIMER_MS = 15_000;
const MIN_WAKE_PING_GAP_MS = 1_000;

const WS_READY_CONNECTING = 0;
const WS_READY_OPEN = 1;
const WS_READY_CLOSED = 3;
const WS_CLOSE_ABNORMAL = 1006;

export const PURPOSE_NAME = {
  [Purpose.sessionIo]: 'session_io',
  [Purpose.sessionsList]: 'sessions_list',
  [Purpose.events]: 'events',
  [Purpose.autoscan]: 'autoscan',
  [Purpose.requests]: 'requests',
} as const satisfies Record<Purpose, string>;

/** The refusal codes of an open result, with the close code the agent then uses. */
const REFUSAL_CLOSE_CODE: Readonly<Record<string, number>> = {
  device_not_enrolled: WS_CLOSE.secureChannelDeviceNotEnrolled,
  pairing_refused: WS_CLOSE.secureChannelPairingRefused,
  approval_refused: WS_CLOSE.secureChannelPairingRefused,
  open_refused: WS_CLOSE.secureChannelOpenRefused,
  browsers_refused: WS_CLOSE.secureChannelOpenRefused,
};

export interface OpenRequest {
  /** The relay device ID of this install. */
  device_id: string;
  /** Only on a `requests` connection, and only when the device enrols. */
  pairing_secret?: string;
  /**
   * The approval ticket that this device holds for the agent. Only on a
   * `requests` connection, and never with a pairing secret.
   */
  approval_ticket?: string;
}

/** The open request as the JSON text of the first record. It names only the fields that are set. */
export function encodeOpenRequest(request: OpenRequest): string {
  const { device_id, pairing_secret, approval_ticket } = request;
  return JSON.stringify({
    device_id,
    ...(pairing_secret === undefined ? {} : { pairing_secret }),
    ...(approval_ticket === undefined ? {} : { approval_ticket }),
  });
}

/**
 * What the connection learned inside the channel. Unlike a close code, each of
 * these is a fact about the agent that holds the expected key, except
 * `handshakeFailed`, which says that nobody proved that key.
 */
export type SecureSocketOutcome =
  | { kind: 'handshakeFailed' }
  | { kind: 'handshakeDone' }
  /** `reason`: what the open result gave with the error `approval_refused`. */
  | { kind: 'refused'; error: string; reason?: string }
  | { kind: 'opened' };

export interface SecureSocketOptions {
  /** The transport, not yet open. The secure socket takes over its handlers. */
  raw: WebSocketLike;
  purpose: Purpose;
  agentId: string;
  /** For `session_io` only. */
  sessionId?: string;
  deviceKey: X25519KeyPair;
  agentPublicKey: Bytes;
  hello: DeviceHello;
  openRequest: OpenRequest;
  /** How `onmessage` gives a message: an `ArrayBuffer`, or JSON text. */
  messages: 'binary' | 'text';
  /**
   * Check that each text message is JSON before the layer above sees it. A
   * consumer that parses every message itself turns this off and calls
   * `failRecord` for a message that it cannot read.
   */
  validateJson?: boolean;
  onOutcome?: (outcome: SecureSocketOutcome) => void;
  /** The raw socket opened: the relay accepted the token. */
  onTransportOpen?: () => void;
  /**
   * Milliseconds on a clock that also counts the time the device slept. The
   * default is `elapsedNow`; `performance.now()` alone can stop in a sleep.
   */
  now?: () => number;
  scheduler?: Scheduler;
  /** Calls the listener with `false` each time the page runs again after a pause. */
  visibility?: (listener: (hidden: boolean) => void) => () => void;
}

type Phase = 'connecting' | 'handshake' | 'opening' | 'open' | 'closed';

interface SentRecord {
  /** `recordsSent` after this record: a ping count of this value confirms it. */
  count: number;
  /** The record on the wire, with its tag. */
  size: number;
  /** When the record was handed to the WebSocket. */
  at: number;
}

/**
 * Every sign that the page runs again after a pause: the tab is visible, the
 * window has the focus, the browser thawed or restored the page, the network
 * is back. Each one makes the connection check its oldest unconfirmed record
 * at once, without waiting for a timer that the pause held back.
 */
function onPageWake(listener: (hidden: boolean) => void): () => void {
  const stopVisibility = onTabVisibility(listener);
  if (typeof window === 'undefined' || typeof document === 'undefined') return stopVisibility;
  const woke = (): void => {
    listener(false);
  };
  const windowEvents = ['focus', 'pageshow', 'online'] as const;
  for (const type of windowEvents) window.addEventListener(type, woke);
  document.addEventListener('resume', woke);
  return () => {
    stopVisibility();
    for (const type of windowEvents) window.removeEventListener(type, woke);
    document.removeEventListener('resume', woke);
  };
}

/** A handler of the layer above that throws must not stop the connection. */
function isolate(run: () => void): void {
  try {
    run();
  } catch (error) {
    queueMicrotask(() => {
      throw error;
    });
  }
}

function frameBytes(data: unknown): Bytes | null {
  if (data instanceof ArrayBuffer) return new Uint8Array(data);
  if (ArrayBuffer.isView(data)) {
    return new Uint8Array(new Uint8Array(data.buffer, data.byteOffset, data.byteLength));
  }
  return null;
}

function toBytes(data: string | ArrayBufferView): Bytes {
  if (typeof data === 'string') return new TextEncoder().encode(data);
  // A copy: encryption is asynchronous and the caller may reuse its buffer.
  return new Uint8Array(new Uint8Array(data.buffer, data.byteOffset, data.byteLength));
}

export class SecureSocket implements WebSocketLike {
  binaryType = 'arraybuffer';
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: unknown }) => void) | null = null;
  onclose: ((event: { code: number; reason: string }) => void) | null = null;
  onerror: (() => void) | null = null;

  private readonly options: SecureSocketOptions;
  private readonly raw: WebSocketLike;
  private readonly handshake: DeviceHandshake;
  private readonly now: () => number;
  private readonly scheduler: Scheduler;
  private phase: Phase = 'connecting';
  private channel: SecureChannel | null = null;
  // Handshake messages and records are read one after the other, and the close
  // of the raw socket waits behind them: an open result that arrived just
  // before the close is still read.
  private inbound: Promise<void> = Promise.resolve();
  // The one ordered writer is `pump`. It seals one record and hands it to the
  // socket before it seals the next, so the wire order is the counter order.
  // The fragments of one message stay together; only a ping goes between two
  // of them. A message record waits while the window is full. A ping never
  // waits.
  private outbox: Bytes[] = [];
  private sealing: MessageSealer | null = null;
  private pingWanted = false;
  private pumping = false;
  private wakePump: (() => void) | null = null;
  private cancelBufferPoll: (() => void) | null = null;
  private unconfirmed: SentRecord[] = [];
  private unconfirmedBytes = 0;
  // The wire bytes that arrived since this side sent its last ping.
  private receivedSincePing = 0;
  private cancelStepTimer: (() => void) | null = null;
  private cancelTick: (() => void) | null = null;
  private stopVisibility: (() => void) | null = null;
  private lastPingAt = 0;
  private lastTickAt = 0;

  constructor(options: SecureSocketOptions) {
    this.options = options;
    this.raw = options.raw;
    this.now = options.now ?? elapsedNow;
    this.scheduler = options.scheduler ?? realScheduler;
    this.handshake = new DeviceHandshake({
      deviceKey: options.deviceKey,
      agentPublicKey: options.agentPublicKey,
      prologue: buildPrologue(options.purpose, options.agentId, options.sessionId ?? ''),
    });

    const raw = this.raw;
    raw.binaryType = 'arraybuffer';
    raw.onopen = () => {
      this.startHandshake();
    };
    raw.onmessage = (event) => {
      // A text message is never agent data: only the relay can send one.
      const frame = frameBytes(event.data);
      if (frame === null) return;
      this.inbound = this.inbound
        .then(() => this.readFrame(frame))
        .catch(() => {
          this.failRecord();
        });
    };
    raw.onerror = () => {
      isolate(() => this.onerror?.());
    };
    raw.onclose = (event) => {
      this.inbound = this.inbound.then(() => {
        this.rawClosed(event.code, event.reason);
      });
    };
  }

  get readyState(): number {
    if (this.phase === 'open') return WS_READY_OPEN;
    return this.phase === 'closed' ? WS_READY_CLOSED : WS_READY_CONNECTING;
  }

  send(data: string | ArrayBufferView): void {
    if (this.phase !== 'open' || this.channel === null) return;
    const message = toBytes(data);
    if (message.length > MAX_MESSAGE_LEN) {
      // Over the 16 MiB limit of one message. Nothing goes on the wire.
      isolate(() => this.onerror?.());
      return;
    }
    this.enqueue(message);
  }

  close(code: number = WS_CLOSE.normal, reason = ''): void {
    if (this.phase === 'closed') return;
    this.release();
    try {
      this.raw.close(code, reason);
    } catch {
      // The raw socket closed already.
    }
  }

  /** For a consumer that reads the JSON itself: a message that it cannot read. */
  failRecord(): void {
    this.fail(WS_CLOSE.secureChannelRecordInvalid, 'secure_channel_record_invalid');
  }

  private startHandshake(): void {
    if (this.phase !== 'connecting') return;
    this.phase = 'handshake';
    this.options.onTransportOpen?.();
    this.armStepTimer(HANDSHAKE_TIMEOUT_MS, WS_CLOSE.secureChannelHandshakeFailed, true);
    this.handshake.start(this.options.hello).then(
      (message1) => {
        if (this.phase !== 'handshake') return;
        this.sendRaw(message1);
      },
      () => {
        this.fail(WS_CLOSE.secureChannelHandshakeFailed, 'secure_channel_handshake_failed');
      },
    );
  }

  private async readFrame(frame: Bytes): Promise<void> {
    if (this.phase === 'closed') return;
    if (this.phase === 'connecting' || this.phase === 'handshake') {
      await this.readMessage2(frame);
      return;
    }
    const channel = this.channel;
    if (channel === null) return;
    // Checked when a record arrives, and not only on a timer: a record that the
    // relay held back for too long is refused here, whatever the timers did.
    if (this.unconfirmedTooLong()) {
      this.fail(WS_CLOSE.secureChannelTimeout, 'secure_channel_timeout');
      return;
    }
    let message: Bytes | null;
    try {
      message = await channel.open(frame);
    } catch {
      this.failRecord();
      return;
    }
    if (this.isClosed()) return;
    // A confirmation can make room in the window: the writer looks again.
    this.dropConfirmed();
    this.wakePump?.();
    // The receiver rule: the sender waits for this confirmation, so it goes
    // out at once and not with the next 30-second ping.
    this.receivedSincePing += frame.length;
    if (this.receivedSincePing >= FLOW_ACK_STEP_BYTES) this.sendPing();
    if (message !== null) {
      if (this.phase === 'opening') this.readOpenResult(message);
      else this.deliver(message);
    }
    this.pingIfDue();
  }

  private async readMessage2(frame: Bytes): Promise<void> {
    this.clearStepTimer();
    let channel: SecureChannel;
    try {
      channel = await this.handshake.finish(frame);
    } catch {
      if (this.isClosed()) return;
      this.options.onOutcome?.({ kind: 'handshakeFailed' });
      this.fail(WS_CLOSE.secureChannelHandshakeFailed, 'secure_channel_handshake_failed');
      return;
    }
    if (this.isClosed()) return;
    this.channel = channel;
    this.phase = 'opening';
    this.options.onOutcome?.({ kind: 'handshakeDone' });

    this.enqueue(new TextEncoder().encode(encodeOpenRequest(this.options.openRequest)));
    const now = this.now();
    this.lastPingAt = now;
    this.lastTickAt = now;
    this.armStepTimer(OPEN_RESULT_TIMEOUT_MS, WS_CLOSE.secureChannelTimeout, false);
    this.scheduleTick();
    this.stopVisibility = (this.options.visibility ?? onPageWake)((hidden) => {
      if (!hidden) this.wake();
    });
  }

  private readOpenResult(message: Bytes): void {
    let result: unknown;
    try {
      result = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(message));
    } catch {
      this.failRecord();
      return;
    }
    if (typeof result !== 'object' || result === null || Array.isArray(result)) {
      this.failRecord();
      return;
    }
    const { ok, error, reason } = result as { ok?: unknown; error?: unknown; reason?: unknown };
    if (typeof ok !== 'boolean') {
      this.failRecord();
      return;
    }
    this.clearStepTimer();
    if (ok) {
      this.phase = 'open';
      this.options.onOutcome?.({ kind: 'opened' });
      isolate(() => this.onopen?.());
      return;
    }
    const refusal = typeof error === 'string' ? error : 'open_refused';
    this.options.onOutcome?.({
      kind: 'refused',
      error: refusal,
      ...(typeof reason === 'string' ? { reason } : {}),
    });
    // The agent sends nothing more after a refusal, so the device closes at once.
    this.finish(
      REFUSAL_CLOSE_CODE[refusal] ?? WS_CLOSE.secureChannelOpenRefused,
      refusal,
      WS_CLOSE.normal,
    );
  }

  private deliver(message: Bytes): void {
    if (this.options.messages === 'binary') {
      const whole = message.byteOffset === 0 && message.byteLength === message.buffer.byteLength;
      const data = whole ? message.buffer : message.slice().buffer;
      isolate(() => this.onmessage?.({ data }));
      return;
    }
    let text: string;
    try {
      text = new TextDecoder('utf-8', { fatal: true }).decode(message);
      if (this.options.validateJson !== false) JSON.parse(text);
    } catch {
      this.failRecord();
      return;
    }
    isolate(() => this.onmessage?.({ data: text }));
  }

  private enqueue(message: Bytes): void {
    this.outbox.push(message);
    this.kickPump();
  }

  private kickPump(): void {
    if (this.wakePump !== null) this.wakePump();
    else if (!this.pumping) void this.pump();
  }

  private async pump(): Promise<void> {
    if (this.pumping) return;
    this.pumping = true;
    try {
      for (;;) {
        const channel = this.channel;
        if (this.isClosed() || channel === null) return;
        if (this.pingWanted) {
          // Sending any ping starts the count of received bytes again.
          this.pingWanted = false;
          this.receivedSincePing = 0;
          this.lastPingAt = this.now();
          if (!(await this.sendRecord(channel, () => channel.ping()))) return;
          continue;
        }
        if (this.sealing === null) {
          const message = this.outbox.shift();
          if (message === undefined) return;
          // `send` checked the size, so this does not throw.
          this.sealing = channel.sealByFragment(message);
        }
        // The sender rule: no message record while the window is full. The
        // loop comes back here for each fragment, so a ping that became due
        // meanwhile goes first.
        this.dropConfirmed();
        if (this.unconfirmedBytes >= FLOW_WINDOW_BYTES || this.socketBufferFull()) {
          await this.roomOrPing();
          continue;
        }
        const sealer = this.sealing;
        if (!(await this.sendRecord(channel, () => sealer.next()))) return;
        if (sealer.remaining === 0) this.sealing = null;
      }
    } finally {
      this.pumping = false;
    }
  }

  /**
   * Seal one record and hand it to the socket at once. The 90-second clock of
   * the record starts at the hand-over, after any wait for the window.
   */
  private async sendRecord(channel: SecureChannel, seal: () => Promise<Bytes>): Promise<boolean> {
    let record: Bytes;
    try {
      record = await seal();
    } catch {
      this.failRecord();
      return false;
    }
    if (this.isClosed() || !this.sendRaw(record)) return false;
    this.unconfirmed.push({ count: channel.recordsSent, size: record.length, at: this.now() });
    this.unconfirmedBytes += record.length;
    return true;
  }

  private socketBufferFull(): boolean {
    return (this.raw.bufferedAmount ?? 0) > SOCKET_BUFFER_LIMIT_BYTES;
  }

  /**
   * Wait until the writer has a reason to look again: a confirmation arrived,
   * a ping is wanted, or the connection closed. A WebSocket has no event for
   * "buffer drained", so that one is asked again after a short time.
   */
  private roomOrPing(): Promise<void> {
    return new Promise<void>((resolve) => {
      const wake = (): void => {
        if (this.wakePump !== wake) return;
        this.wakePump = null;
        this.cancelBufferPoll?.();
        this.cancelBufferPoll = null;
        resolve();
      };
      this.wakePump = wake;
      if (this.socketBufferFull()) {
        this.cancelBufferPoll = this.scheduler.schedule(() => {
          this.cancelBufferPoll = null;
          wake();
        }, SOCKET_BUFFER_POLL_MS);
      }
    });
  }

  private sendRaw(bytes: Bytes): boolean {
    try {
      this.raw.send(bytes);
      return true;
    } catch {
      this.fail(WS_CLOSE_ABNORMAL, '', WS_CLOSE.normal);
      return false;
    }
  }

  /** A ping is never held back: the writer sends it before the next message record. */
  private sendPing(): void {
    if (this.channel === null || this.isClosed()) return;
    this.pingWanted = true;
    // Marks the ping as on its way, so the 30-second check does not ask twice.
    this.lastPingAt = this.now();
    this.kickPump();
  }

  private pingIfDue(): void {
    if (this.isClosed() || this.channel === null) return;
    if (this.now() - this.lastPingAt >= PING_INTERVAL_MS) this.sendPing();
  }

  private dropConfirmed(): void {
    const acked = this.channel?.recordsAcked ?? 0;
    let oldest = this.unconfirmed[0];
    while (oldest !== undefined && oldest.count <= acked) {
      this.unconfirmedBytes -= oldest.size;
      this.unconfirmed.shift();
      oldest = this.unconfirmed[0];
    }
  }

  private scheduleTick(): void {
    this.cancelTick?.();
    this.cancelTick = this.scheduler.schedule(() => {
      this.cancelTick = null;
      this.tick();
    }, LIVENESS_TICK_MS);
  }

  private unconfirmedTooLong(): boolean {
    this.dropConfirmed();
    const oldest = this.unconfirmed[0];
    return oldest !== undefined && this.now() - oldest.at >= UNCONFIRMED_RECORD_LIMIT_MS;
  }

  /**
   * A browser slows the timers of a hidden tab down to one per minute. Records
   * still arrive and are read meanwhile, so nothing here counts ticks: the
   * 90-second rule compares the time a record went out with the time now, and
   * a ping also goes out when a record arrives (`readFrame`). The agent pings
   * every 30 seconds, so a healthy connection keeps its 30-second rhythm with
   * no timer at all, and each record is confirmed long before the limit.
   */
  private tick(): void {
    if (this.isClosed()) return;
    const now = this.now();
    const late = now - this.lastTickAt >= LATE_TIMER_MS;
    this.lastTickAt = now;
    if (this.unconfirmedTooLong()) {
      this.fail(WS_CLOSE.secureChannelTimeout, 'secure_channel_timeout');
      return;
    }
    if (late) this.sendPing();
    else this.pingIfDue();
    this.scheduleTick();
  }

  /** The tab is visible again: confirm at once, and run the timers afresh. */
  private wake(): void {
    if (this.isClosed() || this.channel === null) return;
    const now = this.now();
    this.lastTickAt = now;
    if (this.unconfirmedTooLong()) {
      this.fail(WS_CLOSE.secureChannelTimeout, 'secure_channel_timeout');
      return;
    }
    if (now - this.lastPingAt >= MIN_WAKE_PING_GAP_MS) this.sendPing();
    this.scheduleTick();
  }

  private armStepTimer(delayMs: number, code: number, handshake: boolean): void {
    this.clearStepTimer();
    const armedAt = this.now();
    this.cancelStepTimer = this.scheduler.schedule(() => {
      this.cancelStepTimer = null;
      if (this.isClosed()) return;
      // A timer that the browser held back proves nothing about the agent.
      const heldBack = this.now() - armedAt >= delayMs + LATE_TIMER_MS;
      if (handshake && !heldBack) this.options.onOutcome?.({ kind: 'handshakeFailed' });
      this.fail(
        code,
        handshake ? 'secure_channel_handshake_failed' : 'secure_channel_timeout',
      );
    }, delayMs);
  }

  private clearStepTimer(): void {
    this.cancelStepTimer?.();
    this.cancelStepTimer = null;
  }

  private isClosed(): boolean {
    return this.phase === 'closed';
  }

  private rawClosed(code: number, reason: string): void {
    if (this.phase === 'closed') return;
    // Only a hint: the relay can send any code. It selects the text that the
    // user sees and nothing else.
    if (this.phase === 'handshake' && code === WS_CLOSE.secureChannelHandshakeFailed) {
      this.options.onOutcome?.({ kind: 'handshakeFailed' });
    }
    this.release();
    isolate(() => this.onclose?.({ code, reason }));
  }

  /** This side found the fault: close with `code` and stop using the channel. */
  private fail(code: number, reason: string, wireCode: number = code): void {
    this.finish(code, reason, wireCode);
  }

  private finish(code: number, reason: string, wireCode: number): void {
    if (this.phase === 'closed') return;
    this.release();
    try {
      this.raw.close(wireCode, reason);
    } catch {
      // The raw socket closed already.
    }
    isolate(() => this.onclose?.({ code, reason }));
  }

  private release(): void {
    this.phase = 'closed';
    this.clearStepTimer();
    this.cancelTick?.();
    this.cancelTick = null;
    this.stopVisibility?.();
    this.stopVisibility = null;
    this.unconfirmed = [];
    this.unconfirmedBytes = 0;
    this.outbox = [];
    this.sealing = null;
    this.pingWanted = false;
    // A writer that waits for room sees the closed connection and stops.
    this.wakePump?.();
    const raw = this.raw;
    raw.onopen = null;
    raw.onmessage = null;
    raw.onclose = null;
    raw.onerror = null;
  }
}
