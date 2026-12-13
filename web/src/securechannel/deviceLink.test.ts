// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { hexToBytes, readFixture } from '../protocol/__fixtures__/load';
import {
  DeviceLinkError,
  encodeApprovalCode,
  openLinkedAgents,
  parseApprovalCode,
  sealPlaintext,
  type ApprovalCode,
  type DevicePlatform,
  type LinkKeys,
  type LinkedAgents,
} from './deviceLink';
import type { Bytes } from './noiseIk';

/**
 * The web arm of `tests/protocol_fixtures/secure_channel/device_link.json`
 * (PROTOCOL.md "Secure channel device approval"), shared with the agent's
 * Python reference, Android and iOS.
 */

interface CodeFields {
  link_id: string;
  exp_unix: number;
  device_key: string;
  link_secret: string;
  device_id: string;
  platform: string;
  device_name: string;
  /** The names of the ninth field. Empty for a `MOBAD` text. */
  caps: string[];
}

interface LinkedJson {
  approved_by: { name: string; platform: string };
  /** `ticket` only with the order `ticket`. */
  agents: { agent_id: string; agent_key: string; order: string; ticket?: string }[];
}

interface SealedCase {
  name: string;
  link_id: string;
  device_key_hex: string;
  link_secret_hex: string;
  sealed: string;
}

interface DeviceLinkFile {
  code_encode_cases: (CodeFields & { name: string; expect: string })[];
  code_parse_cases: { name: string; raw: string; expect: CodeFields | null }[];
  seal_cases: (SealedCase & { nonce_hex: string; plaintext_json: string; expect: LinkedJson })[];
  rejected_sealed: SealedCase[];
}

const file = readFixture<DeviceLinkFile>('secure_channel/device_link.json');

const bytes = (hex: string): Bytes => new Uint8Array(hexToBytes(hex));

function toCode(fields: CodeFields): ApprovalCode {
  return {
    linkId: fields.link_id,
    expUnix: fields.exp_unix,
    deviceKey: fields.device_key,
    linkSecret: fields.link_secret,
    deviceId: fields.device_id,
    platform: fields.platform as DevicePlatform,
    name: fields.device_name,
    caps: fields.caps,
  };
}

function keys(entry: SealedCase): LinkKeys {
  return {
    linkSecret: bytes(entry.link_secret_hex),
    linkId: entry.link_id,
    deviceKey: bytes(entry.device_key_hex),
  };
}

function toJson(linked: LinkedAgents): LinkedJson {
  return {
    approved_by: { name: linked.approvedBy.name, platform: linked.approvedBy.platform },
    agents: linked.agents.map((agent) => ({
      agent_id: agent.agentId,
      agent_key: agent.agentKey,
      order: agent.order,
      ...(agent.ticket === undefined ? {} : { ticket: agent.ticket }),
    })),
  };
}

describe('device link vectors', () => {
  it('encodes each approval code to the vector text', () => {
    expect(file.code_encode_cases.length).toBeGreaterThan(0);
    for (const entry of file.code_encode_cases) {
      expect(encodeApprovalCode(toCode(entry)), entry.name).toBe(entry.expect);
    }
  });

  it('parses each approval code to the vector fields, or refuses it', () => {
    expect(file.code_parse_cases.some((entry) => entry.expect === null)).toBe(true);
    // Both texts: `MOBAE` with caps, and the `MOBAD` of an older client.
    expect(file.code_parse_cases.some((entry) => entry.expect?.caps.length === 0)).toBe(true);
    expect(file.code_parse_cases.some((entry) => entry.expect?.caps.includes('ticket'))).toBe(true);
    for (const entry of file.code_parse_cases) {
      const parsed = parseApprovalCode(entry.raw);
      expect(parsed, entry.name).toEqual(entry.expect === null ? null : toCode(entry.expect));
    }
  });

  it('seals each plaintext to the vector value and opens it back', async () => {
    expect(file.seal_cases.some((entry) => entry.plaintext_json.includes('"ticket"'))).toBe(true);
    for (const entry of file.seal_cases) {
      const plaintext = new TextEncoder().encode(entry.plaintext_json);
      const sealed = await sealPlaintext(plaintext, keys(entry), bytes(entry.nonce_hex));

      expect(sealed, entry.name).toBe(entry.sealed);
      expect(toJson(await openLinkedAgents(entry.sealed, keys(entry))), entry.name).toEqual(
        entry.expect,
      );
    }
  });

  it('refuses each rejected sealed value as a whole', async () => {
    expect(file.rejected_sealed.length).toBeGreaterThan(0);
    for (const entry of file.rejected_sealed) {
      await expect(openLinkedAgents(entry.sealed, keys(entry)), entry.name).rejects.toBeInstanceOf(
        DeviceLinkError,
      );
    }
  });
});
