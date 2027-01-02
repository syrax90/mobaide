import { readFileSync } from 'node:fs';
import { expect, test, type Page, type WebSocketRoute } from '@playwright/test';
import { json, signIn, stubRelay } from './fixtures';

const AGENT_ID = 'agent-00000001';

/** A Claude Code chat session: `ui: "chat"` is what opens the chat screen. */
const SESSION_ROW = {
  session_id: 's1',
  state: 'running',
  created_at: '2026-12-21T10:00:00+00:00',
  pid: 4242,
  command: ['node', 'claude-agent-acp'],
  cwd: '/srv/p1',
  title: 'Release check',
  project_name: 'p1',
  kind: 'claude',
  kind_label: null,
  attention: null,
  exit_reason: null,
  ui: 'chat',
  activity: null,
  worktree_branch: null,
};

const AGENT_VERSION = {
  name: 'mobaide-agent',
  server_version: '1.5.0',
  protocol_versions: [7],
  min_client_version: 1,
  capabilities: { chat: { claude: { resume: true, rich_answers: true } } },
  latest_agent_version: null,
};

interface ServerCase {
  name: string;
  frame: Record<string, unknown>;
}

// The shared golden frames: the same cards the PC agent sends for the fake
// agent's `card` scenario (PROTOCOL.md "Rich answers (cards)", Fixtures).
const FRAMES = JSON.parse(
  readFileSync(new URL('../../tests/protocol_fixtures/frames/chat_frames.json', import.meta.url), 'utf8'),
) as { server: ServerCase[] };

function serverFrame(name: string): Record<string, unknown> {
  const entry = FRAMES.server.find((candidate) => candidate.name === name);
  if (entry === undefined) throw new Error(`no server case ${name}`);
  return entry.frame;
}

/** The chat as it stood before the scenario: the user's question, in the epoch of the card frames. */
const SNAPSHOT = {
  ...serverFrame('snapshot_card_replayed'),
  epoch: '9f3a1c2b7d4e',
  seq: 64,
  items: [{ id: 'u:1', type: 'user', text: 'Check the release, then let me pick a planet', at: null }],
};

/** The scenario's calls: every block of the catalog, the form, and a call the tool refuses. */
const CARD_SCENARIO = ['events_card', 'events_card_unknown_fields', 'events_card_failed'];

const LONG_ANSWER = [...Array.from({ length: 12 }, (_, index) => `Step ${String(index + 1)}.`), 'The end.'].join('\n\n');

function chatFrame(frame: unknown): Buffer {
  return Buffer.concat([Buffer.from([0x61]), Buffer.from(JSON.stringify(frame), 'utf8')]);
}

interface StubAgent {
  /** The text of each `prompt` command. */
  prompts: string[];
  /** The queue id of each `dequeue` command. */
  dequeued: string[];
  /**
   * Restarts the agent: a snapshot of a new epoch, whose queue ids count from `q:1` again.
   * It keeps the form and adds a second one, "Pick another planet".
   */
  restart: () => void;
}

/**
 * Opens the chat on a stubbed agent. With `queueTaps`, the agent runs a turn,
 * so each prompt is queued, as a tap made while a turn runs is. With
 * `answerTaps`, each prompt joins the chat at once and gets a long answer.
 */
