/**
 * Device approval (PROTOCOL.md "Secure channel device approval"): the approval
 * code that a new device shows, and the agent keys and approval tickets that
 * an enrolled device seals for it with the link secret of that code. A browser
 * is only ever the new device: it cannot approve, so the app opens and never
 * seals.
 *
 * The relay carries the sealed value. It cannot read it, and a value that it
 * made or changed does not open. `tests/protocol_fixtures/secure_channel/device_link.json`
 * pins the code and the seal for all four implementations.
 *
 * A code and a link secret are secrets: nothing here logs them.
 */
import { isValidAgentId } from '../protocol/ids';
import { concatBytes, type Bytes } from './noiseIk';
import { isValidDeviceName } from './secureChannel';

/** The code of a client from before approval tickets: eight fields, no caps. */
export const APPROVAL_CODE_TAG = 'MOBAD';
/** The code with a ninth field: what the new device can read. */
export const APPROVAL_CODE_TAG_CAPS = 'MOBAE';
/** The cap of a device that reads approval tickets. */
export const CAP_TICKET = 'ticket';
export const LINK_SECRET_LEN = 32;
const LINK_LABEL = 'MobaideDeviceLink';
const LINK_VERSION = 0x01;
const NONCE_LEN = 12;
const TAG_LEN = 16;
const DEVICE_KEY_LEN = 32;
const MAX_SEALED_CHARS = 131_072;
const MAX_PLAINTEXT_LEN = 65_536;
const MAX_AGENTS = 64;
const MAX_CAPS = 8;
const MAX_TICKET_CHARS = 1_024;

const LINK_ID_PATTERN = /^[0-9a-f]{32}$/;
const HEX_KEY_PATTERN = /^[0-9a-f]{64}$/;
const DEVICE_ID_PATTERN =
  /^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$/;
const BASE64URL_PATTERN = /^[A-Za-z0-9_-]+$/;
const CAP_PATTERN = /^[a-z0-9_]{1,16}$/;
// ASCII digits, an optional leading "-", no "+", no leading zero, no "-0".
const EXP_UNIX_PATTERN = /^(?:0|-?[1-9][0-9]*)$/;
const INT64_MIN = -(2n ** 63n);
const INT64_MAX = 2n ** 63n - 1n;

export type DevicePlatform = 'android' | 'ios' | 'web';

const PLATFORMS: ReadonlySet<string> = new Set(['android', 'ios', 'web']);

export function isDevicePlatform(value: unknown): value is DevicePlatform {
  return typeof value === 'string' && PLATFORMS.has(value);
}

/** A relay device ID, in the form of the open request. */
export function isValidDeviceId(value: unknown): value is string {
  return typeof value === 'string' && DEVICE_ID_PATTERN.test(value);
}

export function isValidLinkId(value: unknown): value is string {
  return typeof value === 'string' && LINK_ID_PATTERN.test(value);
}

export interface ApprovalCode {
  linkId: string;
  expUnix: number;
  /** The public key of the new device, 64 lowercase hex characters. */
  deviceKey: string;
  /** 64 lowercase hex characters. It stays in memory, and in no log. */
  linkSecret: string;
  deviceId: string;
  platform: DevicePlatform;
  name: string;
  /** What the new device can read. Empty for a `MOBAD` code. */
  caps: string[];
}

export type LinkOrder = 'ticket' | 'sent' | 'queued';

const ORDERS: ReadonlySet<string> = new Set(['ticket', 'sent', 'queued']);

export interface LinkedAgent {
  agentId: string;
  /** The pinned agent key, 64 lowercase hex characters. */
  agentKey: string;
  order: LinkOrder;
  /** The approval ticket for this agent, with the order `ticket` only. */
  ticket?: string;
}

export interface LinkedAgents {
  approvedBy: { name: string; platform: DevicePlatform };
  agents: LinkedAgent[];
}

/** A sealed value that the new device must refuse as a whole. */
export class DeviceLinkError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'DeviceLinkError';
  }
}

export function base64UrlEncode(bytes: Uint8Array): string {
  let binary = '';
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replaceAll('+', '-').replaceAll('/', '_').replace(/=+$/, '');
}

/**
 * Strict base64url with no padding. A text that is not the one encoding of its
 * bytes is refused, so every implementation reads the same values.
 */
export function base64UrlDecode(text: string): Bytes | null {
  if (!BASE64URL_PATTERN.test(text) || text.length % 4 === 1) return null;
  const base64 = text.replaceAll('-', '+').replaceAll('_', '/');
  let binary: string;
  try {
    binary = atob(base64.padEnd(base64.length + ((4 - (base64.length % 4)) % 4), '='));
  } catch {
    return null;
  }
  const bytes = Uint8Array.from(binary, (char) => char.charCodeAt(0));
  return base64UrlEncode(bytes) === text ? bytes : null;
}

/** UTF-8 that must be valid. A byte order mark stays a character, as in Python. */
function decodeUtf8(bytes: Bytes): string | null {
  try {
    return new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(bytes);
  } catch {
    return null;
  }
}

