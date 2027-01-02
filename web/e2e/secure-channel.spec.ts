import { expect, test, type Page } from '@playwright/test';
import chatFrames from '../../tests/protocol_fixtures/frames/chat_frames.json' with { type: 'json' };
import { FakeAgent } from './fakeAgent';
import { AGENTS, SESSION, signIn, stubRelay } from './fixtures';

const AGENT_ID = 'agent-00000001';
const TITLE = 'Fix the login bug';
const NOTICE = 'This computer accepts only encrypted devices.';

const SESSION_ROW = {
  session_id: 's1',
  state: 'running',
  created_at: '2026-09-01T10:00:00+00:00',
  pid: 4242,
  command: ['claude'],
  cwd: '/srv/p1',
  title: TITLE,
  project_name: 'p1',
  kind: 'claude',
  kind_label: null,
  attention: null,
  exit_reason: null,
};

/** The screens that need the computer, each opened by its own address. */
const SCREENS = {
  sessions: '/',
  workspaces: '/workspaces',
  'a session': `/agents/${AGENT_ID}/sessions/s1`,
  'git of a workspace': `/agents/${AGENT_ID}/workspaces/p1/git`,
  'an Auto Scan': `/agents/${AGENT_ID}/autoscan/p1`,
  'a new session': `/agents/${AGENT_ID}/new-session`,
};

async function signInAt(page: Page): Promise<void> {
  await page.goto('/login');
  await signIn(page);
  await expect(page).toHaveURL(/:\d+\/$/);
}

/** The prompt that opens one time after the sign-in of a browser with no key. */
async function dismissPrompt(page: Page): Promise<void> {
  const prompt = page.getByRole('dialog').filter({ hasText: 'Workstation' });
  await prompt.getByRole('button', { name: 'Not now' }).click();
  await expect(prompt).toBeHidden();
  // The answer is stored after the prompt closed; a load before that asks again.
  await expect
    .poll(() =>
      page.evaluate<boolean>(`new Promise((resolve) => {
        const open = indexedDB.open('mobaide-secure-channel');
        open.onsuccess = () => {
          const db = open.result;
          const asked = db.transaction('keys').objectStore('keys').count(['${SESSION.user_id}', 'asked']);
          asked.onsuccess = () => {
            db.close();
            resolve(asked.result === 1);
          };
        };
      })`),
    )
    .toBe(true);
}

for (const online of [true, false]) {
  test(`every screen gives a browser that is not enrolled the same two ways in, with the computer ${online ? 'online' : 'offline'}`, async ({
    page,
  }) => {
    const relay = await stubRelay(page, undefined, {
      agents: AGENTS.map((agent) => ({ ...agent, online })),
    });
    await signInAt(page);
    await dismissPrompt(page);

    for (const [screen, address] of Object.entries(SCREENS)) {
      await test.step(screen, async () => {
        await page.goto(address);
        const notice = page.getByRole('alert').filter({ hasText: NOTICE });
        await expect(notice).toBeVisible();
        // The approval first, then the computer.
        await expect(notice.getByRole('listitem')).toHaveText([
          'Approve this browser from a phone that this computer already accepts.',
          'Or run on the computer (on Windows, as administrator): mobaide-agent devices add. Then paste the code line under Secure this computer, or open its link.',
        ]);
        await expect(page.getByRole('button', { name: 'Approve from another device' })).toHaveCount(1);
        await expect(page.getByRole('link', { name: 'Secure this computer' })).toHaveAttribute(
          'href',
          '/pair?secure',
        );
        // No screen waits for, or blames, a connection that it never makes.
        await expect(page.getByText(/Reconnecting|Failed to load|Couldn.t reach/)).toHaveCount(0);
      });
    }

    await test.step('the agents list, and the settings that an online computer has', async () => {
      await page.goto('/agents');
      const card = page.getByRole('listitem').filter({ hasText: 'Workstation' });
      await expect(card).toContainText(NOTICE);
      await expect(card.getByRole('button', { name: 'Approve from another device' })).toBeVisible();
      if (!online) return;
      await card.getByRole('button', { name: /^Settings/ }).click();
      const settings = page.getByRole('dialog').filter({ hasText: NOTICE });
      await expect(settings.getByRole('button', { name: 'Approve from another device' })).toBeVisible();
      await expect(settings.getByRole('link', { name: 'Secure this computer' })).toBeVisible();
    });

    // Neither in plaintext nor over the secure route: it has no key to prove.
    expect(relay.strayAgentTraffic).toEqual([]);
  });
}

