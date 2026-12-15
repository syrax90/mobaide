import { expect, test, type Page } from '@playwright/test';
import { SERVER_INFO, json, signIn, stubRelay } from './fixtures';

const AGENT_ID = 'agent-00000001';

/** `SessionResponse` of the running session the preview is opened from. */
const SESSION_ROW = {
  session_id: 's1',
  state: 'running',
  created_at: '2026-09-01T10:00:00+00:00',
  pid: 4242,
  command: ['claude'],
  cwd: '/srv/p1',
  title: 'claude',
  project_name: 'p1',
  kind: 'claude',
  kind_label: null,
  attention: null,
  exit_reason: null,
};

/** The agent's `GET /api/version` with `capabilities.preview`. */
const AGENT_VERSION = {
  name: 'mobaide-agent',
  server_version: '1.6.0',
  protocol_versions: [7],
  min_client_version: 1,
  capabilities: { preview: true },
  latest_agent_version: null,
};

const GRANT = {
  id: 'g1',
  port: 5173,
  session_id: 's1',
  created_at: '2026-12-15T10:00:00+00:00',
  last_used_at: null,
  expires_at: '2026-12-16T10:00:00+00:00',
};

/** A preview host of the relay: a different origin from the app. */
const LAUNCH_URL = 'http://p-e2e.preview.test/__mobaide/launch?t=one-time';

/**
 * The relay with previews, one running session, an agent with previews on and
 * one dev server in the session. Every request the Open makes is recorded.
 */
async function stubPreviews(page: Page): Promise<string[]> {
  const calls: string[] = [];
  await stubRelay(page, { ...SERVER_INFO, capabilities: { preview: true } });
  await page.route('**/proxy/*/api/sessions', (route) => route.fulfill(json([SESSION_ROW])));
  await page.route('**/proxy/*/api/version', (route) => route.fulfill(json(AGENT_VERSION)));
  await page.route('**/api/mobile/refresh', (route) =>
    route.fulfill({ ...json({ detail: 'no' }), status: 401 }),
  );
  await page.route(/\/proxy\/[^/]+\/api\/previews(\?.*)?$/, (route) => {
    const request = route.request();
    if (request.method() === 'POST') {
      calls.push(`POST /api/previews ${request.postData() ?? ''}`);
      return route.fulfill({ ...json(GRANT), status: 201 });
    }
    return route.fulfill(
      json({
        enabled: true,
        reason: null,
        grants: [],
        candidates: [{ port: 5173, process_name: 'vite', session_id: 's1' }],
      }),
    );
  });
  await page.route(/\/api\/preview\/agents\/[^/]+\/grants\/[^/]+\/launch$/, (route) => {
    const request = route.request();
    calls.push(`launch ${new URL(request.url()).pathname} ${request.postData() ?? ''}`);
    return route.fulfill(json({ url: LAUNCH_URL, expires_in: 60 }));
  });
  // The new tab is a page of the same context, so the preview host is routed there.
  await page.context().route('http://p-e2e.preview.test/**', (route) =>
    route.fulfill({ status: 200, contentType: 'text/html', body: '<title>Dev server</title><p>vite</p>' }),
  );
  await page.routeWebSocket(/\/relay\/ws\/events\//, (ws) => {
    ws.send(JSON.stringify({ type: 'sessions.changed', payload: { sessions: [SESSION_ROW] } }));
  });
  await page.routeWebSocket(/\/relay\/ws\/session\//, () => undefined);
  return calls;
}

test('Preview… opens the dev server of the session in a new tab with no opener', async ({ page }) => {
  const calls = await stubPreviews(page);
  await page.goto('/login');
  await signIn(page);
  await expect(page).toHaveURL(/:\d+\/$/);
  await page.goto(`/agents/${AGENT_ID}/sessions/s1`);

  await page.getByRole('button', { name: 'More options', expanded: false }).click();
  // The item's description is part of its name.
  await page.getByRole('menuitem', { name: /^Preview…/ }).click();
  const dialog = page.getByRole('dialog', { name: 'Preview', exact: true });
  await expect(dialog).toBeVisible();

  const opened = page.context().waitForEvent('page');
  await dialog.getByRole('button', { name: 'Open port 5173' }).click();
  const tab = await opened;

  await tab.waitForURL(LAUNCH_URL);
  expect(await tab.evaluate('window.opener === null')).toBe(true);
  expect(calls).toEqual([
    'POST /api/previews {"port":5173,"session_id":"s1"}',
    `launch /api/preview/agents/${AGENT_ID}/grants/g1/launch {"path":null}`,
  ]);
  await expect(dialog.getByRole('alert')).toHaveCount(0);
});