/**
 * The form of an approval ticket: 1 to 1,024 characters of base64url with no
 * padding. Only the agent can tell whether it opens.
 */
export function isTicketText(value: unknown): value is string {
  return (
    typeof value === 'string' &&
    value.length >= 1 &&
    value.length <= MAX_TICKET_CHARS &&
    base64UrlDecode(value) !== null
  );
}

function validCaps(caps: readonly string[]): boolean {
  return (
    caps.length >= 1 &&
    caps.length <= MAX_CAPS &&
    new Set(caps).size === caps.length &&
    caps.every((cap) => CAP_PATTERN.test(cap))
  );
}

/** `MOBAE|…` for a code with caps, else the `MOBAD|…` of older clients. */
export function encodeApprovalCode(code: ApprovalCode): string {
  if (!isValidDeviceName(code.name)) throw new RangeError('device name breaks the name rule');
  const name = base64UrlEncode(new TextEncoder().encode(code.name));
  const fields = [
    code.linkId,
    String(code.expUnix),
    code.deviceKey,
    code.linkSecret,
    code.deviceId,
    code.platform,
    name,
  ];
  if (code.caps.length === 0) return [APPROVAL_CODE_TAG, ...fields].join('|');
  if (!validCaps(code.caps)) throw new RangeError('caps break the caps rule');
  return [APPROVAL_CODE_TAG_CAPS, ...fields, code.caps.join(',')].join('|');
}

/**
 * Parse a `MOBAE|…` or a `MOBAD|…` text, or `null` for a text that breaks
 * any rule. The device ID comes back in lower case. An `exp_unix` must fit a
 * signed 64-bit integer; one beyond the safe-integer range of a JavaScript
 * number is read to the nearest number, which only moves a date far from now.
 */
export function parseApprovalCode(text: string): ApprovalCode | null {
  const parts = text.split('|');
  let caps: string[];
  if (parts[0] === APPROVAL_CODE_TAG_CAPS && parts.length === 9) {
    caps = (parts.pop() ?? '').split(',');
    if (!validCaps(caps)) return null;
  } else if (parts[0] === APPROVAL_CODE_TAG && parts.length === 8) {
    caps = [];
  } else {
    return null;
  }
  const [, linkId, expText, deviceKey, linkSecret, deviceId, platform, nameText] = parts as [
    string,
    string,
    string,
    string,
    string,
    string,
    string,
    string,
  ];
  if (!LINK_ID_PATTERN.test(linkId)) return null;
  if (!EXP_UNIX_PATTERN.test(expText)) return null;
  const expBig = BigInt(expText);
  if (expBig < INT64_MIN || expBig > INT64_MAX) return null;
  const expUnix = Number(expBig);
  if (!HEX_KEY_PATTERN.test(deviceKey) || !HEX_KEY_PATTERN.test(linkSecret)) return null;
  if (!DEVICE_ID_PATTERN.test(deviceId) || !isDevicePlatform(platform)) return null;
  const nameBytes = base64UrlDecode(nameText);
  if (nameBytes === null) return null;
  const name = decodeUtf8(nameBytes);
  if (name === null || !isValidDeviceName(name)) return null;
  return {
    linkId,
    expUnix,
    deviceKey,
    linkSecret,
    deviceId: deviceId.toLowerCase(),
    platform,
    name,
    caps,
  };
}

/**
 * Read what the user pasted: the code alone, with every whitespace removed
 * (a copied, wrapped line carries line breaks). `null` when it is no approval
 * code at all, so the caller can read the text as a pairing code instead.
 *
 * There is no link form: an approval code reaches this device only through
 * the paste box, never through a link that somebody else can send.
 */
export function readApprovalInput(text: string): string | null {
  const stripped = text.replace(/\s+/g, '');
  return stripped.startsWith(`${APPROVAL_CODE_TAG_CAPS}|`) ||
    stripped.startsWith(`${APPROVAL_CODE_TAG}|`)
    ? stripped
    : null;
}

/** A new link secret from the platform CSPRNG. It lives in memory only. */
export function newLinkSecret(): Bytes {
  return crypto.getRandomValues(new Uint8Array(LINK_SECRET_LEN));
}

function associatedData(linkId: string, deviceKey: Bytes): Bytes {
  if (!LINK_ID_PATTERN.test(linkId) || deviceKey.length !== DEVICE_KEY_LEN) {
    throw new RangeError('link_id or device_key has a wrong form');
  }
  const encoder = new TextEncoder();
  return concatBytes(
    encoder.encode(LINK_LABEL),
    Uint8Array.of(LINK_VERSION),
    encoder.encode(linkId),
    deviceKey,
  );
}

export interface LinkKeys {
  /** The 32 bytes of the link secret. One link secret seals one value only. */
  linkSecret: Bytes;
  linkId: string;
  /** The public key of the new device, 32 bytes. */
  deviceKey: Bytes;
}

async function linkKey(linkSecret: Bytes, usage: 'encrypt' | 'decrypt'): Promise<CryptoKey> {
  if (linkSecret.length !== LINK_SECRET_LEN) throw new RangeError('the link secret has 32 bytes');
  return crypto.subtle.importKey('raw', linkSecret, 'AES-GCM', false, [usage]);
}