test('the open screens fill as soon as this browser gets access, with no reload', async ({
  context,
}) => {
  const relay = await stubRelay(context);
  const agent = await FakeAgent.start(context, {
    agentId: AGENT_ID,
    enrolled: false,
    sessions: [SESSION_ROW],
  });
  agent.onSession = (terminal) => {
    const frame = (type: string, text = ''): Buffer => Buffer.from(`${type}${text}`, 'utf8');
    terminal.send(frame('s', JSON.stringify({ status: 'running', pid: 4242 })));
    terminal.send(frame('b'));
    terminal.send(frame('o', '$ '));
    terminal.send(frame('e'));
  };
  const list = await context.newPage();
  await signInAt(list);
  await dismissPrompt(list);
  const session = await context.newPage();
  await session.goto(SCREENS['a session']);
  for (const open of [list, session]) {
    await expect(open.getByRole('alert').filter({ hasText: NOTICE })).toBeVisible();
    // Gone after a reload.
    await open.evaluate('window.__sameDocument = true');
  }
  expect(agent.calls).toEqual([]);

  const secure = await context.newPage();
  await secure.goto('/pair?secure');
  await secure.getByLabel('Code').fill(agent.enrolmentCode());
  await secure.getByRole('button', { name: 'Continue' }).click();
  await secure
    .getByRole('dialog', { name: /Secure .*Workstation/ })
    .getByRole('button', { name: 'Secure this computer' })
    .click();
  await expect(secure.getByRole('heading', { name: /Workstation.* is secured/ })).toBeVisible();

  await expect(list.getByText(TITLE)).toBeVisible();
  await expect(session.getByRole('button', { name: 'More options' })).toBeVisible();
  await expect(session.getByText('Reconnecting…')).toBeHidden();
  for (const open of [list, session]) {
    await expect(open.getByText(NOTICE)).toBeHidden();
    expect(await open.evaluate('window.__sameDocument')).toBe(true);
  }
  expect(relay.strayAgentTraffic).toEqual([]);
});

for (const [screen, address] of Object.entries(SCREENS)) {
  test(`a computer that is too old for the secure channel asks for an update: ${screen}`, async ({
    page,
  }) => {
    const relay = await stubRelay(page, undefined, {
      agents: AGENTS.map((agent) => ({ ...agent, agent_protocol_version: 7 })),
    });
    await signInAt(page);

    await page.goto(address);

    await expect(
      page.getByRole('alert').filter({ hasText: 'Update Mobaide on this computer.' }),
    ).toBeVisible();
    // Neither way in helps before the update.
    await expect(page.getByRole('button', { name: 'Approve from another device' })).toHaveCount(0);
    await expect(page.getByRole('link', { name: 'Secure this computer' })).toHaveCount(0);
    expect(relay.strayAgentTraffic).toEqual([]);
  });
}

test('an enrolled browser reads a chat and prompts the agent over the secure channel', async ({
  page,
}) => {
  const relay = await stubRelay(page);
  const agent = await FakeAgent.start(page, {
    agentId: AGENT_ID,
    sessions: [{ ...SESSION_ROW, ui: 'chat' }],
  });
  const snapshot = chatFrames.server.find((frame) => frame.name === 'snapshot_full')?.frame;
  const prompts: string[] = [];
  agent.onSession = (chat) => {
    expect(chat.sessionId).toBe('s1');
    chat.onMessage = (message) => {
      if (message[0] !== 0x63) return;
      const command = JSON.parse(message.subarray(1).toString('utf8')) as { op: string; text?: string };
      if (command.op === 'sync') {
        chat.send(`a${JSON.stringify({ ...snapshot, state: { ...snapshot?.state, status: 'ready' } })}`);
      }
      if (command.op === 'prompt') prompts.push(command.text ?? '');
    };
  };
  await signInAt(page);

  await page.goto(SCREENS['a session']);

  const composer = page.getByRole('textbox');
  await composer.fill('Run the tests');
  await composer.press('Enter');
  await expect.poll(() => prompts).toEqual(['Run the tests']);
  expect(relay.strayAgentTraffic).toEqual([]);
});
