import type { Bytes } from './noiseIk';

const KEY_HEX_PATTERN = /^[0-9a-f]{64}$/;

export function bytesToHex(bytes: Uint8Array): string {
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('');
}

/** A key from a pairing code: 64 lowercase hex characters, else `null`. */
export function keyFromHex(hex: string): Bytes | null {
  if (!KEY_HEX_PATTERN.test(hex)) return null;
  const bytes = new Uint8Array(32);
  for (let index = 0; index < 32; index += 1) {
    bytes[index] = Number.parseInt(hex.slice(index * 2, index * 2 + 2), 16);
  }
  return bytes;
}

/**
 * The text that a person compares with `mobaide-agent key`: the SHA-256 hash
 * of the 32 key bytes as 16 groups of four lowercase hex characters.
 */
export async function keyFingerprint(publicKey: Bytes): Promise<string> {
  const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', publicKey));
  return bytesToHex(digest).match(/.{4}/g)?.join(' ') ?? '';
}