async function openCardChat(
  page: Page,
  { queueTaps = false, answerTaps = false } = {},
): Promise<StubAgent> {
  let socket: WebSocketRoute | null = null;
  let epoch = '9f3a1c2b7d4e';
  let seq = 68;
  let queued = 0;
  const statePatch = (patch: Record<string, unknown>) => {
    seq += 1;
    return { t: 'events', epoch, seq, events: [{ type: 'state', seq, patch }] };
  };
  const newItem = (item: Record<string, unknown>) => {
    seq += 1;
    return { t: 'events', epoch, seq, events: [{ type: 'item', seq, item }] };
  };
  const agent: StubAgent = {
    prompts: [],
    dequeued: [],
    restart: () => {
      epoch = 'b7c1e5a0d9f2';
      seq = 3;
      queued = 0;
      const form = (serverFrame('events_card_unknown_fields') as { events: { item: Record<string, unknown> }[] })
        .events[0]?.item;
      const card = form?.card as Record<string, unknown> | undefined;
      const another = { ...form, id: 'toolu_c5', title: 'Pick another planet', card: { ...card, title: 'Pick another planet' } };
      socket?.send(
        chatFrame({
          ...SNAPSHOT,
          epoch,
          seq,
          state: { ...(serverFrame('snapshot_card_replayed').state as Record<string, unknown>), status: 'ready', queue: [] },
          items: [...SNAPSHOT.items, form, another],
        }),
      );
    },
  };
  await stubRelay(page);
  // Registered after `stubRelay`, so these win over its catch-alls.
  await page.route('**/proxy/*/api/sessions', (route) => route.fulfill(json([SESSION_ROW])));
  await page.route('**/proxy/*/api/version', (route) => route.fulfill(json(AGENT_VERSION)));
  await page.route('**/api/mobile/refresh', (route) =>
    route.fulfill({ ...json({ detail: 'no' }), status: 401 }),
  );
  await page.routeWebSocket(/\/relay\/ws\/events\//, (ws) => {
    ws.send(JSON.stringify({ type: 'sessions.changed', payload: { sessions: [SESSION_ROW] } }));
  });
  await page.routeWebSocket(/\/relay\/ws\/session\//, (ws) => {
    socket = ws;
    ws.onMessage((message) => {
      if (typeof message === 'string' || message[0] !== 0x63) return;
      const command = JSON.parse(message.subarray(1).toString('utf8')) as {
        id: string;
        op: string;
        text?: string;
        queue_id?: string;
      };
      if (command.op === 'sync') {
        ws.send(chatFrame(SNAPSHOT));
        for (const name of CARD_SCENARIO) ws.send(chatFrame(serverFrame(name)));
      } else if (command.op === 'prompt' && queueTaps) {
        agent.prompts.push(command.text ?? '');
        queued += 1;
        const queueId = `q:${String(queued)}`;
        ws.send(chatFrame({ t: 'result', id: command.id, ok: true, data: { queued: true, queue_id: queueId }, error: null }));
        ws.send(chatFrame(statePatch({ status: 'running', queue: [{ id: queueId, text: command.text, images: 0 }] })));
      } else if (command.op === 'prompt') {
        agent.prompts.push(command.text ?? '');
        ws.send(chatFrame({ t: 'result', id: command.id, ok: true, data: { queued: false }, error: null }));
        if (answerTaps) {
          ws.send(chatFrame(newItem({ id: 'u:2', type: 'user', text: command.text, at: null })));
          ws.send(chatFrame(newItem({ id: 'm:2', type: 'agent', text: LONG_ANSWER })));
        }
      } else if (command.op === 'dequeue') {
        agent.dequeued.push(command.queue_id ?? '');
        ws.send(chatFrame({ t: 'result', id: command.id, ok: true, data: { removed: true }, error: null }));
        ws.send(chatFrame(statePatch({ queue: [] })));
      }
    });
  });
  await page.goto('/login');
  await signIn(page);
  await expect(page).toHaveURL(/:\d+\/$/);
  await page.goto(`/agents/${AGENT_ID}/sessions/s1`);
  return agent;
}

test('draws the cards of the card scenario and sends a tap as a normal prompt', async ({ page }) => {
  const { prompts } = await openCardChat(page);

  const release = page.getByRole('group', { name: 'Release check' });
  await expect(release.getByRole('heading', { level: 3, name: 'Release check' })).toBeVisible();
  await expect(release.getByRole('img', { name: 'Warning' })).toBeVisible();
  await expect(release.getByRole('radiogroup', { name: 'Next step' })).toBeVisible();
  const planet = page.getByRole('group', { name: 'Pick a planet' });
  await expect(planet.getByRole('checkbox', { name: 'Show the moons' })).toBeChecked();
  await expect(page.getByRole('group', { name: 'Office map' })).toHaveCount(0);

  await planet.getByRole('radio', { name: 'Mars' }).check();
  await planet.getByRole('button', { name: 'Pick' }).click();

  await expect.poll(() => prompts).toEqual(['Pick\nPlanet: Mars\nShow moons: Yes']);
  await expect(planet.getByRole('button', { name: 'Pick' })).toBeDisabled();
  // Only the tapped card turns off.
  await expect(release.getByRole('button', { name: 'Continue' })).toBeEnabled();
});

