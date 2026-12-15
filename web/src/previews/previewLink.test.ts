import { describe, expect, it } from 'vitest';
import { matchPreviewLink, parsePreviewPort, type PreviewLink } from './previewLink';

describe('matchPreviewLink', () => {
  const LINKS: [string, PreviewLink | null][] = [
    ['http://localhost:5173/path?x=1', { port: 5173, path: '/path?x=1' }],
    ['http://localhost:5173', { port: 5173, path: null }],
    ['http://localhost:5173/', { port: 5173, path: null }],
    ['HTTP://LOCALHOST:5173/a', { port: 5173, path: '/a' }],
    ['http://127.0.0.1:8080/', { port: 8080, path: null }],
    ['http://[::1]:3000/x', { port: 3000, path: '/x' }],
    ['http://0.0.0.0:1024/', { port: 1024, path: null }],
    ['http://localhost:65535/', { port: 65535, path: null }],
    // Only plain http to a loopback host with an explicit, previewable port.
    ['https://localhost:5173/', null],
    ['http://example.com:5173/', null],
    ['http://192.168.1.2:5173/', null],
    ['http://localhost.evil.com:5173/', null],
    ['http://localhost/', null],
    ['http://localhost:80/', null],
    ['http://localhost:1023/', null],
    ['http://localhost:65536/', null],
    ['http://user@localhost:5173/', null],
    ['not a link', null],
    // A path the relay's launch route would refuse still opens the page, at `/`.
    ['http://localhost:5173/?q=a\\b', { port: 5173, path: null }],
    ['http://localhost:5173//evil.example/x', { port: 5173, path: null }],
    [`http://localhost:5173/${'a'.repeat(2048)}`, { port: 5173, path: null }],
    [`http://localhost:5173/${'a'.repeat(2047)}`, { port: 5173, path: `/${'a'.repeat(2047)}` }],
  ];

  it('takes only plain http links to a loopback dev server port', () => {
    for (const [href, expected] of LINKS) {
      expect.soft(matchPreviewLink(href), href).toEqual(expected);
    }
  });
});

describe('parsePreviewPort', () => {
  const PORTS: [string, number | null][] = [
    ['5173', 5173],
    [' 5173 ', 5173],
    ['1024', 1024],
    ['65535', 65535],
    ['1023', null],
    ['65536', null],
    ['0', null],
    ['', null],
    ['abc', null],
    ['51 73', null],
    ['+5173', null],
    ['-1', null],
    ['5173.0', null],
  ];

  it('accepts only a whole number from 1024 to 65535', () => {
    for (const [text, expected] of PORTS) {
      expect.soft(parsePreviewPort(text), JSON.stringify(text)).toBe(expected);
    }
  });
});
