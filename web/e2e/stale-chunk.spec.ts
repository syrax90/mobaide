import { expect, test } from '@playwright/test';
import { json, signIn, stubRelay } from './fixtures';

const SESSION_ROW = {
  session_id: 's1',
  state: 'running',
  created_at: '2026-12-21T10:00:00+00:00',
  pid: 4242,
  command: ['claude'],
  cwd: '/srv/p1',
  title: 'Release check',
  project_name: 'p1',
  kind: 'claude',
  kind_label: null,
  attention: null,
  exit_reason: null,
  worktree_branch: null,
};

// Against the real bundle on purpose: that Vite reports the same error object
// that the router then hands to `RouteError` is what the reload depends on.
test('a tab from before a release opens a session after one reload', async ({ page }) => {
  await stubRelay(page);
  await page.route('**/proxy/*/api/sessions', (route) => route.fulfill(json([SESSION_ROW])));
  await page.routeWebSocket(/\/relay\/ws\/events\//, (ws) => {
    ws.send(JSON.stringify({ type: 'sessions.changed', payload: { sessions: [SESSION_ROW] } }));
  });
  await page.routeWebSocket(/\/relay\/ws\/session\//, () => undefined);
  await page.goto('/login');
  await signIn(page);
  const row = page.getByText('Release check').first();
  await expect(row).toBeVisible();

  // The release removed the chunk names that this document knows, and the web
  // server answers a missing file with index.html. A new document has new names.
  // Counted by request: the new page can ask for the chunk before `domcontentloaded`.
  let documents = 0;
  page.on('request', (request) => {
    if (request.isNavigationRequest() && request.frame() === page.mainFrame()) documents += 1;
  });
  await page.route('**/assets/SessionRoute-*.js', (route) =>
    documents === 0
      ? route.fulfill({ contentType: 'text/html', body: '<!doctype html><div id="root"></div>' })
      : route.fallback(),
  );
  await row.click();

  await expect(page.locator('.xterm')).toBeAttached();
  await expect(page).toHaveURL(/\/agents\/agent-00000001\/sessions\/s1$/);
  expect(documents).toBe(1);
});