test('a card works with the keyboard alone, its focus in tree order', async ({ page }) => {
  const { prompts } = await openCardChat(page);
  const release = page.getByRole('group', { name: 'Release check' });
  const fix = release.getByRole('radio', { name: 'Fix the failures' });
  await expect(fix).toBeChecked();

  await fix.focus();
  await page.keyboard.press('ArrowDown');
  await expect(release.getByRole('radio', { name: 'Ship anyway' })).toBeChecked();
  await page.keyboard.press('Tab');
  await expect(release.getByRole('checkbox', { name: 'Tell the team' })).toBeFocused();
  await page.keyboard.press('Space');
  await page.keyboard.press('Tab');
  await expect(release.getByRole('textbox', { name: 'Note' })).toBeFocused();
  await page.keyboard.type('Ship it');
  await page.keyboard.press('Tab');
  await expect(release.getByRole('button', { name: 'Continue' })).toBeFocused();
  await page.keyboard.press('Enter');

  await expect
    .poll(() => prompts)
    .toEqual(['Continue\nNext step: Ship anyway\nTell the team: No\nNote: Ship it']);
  await expect(release.getByRole('button', { name: 'Continue' })).toBeDisabled();
});

test('a tap queued while a turn runs takes taps again once the user removes it from the queue', async ({
  page,
}) => {
  const agent = await openCardChat(page, { queueTaps: true });
  const planet = page.getByRole('group', { name: 'Pick a planet' });
  const pick = planet.getByRole('button', { name: 'Pick' });

  await planet.getByRole('radio', { name: 'Venus' }).check();
  await pick.click();

  const queued = page.getByRole('list', { name: 'Queued messages' });
  await expect(queued).toContainText('Planet: Venus');
  await expect(pick).toBeDisabled();

  await queued.getByRole('button', { name: 'Remove from queue' }).click();

  await expect(queued).toHaveCount(0);
  expect(agent.dequeued).toEqual(['q:1']);
  await expect(pick).toBeEnabled();
  await expect(planet.getByRole('radio', { name: 'Venus' })).toBeChecked();

  await pick.click();

  await expect.poll(() => agent.prompts).toEqual([
    'Pick\nPlanet: Venus\nShow moons: Yes',
    'Pick\nPlanet: Venus\nShow moons: Yes',
  ]);
  await expect(pick).toBeDisabled();
});

test('the chat stays at its end when the answer to a tap comes at once', async ({ page }) => {
  await openCardChat(page, { answerTaps: true });
  const planet = page.getByRole('group', { name: 'Pick a planet' });
  await planet.getByRole('radio', { name: 'Mars' }).check();

  await planet.getByRole('button', { name: 'Pick' }).click();

  await expect(page.getByText('The end.')).toBeInViewport();
  await expect(page.getByRole('button', { name: 'Jump to latest' })).toHaveCount(0);
});

/** Queues one tap on the form and removes it again, then restarts the agent. */
async function removeThenRestart(page: Page, agent: StubAgent): Promise<void> {
  const pick = page.getByRole('group', { name: 'Pick a planet' }).getByRole('button', { name: 'Pick' });
  await pick.click();
  await page.getByRole('list', { name: 'Queued messages' }).getByRole('button', { name: 'Remove from queue' }).click();
  await expect(pick).toBeEnabled();
  agent.restart();
  await expect(page.getByRole('group', { name: 'Release check' })).toHaveCount(0);
}

test('a removal before the agent restarted does not turn on a tap queued after it', async ({ page }) => {
  const agent = await openCardChat(page, { queueTaps: true });
  await removeThenRestart(page, agent);
  const another = page.getByRole('group', { name: 'Pick another planet' });

  await another.getByRole('button', { name: 'Pick' }).click();

  // The new epoch counts queue ids from q:1 again: the old removal of q:1 is not this one.
  await expect(page.getByRole('list', { name: 'Queued messages' })).toContainText('Planet: None');
  expect(agent.prompts).toHaveLength(2);
  await expect(another.getByRole('button', { name: 'Pick' })).toBeDisabled();
});

test('a card whose queued tap was removed still takes taps after the agent restarts', async ({ page }) => {
  const agent = await openCardChat(page, { queueTaps: true });
  await removeThenRestart(page, agent);

  // Nothing was sent: the restart must not turn the card off again.
  await expect(page.getByRole('group', { name: 'Pick a planet' }).getByRole('button', { name: 'Pick' })).toBeEnabled();
});