/**
 * Seal any bytes, as an approving device does. The web client never approves
 * (a browser cannot send add orders); the fixture check of `seal_cases` uses
 * it with a fixed nonce.
 */
export async function sealPlaintext(
  plaintext: Bytes,
  keys: LinkKeys,
  nonce: Bytes = crypto.getRandomValues(new Uint8Array(NONCE_LEN)),
): Promise<string> {
  if (nonce.length !== NONCE_LEN) throw new RangeError('the nonce has 12 bytes');
  const additionalData = associatedData(keys.linkId, keys.deviceKey);
  const sealed = new Uint8Array(
    await crypto.subtle.encrypt(
      { name: 'AES-GCM', iv: nonce, additionalData, tagLength: TAG_LEN * 8 },
      await linkKey(keys.linkSecret, 'encrypt'),
      plaintext,
    ),
  );
  return base64UrlEncode(concatBytes(nonce, sealed));
}

function checkLinkedAgents(linked: LinkedAgents): void {
  if (!isValidDeviceName(linked.approvedBy.name)) {
    throw new DeviceLinkError('approved_by name breaks the name rule');
  }
  if (!isDevicePlatform(linked.approvedBy.platform)) {
    throw new DeviceLinkError('approved_by platform is unknown');
  }
  if (linked.agents.length > MAX_AGENTS) throw new DeviceLinkError('too many agents');
  const seen = new Set<string>();
  for (const agent of linked.agents) {
    if (!isValidAgentId(agent.agentId) || seen.has(agent.agentId)) {
      throw new DeviceLinkError('an agent ID is not valid or occurs twice');
    }
    if (!HEX_KEY_PATTERN.test(agent.agentKey) || !ORDERS.has(agent.order)) {
      throw new DeviceLinkError('an agent entry breaks a rule');
    }
    if (agent.order === 'ticket' && !isTicketText(agent.ticket)) {
      throw new DeviceLinkError('a ticket has a wrong form');
    }
    seen.add(agent.agentId);
  }
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function linkedAgentsFromJson(value: unknown): LinkedAgents {
  if (!isObject(value)) throw new DeviceLinkError('plaintext is not an object');
  const { approved_by: approvedBy, agents } = value;
  if (!isObject(approvedBy) || !Array.isArray(agents)) {
    throw new DeviceLinkError('plaintext has a wrong shape');
  }
  const { name, platform } = approvedBy;
  if (typeof name !== 'string' || typeof platform !== 'string') {
    throw new DeviceLinkError('approved_by has a wrong shape');
  }
  const items: LinkedAgent[] = [];
  for (const item of agents as unknown[]) {
    if (!isObject(item)) throw new DeviceLinkError('an agent entry is not an object');
    const { agent_id: agentId, agent_key: agentKey, order, ticket } = item;
    if (typeof agentId !== 'string' || typeof agentKey !== 'string' || typeof order !== 'string') {
      throw new DeviceLinkError('an agent entry has a wrong shape');
    }
    if (order !== 'ticket') {
      // Another order has no ticket: the key is one that this entry does not know.
      items.push({ agentId, agentKey, order: order as LinkOrder });
      continue;
    }
    if (typeof ticket !== 'string') throw new DeviceLinkError('an agent entry has no ticket');
    items.push({ agentId, agentKey, order, ticket });
  }
  return { approvedBy: { name, platform: platform as DevicePlatform }, agents: items };
}

/**
 * The new device's side. Rejects with `DeviceLinkError` for any fault: then
 * the device pins nothing and stores no ticket.
 */
export async function openLinkedAgents(sealed: unknown, keys: LinkKeys): Promise<LinkedAgents> {
  if (typeof sealed !== 'string' || sealed.length < 1 || sealed.length > MAX_SEALED_CHARS) {
    throw new DeviceLinkError('sealed value has a wrong length');
  }
  const raw = base64UrlDecode(sealed);
  if (raw === null || raw.length < NONCE_LEN + TAG_LEN) {
    throw new DeviceLinkError('sealed value is not base64url');
  }
  let plaintext: Bytes;
  try {
    plaintext = new Uint8Array(
      await crypto.subtle.decrypt(
        {
          name: 'AES-GCM',
          iv: raw.slice(0, NONCE_LEN),
          additionalData: associatedData(keys.linkId, keys.deviceKey),
          tagLength: TAG_LEN * 8,
        },
        await linkKey(keys.linkSecret, 'decrypt'),
        raw.slice(NONCE_LEN),
      ),
    );
  } catch {
    throw new DeviceLinkError('sealed value does not open');
  }
  if (plaintext.length > MAX_PLAINTEXT_LEN) throw new DeviceLinkError('plaintext is too long');
  const text = decodeUtf8(plaintext);
  let value: unknown;
  try {
    if (text === null) throw new SyntaxError('not UTF-8');
    value = JSON.parse(text);
  } catch {
    throw new DeviceLinkError('plaintext is not JSON');
  }
  const linked = linkedAgentsFromJson(value);
  checkLinkedAgents(linked);
  return linked;
}
