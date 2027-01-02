# Mobaide feature reference

The detailed behaviour of each feature: the limits, the per-platform differences, and the main settings.

For the short overview, see the [README](../README.md). The wire contract itself lives in [PROTOCOL.md](../PROTOCOL.md).

A **workspace** is a named folder that the agent starts sessions in. The wire and storage names still say "project" for compatibility (`/api/projects…`, `projects.changed`, `project_name`, `projects.json`).

**On this page**

| Area | Features |
|---|---|
| Sessions | [Chat Sessions](#chat-sessions) · [Remote Terminal](#remote-terminal) · [Multi-Session](#multi-session) · [Managed CLI agents](#managed-cli-agents) · [Terminal Sessions](#terminal-sessions) · [Custom Path Sessions](#custom-path-sessions) · [Reorderable New-Session Lists](#reorderable-new-session-lists) · [Auto Scan Mode](#auto-scan-mode) · [1-hour Prompt Cache](#1-hour-prompt-cache) |
| Terminal input and display | [Terminal Display Modes](#terminal-display-modes) · [Explicit Keyboard & Direct TUI Input](#explicit-keyboard--direct-tui-input) · [Prompt Templates](#prompt-templates) · [Reconnection](#reconnection) |
| Git | [Git Management](#git-management) · [In-session Git Changes](#in-session-git-changes) |
| Account and platform | [Secure Access](#secure-access) · [Cross-Platform](#cross-platform) · [Keep the Computer Awake](#keep-the-computer-awake) · [Account Self-Deletion](#account-self-deletion) · [Device Management](#device-management) · [Session Notifications](#session-notifications) · [Help & Support](#help--support) |

## Chat Sessions

Claude Code, Codex, Antigravity, OpenCode, GitHub Copilot, Cursor, Junie and Pi sessions open in a **chat view** by default: messages, tool calls, diffs, plans, permission prompts and questions are native UI on Android, iOS and the web, instead of a terminal.

- **How it works.** The agent runs the coding agent over the [Agent Client Protocol](https://agentclientprotocol.com) (ACP) and streams a structured timeline. Claude Code uses the ACP adapter `@agentclientprotocol/claude-agent-acp`, which drives the PC's own `claude` binary. Codex uses `@agentclientprotocol/codex-acp`, which drives the PC's own `codex app-server` (`CODEX_PATH`). Antigravity uses the ACP server built into its CLI, `agy acp`: no adapter and no Node.js. OpenCode does the same with `opencode acp`, GitHub Copilot with `copilot --acp`, and Cursor with `cursor-agent acp`. Pi has no ACP server, so the agent runs its own bridge (`mobaide_agent/mobaide/acp/pi_bridge.py`) over Pi's RPC mode (`pi --mode rpc`). Login, settings and CLI version are the same as in a terminal session.
- **Agent-agnostic.** The chat UI renders only ACP concepts (messages, tool kinds, config options, slash commands). Another ACP agent needs only a launch spec in `mobaide_agent/mobaide/acp/agents.py`.
- **Requirements on the PC.** For Claude Code and Codex: Node.js 22+, or an adapter command on PATH. A Claude chat needs Claude Code 2.1.327 or later. With an older one the chat does not start, and the error names both versions and `claude update`; terminal sessions still work. On macOS and Linux the agent also finds Node.js off PATH: in `~/.npm-global`, `~/.local/bin`, `/usr/local/bin`, `/opt/homebrew/bin`, and the folders of nvm, fnm, mise, asdf and Volta (the newest installed version, or fnm's default; Volta last, and only when it has a Node.js installed). On Windows, Claude Code from npm works: the adapter cannot run the `claude.cmd` shim, so the agent gives it the `claude.exe` of the same install. Another batch file (a pnpm shim, a custom wrapper), a Claude Code older than 2.1.113, or an npm install whose install script did not run has no such `claude.exe`. The chat then does not start, and the error says what to do (see [deployment.md](deployment.md#agent-wont-start)). Terminal sessions still use the shim. For Antigravity: an `agy` that supports `agy acp` (the agent checks `agy help acp`). For OpenCode: an `opencode` binary (no auth probe, no Node.js). For GitHub Copilot: a `copilot` binary (CLI 1.0.106 or later). For Cursor: a `cursor-agent` binary. For Junie: a `junie` binary (no Node.js). For Pi: a `pi` binary. Otherwise the wizard shows why and creates a terminal session. `MOBAIDE_ACP_CLAUDE_COMMAND`, `MOBAIDE_ACP_CODEX_COMMAND`, `MOBAIDE_ACP_ANTIGRAVITY_COMMAND`, `MOBAIDE_ACP_OPENCODE_COMMAND`, `MOBAIDE_ACP_COPILOT_COMMAND`, `MOBAIDE_ACP_CURSOR_COMMAND`, `MOBAIDE_ACP_JUNIE_COMMAND` and `MOBAIDE_ACP_PI_COMMAND` in the agent's env file override the launch commands. The Pi override must speak ACP.
- **Antigravity probe.** A yes or no answer is kept until the `agy` binary changes. A missing `agy` or a failed probe is checked again after 30 s. The agent warms the probe at start.
- **Adapter install.** The agent installs each adapter once, at a pinned version, into `<state prefix>/acp-adapters/`. It uses `npm install --ignore-scripts --omit=optional --before=<release date>` and runs the adapter with `node`, not `npx`. The first chat shows "Setting up the ... chat on your PC" until the install ends, then the notice goes away. Uninstalling the agent removes `acp-adapters`.
- **Codex modes.** Read-only maps to the read-only mode. Auto (workspace-write) maps to Workspace access, and a person approves anything outside it. Auto review (`auto_review`) maps to the Auto review mode (`agent`): a Codex reviewer approves each request outside the workspace sandbox. Full access maps to full access only with `full_auto`, or `danger-full-access` with approval `never`. The mode is required: if the agent cannot apply it, the session does not start. In Workspace access and Auto review, the `[sandbox_workspace_write]` settings of Codex's `config.toml` (for example `network_access`) apply as in a terminal session.
- **Codex speed.** When the model offers it, the chat's settings have a **Speed** choice: Standard, Fast or Ultrafast. The choice stays after a Restart.
- **Failed Codex turns.** When the model provider refuses or breaks a turn, the chat shows the provider's text, then "The Codex turn failed.", and sends the alert for a failed turn, not the one for a finished answer.
- **Codex questions.** When Codex asks a question without waiting (`request_user_input_async`), the chat shows the question text and a form, while Codex keeps working. An answer is sent into the running turn. **Decline** or **Cancel** also tells Codex at once that the user declined, so Codex does not wait for an answer. An answer sent after the turn ends is not delivered, and the form closes when the turn ends.
- **Folder trust.** Before a chat session opens a folder Claude Code has not trusted, the chat asks **Trust this folder?**. Trust is recorded in `~/.claude.json`, like the CLI. For Codex, the chat reads and writes `[projects."<dir>"] trust_level` in `$CODEX_HOME/config.toml`, with the same lookup order as Codex, including linked worktrees. A folder recorded there as `untrusted` stays untrusted: the chat opens, but Codex skips the folder's settings, hooks and MCP servers. For the home folder, a folder above it, or a root, trust lasts for this session only. Parent folders count only up to the enclosing git repo root. Declining ends the start; Restart offers the choice again. `agy acp` skips the CLI's trust prompt, so for Antigravity the chat asks too. Trust is recorded as `trustedWorkspaces` in `~/.gemini/antigravity-cli/settings.json`, for the exact folder only. OpenCode has no folder-trust gate, so its chat does not ask. `copilot --acp` also loads a folder's hooks and MCP servers without asking, so the chat asks for GitHub Copilot too. Trust is recorded in Copilot's own `trustedFolders` list in `$COPILOT_HOME/config.json` (default `~/.copilot/config.json`). A listed folder also covers the folders inside it. For the home folder, a folder above it, or a root, trust lasts for this session only. `cursor-agent acp` reads a folder's rules, hooks and MCP servers from its working directory, so the chat asks for Cursor too. Trust is recorded the way Cursor does it, as a `.workspace-trusted` file in `<CURSOR_DATA_DIR or ~/.cursor>/projects/<folder slug>/`. A parent folder's record also covers the folders inside it, except the home folder, the folders above it, and folders fewer than three levels deep. For Pi, the chat asks only when the folder has resources Pi protects (`.pi/settings.json`, `.pi/mcp.json`, `.pi/extensions`, `.pi/skills`, `.pi/prompts`, `.pi/themes`, `.pi/SYSTEM.md`, `.pi/APPEND_SYSTEM.md`, or `.agents/skills` in the folder or above), Pi's `defaultProjectTrust` is `ask`, and Pi's `trust.json` has no decision. Trust writes `true` into `trust.json`, also for the home folder: Pi has no "too broad" rule. A chat in a linked git worktree also uses the trust of its main checkout (see *Location* under [Worktree Base Branch](#worktree-base-branch)).

### What the chat view offers

| Area | Behaviour |
|---|---|
| Timeline | Markdown answers, collapsible thinking, one compact card per tool call (icon by kind, status, `+N −M` for edits; tap for the diff, output and input). Conversation text uses the system font, not the pixel font. On Android and iOS, a tap on the timeline hides the keyboard; drags, long presses and row taps work as before. On iOS, a long press on chat text selects a word, handles extend the selection, and Copy takes only the selection; selection stays inside one block (paragraph, heading, code block), and a tap clears it. |
| Focus view | On by default; toggle it in the chat's ⋯ menu (one setting per device or browser, for every chat). It shows your messages, the agent's final answer of each turn, approvals and questions, notices and errors. The thinking, tool calls and in-between messages of a run fold into one "N steps" row that shows the current step while the agent works; tap it to open the steps in place. |
| Approvals | Permission prompts and multiple-choice questions appear as a card above the composer, with the agent's own options. The first answer from any device wins. If the agent cancels the request, the card leaves on all devices. |
| Composer | Slash-command suggestions, `@` file mentions (see below), image attachments (when the agent accepts images), voice input (on your computer or through Mobaide Cloud), prompt templates (inserted at the cursor), save as template, a full-screen editor on Android and iOS, and Claude's suggested next prompt (tap to fill the composer; Claude Code only, from the second turn). Messages sent while the agent works are queued. You can remove one, or tap **Send now** to steer the agent with it. Claude reads such a message at its next tool call, or right after the current part of its reply; its running work goes on, and only **Stop** ends it. |
| Controls | Stop, and chips for the mode (shield), model (chip) and effort (brain) and other agent options; the chips wrap onto a second line instead of scrolling. Context usage and cost in the top bar (tap for the details and, for Claude and Codex, the plan usage; see [Multi-Session](#multi-session)), and a full-screen button on the web. Plan progress above the composer. |
| New conversation | **New conversation** in the chat's ⋯ menu clears the context and starts over in the same window, with the same folder and settings. A confirm dialog appears only when a running turn stops or queued messages are removed; an idle chat starts over at once. The session, its folder or worktree and the folder trust stay. If the old conversation was stored, a notice says you can reopen it with **Continue a session**. The `/clear` slash command does the same at once, without the dialog (unless the agent has its own `/clear`). |
| Fork a chat | Copy the conversation into a new chat and keep this one as it is. **Fork chat** in the ⋯ menu copies all of it (Claude Code, Codex, OpenCode, Junie, Pi, Antigravity; Antigravity before 1.5.23 has no Fork chat). A Pi fork is a new Pi session of the same folder, so `pi --resume` on the PC lists it too. **Fork from here** on the final answer of a finished turn copies the conversation up to that answer and drops every later turn (not on a message in the middle of a turn, nor on a stopped or failed turn). Claude Code and Codex offer it on every such answer. OpenCode, Junie, Pi and Antigravity get a copy of the whole chat, so they offer it only on the latest answer, and only when the last turn finished: there it does the same as Fork chat. (After the chat reloads, a stopped or failed last turn can offer it, as the stored conversation does not say how a turn ended; a Codex turn stopped in the Codex app on the PC can offer it too, as Mobaide only sees that it ended). It is a button under the answer on Android, iOS and web. A confirm dialog comes first, then the new chat opens with that history. It uses the same folder (a worktree too), workspace and settings, its title starts with "Fork:", and it appears in **Continue a session**. While it is made, the status line reads "Forking the chat…". Files on the PC are not changed back: both chats work in the same folder. While a turn runs or the chat starts, the fork actions are disabled (the PC agent also refuses them): wait for the turn to end, or stop it, then fork. |
| Command output | Command output shows as a console block, with a live tail while the command runs. |
| Code Mode calls | A Code Mode tool call (Pi `codemode`, OpenCode `execute`) shows as a **Run script** card. The subtitle lists the tools the script names ("Calls read, bash"). The card shows the output, then the script as a JavaScript code block. The raw input JSON is hidden. |
| Rich answers | Turned on per chat, when you create or continue it, with **Rich answers (beta)** below **Open sessions in**. The option shows for each agent whose chats the PC agent can give cards to, while the server allows the feature. It does not show for a terminal session, in Auto Scan, or with an older PC agent. It is off by default, and each app remembers the choice for each agent. It works in Claude Code, Codex, Cursor, Antigravity, GitHub Copilot, OpenCode, Pi and Junie chats. The PC agent then gives the coding agent a `show_card` tool, and the agent can add a **card** to its answer: headings, text, figures, tags, icons, lists, tables, progress bars, tabs, and a small form (choices as a list or as chips, with a search field for a long list; check boxes; text, long text and number fields; sliders; date and time fields; buttons, one of which can stand out as the main one). A tap on a button sends one message: the button's label, then one line per form field (`Planet: Mars`). Dates and times go out as `2026-12-22T14:30`, with no time zone. A form field is never inside a tab, so the message holds only what you see. It queues like any message while the agent works, and the card's buttons turn off on that device. The PC agent checks every card again; a card that fails, a refused call, and a subagent's card show as a normal tool row with the card's text version. Apps without card support show that text too. Cards in the history show again after a reload. A permission prompt for the card tool is answered by the PC agent, as a card changes nothing on the PC. Copilot gets a start rule for that one tool instead. In OpenCode 1 you answer the prompt yourself, if one of your own rules asks for it. In a Junie chat you answer it for a card that fails the check and for a subagent's card. Junie's own list of allowed actions changes only when you pick an "Always allow" option there. How often an agent adds a card by itself differs: GitHub Copilot usually adds one only when you ask for it. In a Copilot chat with the sandbox on, cards may not work. OpenCode 2 needs 2.0.25 or later, Pi 0.99.0 or later and GitHub Copilot 1.0.115 or later: an older one starts a normal chat without cards, and so does an OpenCode or a Pi that runs through your own `MOBAIDE_ACP_…_COMMAND`. Code Mode can be on or off. For OpenCode the PC agent adds the card tool to `OPENCODE_CONFIG_CONTENT` of that one chat, and for Pi it starts `pi` with a small extension of its own. Your settings files do not change, and your own OpenCode and Pi sessions do not get the tool. The server's kill switch `RICH_ANSWERS_ENABLED` turns the feature off for new and restarted chats (see deployment.md). |
| Sign-in | A **Sign-in needed** card appears when the agent is signed out, or when you send `/login` (also in the slash-command suggestions). Pick a method. The PC agent runs the coding agent's own login command in a hidden terminal. Claude Code: Claude account or Console, then paste the code the page shows. Codex: open the page and enter the one-time code in the card, or use an OpenAI API key. While Codex's shared app-server runs on the PC, the Codex sign-in goes through it, because it does not read a login that `codex login` saves. Antigravity: **Google account** (Google sign-in, then paste the code or the address of the page you land on), or **Gemini API key** (see "Antigravity Gemini API key" below). With a key already saved, picking **Gemini API key** turns on the session's switch (**Chats**, or **Auto Scan** for an Auto Scan chat) and signs in with no paste. It asks for a key when none is saved, when this chat already tried the saved key, or in an Auto Scan chat (its card first warns that Auto Scan runs on issue text). A pasted key replaces the saved one. A finished Google sign-in turns that switch off again. When a key is saved, the card says which login the chats use, and `/login` switches between the two. OpenCode has no sign-in card: on a provider auth failure the chat says "OpenCode could not sign in to the model provider. In New session, pick OpenCode and use Connect a provider, or run `opencode auth login` on the PC. Then tap Restart." GitHub Copilot: **GitHub account**, which runs `copilot login --device-code` on the PC and shows GitHub's device page and a one-time code. Cursor: **Cursor account**, which runs `cursor-agent login` on the PC and shows a sign-in page that works on any device; there is no code to type. On success the agent restarts and sends the refused messages again. A failed login, or one that takes over 20 min, returns to the method choice with the reason. Pi: **ChatGPT account** (`openai-codex`, a device code), **Claude account** (`anthropic`, a code from the page), **GitHub Copilot** (`github-copilot`, a device code) or **Radius** (`radius`, a device code), through `pi auth login <provider> --no-browser`, or an **OpenRouter**, **Gemini**, **OpenAI** or **Anthropic API key**, which the PC agent types at the prompt of `pi auth login <provider> --api-key`. Pi does not check the key: if your first message fails with it, the card appears again, and a new key replaces the old one. An Anthropic API key replaces a Claude account login. GitHub Copilot is for github.com accounts: Pi asks for a GitHub Enterprise domain before the page, and the PC agent answers with an empty line. If no page appears within 45 s, the card returns to the method choice with Pi's last lines. After a Radius sign-in Pi also adds the Radius MCP server to its global `mcp.json`. Set up other providers, and Copilot on GitHub Enterprise, with `/login` in Pi. |
| Sync | Every open device shows the same state; a reconnect fetches only what it missed. |

**`@` file mentions.** Type `@` at the start of the message or after a space, then part of a name. Up to 20 files and folders of the session's folder appear in the suggestion list (on the web, pick with the arrow keys and Enter or Tab; Esc closes the list). The PC agent ranks them, so all apps show the same order: names that start with what you typed, then names that contain it, then paths. In a git repository the list honours `.gitignore`; elsewhere dot folders, `node_modules` and `__pycache__` are skipped. A pick puts `@path ` in the message. A folder puts `@folder/` and the list goes on inside it. The text keeps the path for every agent. Each picked file whose `@path` is still in the text when you send (at most 10) also goes to the agent as a file link, and your message shows a file chip for it, also after **Continue a session**. How agents use the link: Claude Code and Codex see it as `[@name](file://…)`, and GitHub Copilot and Antigravity as a link; all four read the file with their own tools. OpenCode reads the file (or lists the folder) into the message. Cursor adds up to 20 000 characters of a file inside the project. Junie attaches the file. Pi gets the link as a line of text and reads the file. A large file can make the message large for OpenCode and Cursor. The suggestions are on Android, iOS and the web, in the inline composer and, on Android and iOS, in the full-screen editor. An older PC agent shows no suggestions.

The terminal's control-key bar and custom keyboard shortcut buttons are not part of the chat view: they send raw terminal bytes. Templates and slash commands work in the chat view. Stop and the mode chip replace Esc / Ctrl+C and Shift+Tab.

### Open sessions in and continuing sessions

- **Open sessions in.** The Claude Code, Codex, Antigravity, OpenCode, GitHub Copilot, Cursor, Junie and Pi pages of the new-session wizard start with an **Open sessions in** choice: **Chat** (left, the default) or **Terminal** (right). The choice is remembered. Chat is disabled, and Terminal is held, when the PC has no chat view for the agent. The Auto Scan wizard has the same choice, also Chat by default. Terminal runs the session in the classic terminal (needed for TUI-only features such as Rewind; a chat can fork from an earlier answer instead). The wizard's Focus view applies only to terminal sessions; a chat session has its own Focus view in its ⋯ menu. Debug logging works in both: a terminal session prints the diagnostics into the terminal, and a chat session writes them to `~/.claude/debug/` on the PC.
- **Continue a session.** The same pages offer **Continue a session**: a list of the Claude Code, Codex, Antigravity, OpenCode, GitHub Copilot, Cursor, Junie or Pi sessions stored on the PC, for this folder or all folders, including sessions started outside Mobaide (for example by running `claude` in a terminal). Picking one opens it in the chat view with its history. A Codex session keeps its saved model when you pick no model in the wizard; the permissions and the effort of the wizard apply. Sessions in the agent's own `voice-cleanup` folder are never listed.
- **Delete a stored session.** When the agent supports ACP `session/delete` (Claude Code, Codex, Junie), each row of **Continue a session** has a Delete action: a trash button on Android, a swipe action or context menu on iOS, a Delete button on the web. A confirm dialog comes first. Claude Code removes the session from the PC, also from its terminal history, and this cannot be undone; Codex moves it to its archive. A row that is open in a Mobaide chat or in another app on the PC cannot be deleted. Close a session that is still open in a terminal first: Mobaide cannot detect it there.
- **After a restart of the agent.** When the PC agent restarts (an update, a crash, a reboot of the computer), it opens your chats again by itself, with the same title, folder or worktree, history, mode, model and effort. An open chat screen follows on every device.
  - A chat that was in the middle of a turn shows "The PC agent restarted during this turn" and a suggestion that fills the composer with "Continue from where you stopped…". Nothing is sent until you send it, unless you turn on [Interrupted chats](#interrupted-chats).
  - Queued messages come back and wait. They go out after your next message, or tap **Send now**. A chat that waited for a usage limit to reset goes on waiting.
  - A chat no longer follows its background work (a shell, a monitor, a subagent), which may have stopped. The chat says so.
  - A Codex turn that ran in the shared app-server can go on without the agent. When it still runs, the chat follows it. When the agent crashed and the turn is over, the chat says that the turn may have finished or stopped.
  - After three restarts in a row without a finished turn, the chat stays closed with an error and a **Restart** button. A Claude chat does the same when the PC's Claude Code is older than 2.1.327: run `claude update` on the PC, then tap **Restart**.
  - A chat does not come back when you stopped it, when its folder or its coding agent is gone, or when it is an Auto Scan chat. Terminal sessions do not come back: use **Continue a session**.
  - The agent keeps the list of open chats, with the text and images of queued messages (images up to about 3 MB per chat; larger ones become a note in the message), in `chat_sessions/` in its state folder, readable only by its user. It holds no keys or tokens. `RESTORE_CHAT_SESSIONS=false` in the agent's env file turns all of this off, and the agent then writes no such file.
- **Live Codex sessions.** When the Codex shared app-server runs (the daemon that `codex` in a terminal starts), chat sessions join it through `mobaide/acp/codex_bridge.py`. A session open in a terminal and on the phone stay in sync both ways. This works on macOS and Linux, not on Windows, and not for workspaces with a conda env. A message typed in another app shows as **Message sent from another app on your PC**, followed by its answer. The adapter does not forward the text of that message. Closing the chat cancels only its own turn.
- **Antigravity sessions.** Each chat runs its own `agy acp` process in the session folder. Continue uses `session/list` and `session/load`, with history. It is not live: `agy` has no shared local server, so there is no sync with a terminal. **Send now** works: the message goes into the running turn as a second prompt. While the turn asks for a permission or an answer, answer it first.
- **Antigravity conversation lock.** The chat holds the lock file that `agy` uses (`~/.gemini/antigravity-cli/presence/<id>.lock`). An `agy` terminal then warns "Conversation already open". When another app holds the lock, the Continue list shows "Open in another app on your PC. Close it there first.", and the chat shows a warning notice. Two processes that write one conversation overwrite each other. After the other app closes the conversation, the next message first reopens it, so the chat shows what was sent there ("Loaded the latest messages"), and then goes out.
- **OpenCode sessions.** Each chat runs its own `opencode acp` process, apart from the server the OpenCode TUI uses. It is not live: there is no sync between a chat and a terminal on the same session. Continue lists the sessions stored per folder (`GET /api/chat/opencode/sessions`) and replays the history. The config chips come from OpenCode: model (`provider/model`), mode (Build or Plan) and, for models with variants, effort. With **Auto-approve permissions**, the agent answers each permission request with the "allow once" option and shows no card.
- **GitHub Copilot sessions.** Each chat runs its own `copilot --acp` process. It starts in the home folder and takes the session folder from `session/new`. Continue uses `session/list` (filtered by folder) and `session/load`, with history. It is not live: there is no attach to a session open in Copilot's terminal UI.
- **GitHub Copilot options.** The wizard's allow-all choice sets Copilot's ACP option `allow_all` to `on`. The chat shows it, and you can turn it off. The mode chip offers Agent, Plan and Autopilot. A model chip and an effort chip appear only when the account's Copilot plan offers more than the Auto model. The wizard has no model or effort picker for Copilot, only the **Copilot Fusion** choice below. Without allow-all, a chat you start runs shell commands that only read (`ls`, `git status`, `grep`) without a permission card, as Copilot's own terminal does; Copilot decides which commands only read. Other shell commands still ask. An Auto Scan chat with allow-all off asks for read-only commands too, because it runs unattended on issue text (Copilot CLI 1.0.127+; older versions never ask for them). **Send now** works with Copilot CLI 1.0.125+.
- **Sandbox shell commands (GitHub Copilot).** A remembered switch on the Copilot page of the new-session wizard (not in Auto Scan). On, it starts terminal and chat sessions with `copilot --sandbox`: shell commands run in Copilot's OS sandbox, under your own Copilot sandbox policy (see `copilot help sandbox`). It works together with allow-all: a command that needs to leave the sandbox still asks first. Off adds no flag, so a sandbox you saved in Copilot stays on. Needs Copilot CLI 1.0.103+ for chats. The switch appears only when the PC agent advertises it (`capabilities.cli.copilot.sandbox`), so an older agent never runs a session without the sandbox while the switch shows on. macOS uses Seatbelt. Linux needs `bwrap` 0.5.0+ and `slirp4netns`; without them every sandboxed shell command fails. Copilot's default policy still allows network access and leaves most environment variables visible, so the switch limits damage but is not full isolation.
- **Copilot Fusion (GitHub Copilot).** A remembered choice on the Copilot page of the new-session wizard (not in Auto Scan): **Off** (the default), **Standard**, **High** or **Max**. Copilot Fusion is Copilot's model router: it picks the model for each task, and High and Max can use more than one model. A tier starts terminal and chat sessions with `copilot --model fusion --fusion-tier <tier>`. **Continue a session** uses the tier that the wizard shows. Off adds no flag, so Copilot's own model setting applies, and a continued session keeps the tier it had. Needs Copilot CLI 1.0.124+: with an older one the start fails before a worktree is made, and the message says how to update. High and Max can use more AI credits and need a Copilot plan that includes them. With another plan Copilot refuses to start the session: the chat says so, and a terminal session prints Copilot's message and ends. The choice appears only when the PC agent advertises it (`capabilities.cli.copilot.fusion_tier`). Limits: the chat does not show that Fusion is on (Copilot names the model "Auto"). If you pick a named model in the chat, the session leaves Fusion, also after a Restart; to use Fusion again, start a new session.
- **Cursor sessions.** Each chat runs its own `cursor-agent acp` process, started in the session folder. Continue lists Cursor chat sessions only: Cursor keeps them apart from the sessions of its terminal UI, so a session started in Cursor's terminal UI cannot be continued in the chat.
- **Cursor options.** Mode (Agent, Plan or Ask), the model, and the picked model's settings (effort, context, fast) are chips inside the chat. The wizard has no model picker for Cursor. A shell command that is not in Cursor's allowlist asks for approval (**Allow once**, **Allow always** or **Reject**). File edits do not ask; that is Cursor's own behaviour. Cursor's questions show as a form. A Cursor plan shows as a message plus a card with **Accept plan** and **Reject plan**; in Plan mode the card also offers **Accept and start**, which switches to Agent mode and sends "Implement the plan.". Cursor's task list shows as the plan chip. The wizard's one launch option is **Run everything without asking (dangerous)**, which starts `cursor-agent --force` (Cursor's Run Everything; commands that Cursor's settings deny still do not run). The worktree section and the **Open sessions in** choice also apply. Terminal sessions run the Cursor TUI.
- **Junie sessions.** Each chat runs its own `junie --acp=true` process (JetBrains Junie CLI), started in the session folder. Continue lists Junie sessions, including ones started in Junie's own terminal UI. The chat asks **Trust this folder?** before it opens a folder Junie has not trusted, because Junie loads a folder's MCP servers, skills and commands without asking over ACP. A folder you trusted in Junie's terminal UI needs no question. The chat has no sign-in: sign in from a Junie terminal session with **Open sessions in** set to **Terminal**, then restart the chat. If no model can answer, the chat shows an error that says how to get one: Junie Lite works only in Junie's terminal UI and in JetBrains apps.
- **Junie options.** The model, the effort and Brave mode (Auto, Brave or Safe) are chips inside the chat; the mode (Default, Plan or Goal) is under **More settings**. The wizard has no model picker for Junie. The wizard's launch options are **Plan mode** and **Brave mode (dangerous)**. Plan mode starts the session in Junie's Plan mode: Junie prepares a plan and asks before it changes files. Brave mode runs every command without asking, for this session only. The worktree section and the **Open sessions in** choice also apply. Terminal sessions run the Junie TUI. Junie's voice cleanup runs on Junie Lite and is in voice-input.md.
- **Pi sessions.** Each chat runs its own `pi` process (RPC mode) in the session folder, through the agent's bridge `mobaide_agent/mobaide/acp/pi_bridge.py`. Continue lists Pi's own session files (`~/.pi/agent/sessions`), the same as `pi --resume`. It is not live: there is no sync with a session open in Pi's terminal UI. A project-level `sessionDir` from `.pi/settings.json` is not read for the list.
- **Pi shutdown.** When a Pi chat ends, Pi can still be saving a renewed login, closing its MCP servers or running extension handlers. The bridge closes Pi's input and gives it 5 s to exit on its own. Then it sends SIGTERM twice, 0.5 s apart, and after that SIGKILL (on Windows it ends the process tree at once). The agent kills the bridge and Pi only if both are still there 8 s after the close. This applies to Stop, Restart, a new conversation, a restart after sign-in, a Stop that Pi does not answer, and a stop, restart or update of the PC agent. **Force stop** does not wait: it kills Pi after 0.5 s, also when a Stop is already running. Two cases are not protected: a stop of the Windows service ends every process at once, and Pi older than 1.5.1 does not wait for a login renewal when it exits.
- **Pi chat options.** Chips: Model (the models of all signed-in providers) and Thinking. **Send now** works (Pi's `steer`). `/compact [what to keep]` is supported. Pi's extension commands, prompt templates and skills are in the commands list. Pi's built-in terminal commands (`/model`, `/settings`, and so on) are not available in the chat. Extension dialogs become approval cards or forms. Context use is shown. The session cost (Pi's own total, as in its footer) is shown for a provider with an API key or another pay-per-token login. It is not shown for a subscription login (ChatGPT, Claude, GitHub Copilot and others): Pi prices those turns at list prices, which is not what you pay. The cost is the total of the whole session: after a switch from a subscription model to a pay-per-token model, it also counts the earlier subscription turns at list price.
- **Pi wizard.** The Pi page shows "Pi runs commands and edits files without asking. Pick the model and the thinking level inside the session.", the worktree section and the **Open sessions in** choice. There is no model or thinking picker in the wizard.
- **Code Mode.** Code Mode lets the coding agent write JavaScript that makes several tool calls in one step. The wizard has a **Code Mode** toggle for three agents. The choice is remembered per device. Continue sends it as it stands (Claude Code: see below). The Auto Scan wizard has the same toggle for these agents (see Auto Scan Mode).
  - **Claude Code.** Under Advanced. Default off. It needs Claude Code 2.1.323 or later (native build, Claude subscription or Console account), and 2.1.332 or later with **Chat**.
    - **Terminal.** The launcher sets `CLAUDE_CODE_EXPERIMENTAL_CODE_MODE=1`. On first use, Claude Code asks to confirm and relaunches itself; the session stays open.
    - **Chat.** Through the Agent SDK, Claude Code reads the switch only from the launch's own settings, not from the environment or `~/.claude/settings.json`. So the agent sends `{"env": {"CLAUDE_CODE_EXPERIMENTAL_CODE_MODE": "1"}}` as the session's settings (`_meta.claudeCode.options.settings` in `session/new` and `session/load`). Claude Code asks nothing there: the toggle is the opt-in. The tool calls of a script show as ordinary tool cards. A continued chat keeps the mode it started in, whatever the toggle says: on Claude Code 2.1.332 or later the agent turns Code Mode on for every load of a stored Claude chat (Continue, fork, a restart after the first turn). Claude Code never adds Code Mode to a chat that started without it, and a Code Mode chat loaded without it would lose Code Mode for good. The toggle decides for a new chat and for New conversation. The toggle shows with **Chat** only when the agent says that its Claude chat honours Code Mode (`capabilities.chat.claude.code_mode`). With an older agent the toggle is hidden there, the choice is kept, and the session starts without Code Mode.
    - Mobaide's Claude hooks get `"onFailure": "continue"` in these sessions, because a failed hook would refuse tool calls. A `0` in your `settings.json` or managed settings still wins.
  - **Pi.** Default off. It needs Pi 1.1.0 or later. The launcher adds `--tools +codemode` (Pi's built-in `codemode` tool), in terminal sessions and in the chat bridge.
  - **OpenCode.** Default on, for OpenCode 2 (the `execute` tool for MCP tools). Off appends the rule `{"action":"execute","resource":"*","effect":"deny"}` to `OPENCODE_CONFIG_CONTENT`, after your own rules. In the terminal UI it also starts `opencode --standalone`, so the rule stays with that session and not with the shared background service. OpenCode 1 has no Code Mode: nothing changes there. On Android the OpenCode and Pi toggles sit under a **Tools** heading.
- **No memory (Claude Code).** Under Advanced in the wizard, for new sessions and Auto Scan. It turns off Claude Code's auto memory: Claude does not load `MEMORY.md` and does not write notes to `~/.claude/projects/<repo>/memory/`. `CLAUDE.md` files still load. The launcher sets `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` for terminal and chat sessions. With the toggle off, Mobaide sets nothing, so your own setting stays in control. A `0` in your `settings.json` or managed settings still wins.
- **Ultracode (Claude Code).** Under Advanced in the wizard, for new sessions and Auto Scan. It turns on Claude Code's dynamic workflows (the `ultracode` setting in a terminal, the `ultracode` option in a chat). It does not change the effort: the session runs at the effort you pick, as with `/effort` in Claude Code 2.1.284 or later.
- **Pi terminal sessions.** The session runs `pi`. "Your turn" alerts come from OSC 7501 reports (`app=pi`): Pi sends the support query and the agent answers it. Pi's voice cleanup is in voice-input.md.
- **Claude Code sessions.** There is no live attach. Close the session in the other terminal first: two writers on one session interleave.

The wire details are in [PROTOCOL.md](../PROTOCOL.md).

## Remote Terminal

Full bidirectional terminal I/O with Claude Code sessions from your phone.

## Terminal Display Modes

A Settings toggle chooses between two modes:

| Mode | Behaviour |
|---|---|
| `Full` | Auto-fits the viewport and recomputes columns on rotation. |
| `Static` | User-chosen column count, 60–240, default 120. The surface is wider than the viewport, so you pan horizontally. Typing pans the view to keep the cursor visible. |

## Multi-Session

Run and switch between up to 32 concurrent sessions on one agent. 32 is the default `max_sessions`, which is configurable.

A running session that is mid-turn shows an animated accent square and a "Working" chip in the session list and sessions panel. A muted "Background" chip shows while the main agent is parked and only passive background work runs (a background shell, a monitor, a scheduled wakeup). "Needs permission" outranks both, and they outrank "Ready". The agent reports this as the session's `activity` (`working`, `waiting` or `idle`) for Claude, Auto Scan and Junie terminal sessions (Junie: `working` or `idle`, from its hooks or, with no hooks, from its OSC 7501 reports) and for Claude, OpenCode, GitHub Copilot and Antigravity chat sessions, and `working` or `idle` for the other chat sessions. Codex, Antigravity, OpenCode, GitHub Copilot, Pi, Terminal and custom terminal sessions take `working` or `idle` from the OSC 7501 status reports their program writes; a Cursor terminal session or a plain shell writes none and shows no Working state. In a Claude terminal session, interrupting a turn with Esc or Ctrl+C clears "Working" within a second, with no alert. In a Junie terminal session, Esc does the same, except that a Junie session with no hooks on Windows shows "Working" until Junie reports the stop, 8-15 s later. An Esc that only closes a menu or clears the input changes nothing.

When a Claude, Codex or OpenCode chat meets a usage limit (for example the 5-hour limit), it continues by itself after the limit resets. The queue shows an **Auto-continue** row with the time in your local time; tap its Cancel button to stop it. A message you send meanwhile cancels the wait and goes out at once. There is no push alert while the chat waits. The chat waits only for a reset at most 6 hours away and continues at most 3 times in a row without a message from you. The agent must send the reset time: this needs `claude-agent-acp` 0.107.0 or later, `codex-acp` 2.14.0 or later, or OpenCode 2.5.1 or later. OpenCode chats wait only when OpenCode gives a retry time for the limit; without a reset time the chat shows the error and sends the usual alert. Wire details: the chat state key `limit_wait` in PROTOCOL.md.

A Claude or Codex chat on a subscription shows how much of the plan's limits is used, for example the 5-hour and the weekly limit. Tap the context bar in the top bar: each limit has a percent used, a bar and its reset time in your local time. When a limit is close, a chip such as "5h 91%" appears at the context bar; it shows the fullest limit. A limit leaves the view when its reset time passes and comes back with the next report from the agent. A login with an API key has no plan limits, so nothing shows. This needs `claude-agent-acp` 0.117.0 or later, or `codex-acp` 2.14.0 or later; with an older adapter the chat looks as before. The agent on your computer reads no login file and calls no provider for this: the coding agent's own adapter reports the numbers. Wire details: the chat state key `plan_usage` in PROTOCOL.md.

In a Claude chat, a turn can end while work it started still runs. The chat header then shows "Working in background" (a workflow or a sub-agent) or "Background task" (only a background shell, a monitor or a scheduled wakeup) in place of "Ready". You can still send a message. "Ready" comes back when that work ends. Wire details: the chat state key `background` in PROTOCOL.md.

OpenCode, GitHub Copilot and Antigravity chats follow background work too, from each agent's own signal:

- **OpenCode 2.3+.** While a background subagent runs, the header shows "Working in background". Its tool calls show in the chat, with the subagent's name before the title.
- **OpenCode (model retries).** When a model call fails with a retryable error (a rate limit, an overloaded provider), OpenCode waits and tries again. The header then shows the wait in place of "Working", for example "Retry 2 at 14:05 · Rate limit" in your local time. "Working" comes back when the next attempt starts. Wire details: the chat state key `retry` in PROTOCOL.md.
- **GitHub Copilot.** While the reply is done but an attached background shell still holds the prompt, the header shows "Background task" with the elapsed time. Messages you send wait in the queue until the prompt ends. With Copilot CLI 1.0.125+, **Send now** gives Copilot a queued message at once, and the background shell keeps running. In a turn that Copilot starts by itself, **Send now** stops the command that runs at that moment, and Copilot goes on with your message.
- **All three.** When finished background work (a subagent, a shell) wakes the agent after its answer, the chat shows that turn as running. You can stop it, and messages you send wait for it. Copilot reports the end of such a turn. For OpenCode and Antigravity, the turn ends after 20 s with no new output and no tool still running. After 10 minutes with no new output it ends even with a tool still running.

Claude Code, Codex and Cursor chats show each subagent as a card in the chat: its title, state (Running, Needs you, Done, Stopped or Failed), the task it got, its tool calls, its checklist progress and its answer. The subagent's tool calls show inside its card, not between the main agent's steps, and its checklist no longer replaces the plan chip. A card starts collapsed: its title, state and one line (the newest tool call while it runs, then the first line of its answer); tap it to see the rest. Two or more subagents in a row (only thinking and tool calls between them) share one group card, for example "12 subagents · 3 running · 9 done", which starts collapsed too, so a long fan-out takes one line of the chat. In an open group the subagents still working come first, then the failed, stopped and done ones, each in launch order. A subagent that needs you (or has a subagent that needs you) is never hidden: it leaves its group and stays open until it is answered. A permission request from a subagent shows as usual, with the subagent's name before the title. **Stop** on a card stops only that subagent, and the main agent goes on; it shows for running Claude subagents and for Codex subagents while they can be interrupted, never for Cursor or for a continued session's old subagents. In a Codex chat, a subagent that still runs after the answer shows "Working in background". A Cursor turn waits for its background subagents and includes their results, so the chat reads Working until they end, and Stop ends them too. Wire details: the `subagent` item in PROTOCOL.md.

### Sessions panel

The sessions panel is on every session screen. Open it with the ☰ button in the top bar. On Android and iOS, a swipe from the left edge also opens it. The panel shows a tree: Mobaide agent → workspace → session.

- **Agents.** Every agent of your account is a node. An online agent shows its sessions. An offline agent shows only its name, except the agent of the session on screen.
- **Agents order.** Online agents come first, then offline agents. Each part is in your own order.
- **Workspaces.** Under each agent, sessions are in groups by workspace. First come the workspaces that have sessions, in the agent's order. Then come workspaces that only sessions still name (deleted or renamed). Then comes "Other folders", for sessions outside every workspace. A session that you started in a typed folder goes under the deepest workspace that holds that folder. An Auto Scan session goes under its workspace, also when it runs in an issue worktree outside the workspace folder.
- **Other workspaces.** The workspaces with no session are folded under "Other workspaces (N)" at the end of the agent. Each has a "+". The node stays folded until you open it.
- **Reorder.** The reorder button in the panel header shows the agents and the workspaces as lists with drag handles: online agents, offline agents, and the workspaces with sessions of each online agent. A row moves only inside its list. The agent order is saved on the server for your account (`PUT /api/agents/order`) and reaches your other devices live (`agent_order.updated`). The workspace order is the agent's own order, as in the new-session wizard. On Android and iOS, a swipe does not close the panel while the reorder view shows. If a save fails, the list goes back and "Reorder failed — reverted." shows.
- **New sessions.** The "+" on an agent opens the new-session flow on that agent. The "+" on a workspace opens it with that workspace already chosen, at the step where you pick the CLI agent.
- **Folding.** Tap an agent or a workspace header to fold it. The app keeps your folds after a restart. The panel always unfolds the agent and the workspace of the session on screen.
- **Other agents.** Tap a session of another agent to connect to that agent and open the session. Back then shows that agent's sessions list, and does not open a session by itself. The panel stays open while the app connects. If the agent went offline, you stay on your current session and the app tells you.
- **Scroll.** When the panel opens, it scrolls the session on screen into view. Android and iOS put it in the middle of the list, and do so again when another agent's list arrives and moves the row, unless you have already scrolled the panel. On the web, the list opens where you last left it and scrolls only when the session on screen is out of view. So a switch in the pinned panel leaves the list in place.
- **Stop.** Each running session has a Stop button. When you stop the session on screen, the nearest open session of the same agent opens, in tree order.

The Sessions screen shows the same tree for its one agent: the workspaces with sessions, "Other folders", then "Other workspaces". It shares the folds of the panel. Its Reorder action orders the workspaces that have sessions.

To show the sessions of the other agents, the client keeps one live connection to each online agent. Android and iOS keep these connections while the panel is open and the app is in the foreground, and close them 30 s after that. The web client keeps them while a session screen is open.

## Managed CLI agents

The agent runs Claude Code by default. It can also launch the [OpenAI Codex CLI](https://developers.openai.com/codex/cli), the [Antigravity CLI](https://antigravity.google/docs/cli) (binary `agy`), [OpenCode](https://opencode.ai/docs/), the GitHub Copilot CLI (binary `copilot`), the [Cursor CLI](https://cursor.com/cli) (binary `cursor-agent`; Cursor became Grok Build on 2026-11-30, and its docs call this the legacy CLI), [Junie](https://junie.jetbrains.com) (binary `junie`) or [Pi](https://pi.dev) (binary `pi`) as additional managed coding agents.

### Agent kinds at a glance

| Kind | `cli` value | Options block | Executable setting | If the binary is missing |
|---|---|---|---|---|
| Claude Code | `"claude"` | | `MOBAIDE_CLAUDE_BIN` | |
| Codex CLI | `"codex"` | `codex_options` | `MOBAIDE_CODEX_BIN` | 503 with `codex_cli_missing` |
| Antigravity CLI | `"antigravity"` | `antigravity_options` | `MOBAIDE_AGY_BIN` | 503 with `antigravity_cli_missing` |
| OpenCode | `"opencode"` | `opencode_options` | `MOBAIDE_OPENCODE_BIN` | 503 with `opencode_cli_missing` |
| GitHub Copilot | `"copilot"` | `copilot_options` | `MOBAIDE_COPILOT_BIN` | 503 with `copilot_cli_missing` |
| Cursor | `"cursor"` | `cursor_options` | `MOBAIDE_CURSOR_BIN` | 503 with `cursor_cli_missing` |
| Junie | `"junie"` | `junie_options` | `MOBAIDE_JUNIE_BIN` | 503 with `junie_cli_missing` |
| Pi | `"pi"` | `pi_options` | `MOBAIDE_PI_BIN` | 503 with `pi_cli_missing` |
| Custom agent type | `"custom_<id>"` | | The stored launch command | |

`MOBAIDE_CODEX_BIN`, `MOBAIDE_AGY_BIN`, `MOBAIDE_OPENCODE_BIN`, `MOBAIDE_COPILOT_BIN`, `MOBAIDE_CURSOR_BIN`, `MOBAIDE_JUNIE_BIN` and `MOBAIDE_PI_BIN` all mirror `MOBAIDE_CLAUDE_BIN`. The operator uses them to point the agent at each executable. Without `MOBAIDE_COPILOT_BIN`, the agent looks in PATH, then the npm fallback folders, then (on Windows) the WinGet link. On Windows, `deploy/install.ps1` finds the `copilot` command and writes `MOBAIDE_COPILOT_BIN` (see [deployment.md](deployment.md)). On other systems, set `MOBAIDE_COPILOT_BIN` by hand if the agent cannot find the binary. Without `MOBAIDE_CURSOR_BIN`, the agent looks in PATH, then `~/.local/bin`, then (on Windows) `%LOCALAPPDATA%\cursor-agent`. On Windows, `deploy/install.ps1` finds `cursor-agent` and writes `MOBAIDE_CURSOR_BIN`; on other systems, set it by hand if the agent cannot find the binary. Without `MOBAIDE_JUNIE_BIN`, the agent looks in PATH, then `~/.local/bin/junie` (on Windows `%USERPROFILE%\.local\bin\junie.bat`), where Junie's install script puts its launcher. On Windows, `deploy/install.ps1` finds `junie` and writes `MOBAIDE_JUNIE_BIN`. Without `MOBAIDE_PI_BIN`, the agent looks in PATH, then `~/.pi/agent/bin` (Pi's own installer), then the npm fallback folders. On Windows, `deploy/install.ps1` finds `pi` and writes `MOBAIDE_PI_BIN`. Install Pi as in the [Pi quickstart](https://pi.dev/docs/latest/quickstart).

### Create-session contract

The create-session wire contract is REST `POST /api/sessions` and the relay `create_session` control message. It takes an optional `cli` discriminator and a matching options block:

| Options block | Fields |
|---|---|
| `codex_options` | model, sandbox, approval, reasoning effort, full-auto, auto review (`--approve-for-me`, Codex 0.147.0 or later), initial prompt |
| `antigravity_options` | model, skip-permissions, sandbox, add-directories, worktree/branch |
| `claude_options` | includes `code_mode` (default `false`) |
| `opencode_options` | auto-approve, initial prompt (up to 32000 characters; no client sends it), worktree/branch/base branch, connect (sign in to a provider), `code_mode` (default `true`) |
| `copilot_options` | allow-all, sandbox, Copilot Fusion tier (`fusion_tier`: `standard`, `high` or `max`; Copilot CLI 1.0.124 or later), worktree, branch name, base branch |
| `cursor_options` | force (run everything without asking), worktree, branch name, base branch |
| `junie_options` | plan mode, brave mode, worktree, branch name, base branch |
| `pi_options` | worktree, branch name, base branch, `code_mode` (default `false`) (no approval switch: Pi runs its tools without asking) |

In `antigravity_options`, skip-permissions and sandbox are mutually exclusive, and the server rejects the combination.

A Code Mode launch on a CLI that is too old answers 400 ("Code Mode needs <CLI> <min> or later. This PC has X: run `<cli> update` there, or turn Code Mode off.").

### Custom agent types

Users can define up to 20 custom agent types (display name + launch command) on each computer. The agent keeps them in `custom_agent_types.json` next to `projects.json` and serves them at `/api/custom-agent-types` (capability `custom_agent_types`). The `custom_agent_types.changed` event keeps the clients in sync. The central server's account-scoped list stays for agents from before this step.

- **Managing them.** The create-session mode picker has one card per type, plus an "Add custom agent…" card. Long-press a custom card for Edit/Delete.
- **Launching one.** The client sets `cli` to the type's `custom_<id>` kind and never sends the command. The agent resolves the command from its own list and spawns it via the user's login shell as a plain terminal session. The relay's `resolved_command` is only a compatible-mode fallback on plaintext paths, for a type the agent does not have. Agent-direct REST resolves locally. The create flow keeps the "Create worktree" toggle for git workspaces.
- **No import.** The account list does not move to a computer that keeps its own list. Add each type again on that computer. The new type gets a new ID, so old shortcuts of that kind do not apply to it. When the computer's list is empty and the account list is not, the mode picker shows "Custom agents are now saved on each computer. Add yours again here." It copies no command.
- **Deleting one.** This soft-deletes its kind-scoped saved shortcuts in the same transaction.
- **Older agents.** Pre-v7 agents are gated with a 409 `agent_update_required` on custom launches.

The wire details are in [PROTOCOL.md](../PROTOCOL.md).

### Codex and Antigravity sign-in

**Codex (terminal sessions).** When Codex is installed but not signed in, the agent detects this before spawning. It returns a `codex_auth_required` marker (HTTP 401) instead of hanging on Codex's interactive login. A Codex chat session does not return this marker: it shows the in-chat **Sign-in needed** card instead. For a terminal session, the app then prompts for an OpenAI API key and posts it to `POST /api/codex/login`, before retrying the create. That route runs `codex login --with-api-key`, with the key fed on stdin and never persisted by the agent.

**Antigravity (terminal sessions).** There is no auth probe. An unauthenticated `agy` shows its Google Sign-In prompt in the PTY, so the operator pre-authenticates `agy` on the host before launching a session, or uses a Gemini API key (below). Chat sessions sign in from the chat card.

**Antigravity Gemini API key.** `agy` can also run on a Gemini API key instead of a Google login. Every token is then billed to the key's Google Cloud project, with its spend caps, and the work does not use the Google plan's quota. The key is optional and is off everywhere by default.

- **Where to set it.** My Agents → ⋯ → Settings → **Antigravity API key** (web: Agents → Settings) shows whether a key is saved, and lets you add, replace or remove it. With a saved key it also has four switches under **Use the key for**: **Chats**, **Terminal sessions**, **Auto Scan** and **Voice cleanup**. All four are off until you turn them on. The chat sign-in card can also save or use a key (it turns on the session's switch only: **Chats**, or **Auto Scan** for an Auto Scan chat).
- **Storage.** The PC agent keeps one key per PC, in `<state dir>/antigravity-gemini-key` (mode `0600`). The key never goes back to a client, and agy writes nothing to its own `settings.json`. Removing the key turns every switch off.
- **Check.** When you save a key, the agent asks Google (`GET /v1beta/models`, free) whether it works. Google's reason refuses a bad key. When Google cannot be reached, the key is saved and your first message checks it. A bad key that slips through shows "API key not valid" as the agent's reply, not as a sign-in card.
- **How each path uses it.** Chats (also the Continue list and forks) send the key in ACP `authenticate` (`_meta.apiKey`), so the chat process and the commands it runs do not see it. An `agy` that refuses `_meta` starts again with the key in its env, and the chat then shows the warning "Commands in this chat can read your Gemini API key". An Auto Scan chat never does this: it fails to start with a note to use the terminal view or a Google login. Terminal sessions and terminal-UI Auto Scan get `GEMINI_API_KEY` in their env and `--settings <state dir>/antigravity-key-settings.json` (`{"modelProvider": "gemini"}`). Every command such a session runs can read the key, so use a key restricted to the Gemini API, with a spend cap. Voice cleanup adds `"modelProvider": "gemini"` to its own settings file and the key to its env.
- **Models.** The key's catalog lists Gemini models only. The model lists in the wizards follow the **Terminal sessions** switch. A terminal session drops a model the key does not offer (before the key's list is known: any non-Gemini model) and starts on agy's default; a chat keeps a picked model only when the route offers it.
- **Switching.** A running session keeps its login until Restart. A conversation continued on the other login sees the other model list.
- **Data use.** With a free-tier key, Google may use your prompts and code to improve its products. Use a project with billing on for private code.
- **What the key loses.** agy's Remote Control, `--remote-agent`, its own voice dictation and `/usage`. Mobaide uses none of them.

**OpenCode.** There is no auth probe: OpenCode starts without an account and has free models. Sign in from the app with **Connect a provider** on the OpenCode options screen, or on the PC with `opencode auth login`.

### OpenCode terminal sessions

- **Wizard.** OpenCode is the sixth built-in mode, after Antigravity (default order: Claude, Codex, Antigravity, OpenCode, GitHub Copilot, Cursor, Junie, Pi, Auto Scan, Terminal). Options: **Auto-approve permissions (dangerous)**, the worktree section and the **Open sessions in** choice. Launch options are remembered per device. The card is disabled with "Update Mobaide on your PC to use OpenCode." when the agent lists no `opencode` CLI, and with "OpenCode CLI is not installed on the agent." when the binary is missing.
- **Launch.** `opencode [--auto]` runs in the session folder. `--auto` is the **Auto-approve permissions** option: OpenCode accepts every request its rules do not deny.
- **No model picker.** The OpenCode 2 TUI has no `--model` or `--agent` flag. Pick the model and the Build or Plan agent inside the session.
- **Tabs off.** The launcher starts the TUI with `OPENCODE_CLI_CONFIG_CONTENT={"tabs":{"mode":"off"}}`, merged into your own value. Your own `tabs` key wins. OpenCode shares one tab set per folder, and its status report covers all tabs. With tabs on, a request in one session would alert every session of the project.
- **Binary lookup.** `MOBAIDE_OPENCODE_BIN`, then PATH, then `~/.opencode/bin/opencode`, npm-global, Homebrew and `~/.bun/bin`. On Windows: `%USERPROFILE%\.opencode\bin\opencode.exe`, npm shims and Bun. The Windows installer does not detect OpenCode.
- **Connect a provider.** The OpenCode options screen has a **Connect a provider** card (web: **Connect a provider…**). It starts a terminal session that runs `opencode auth login`, with no worktree and the other options ignored. When the command exits, the session ends as a normal stopped session and leaves the list. The launch options are not remembered for it.
- **Voice cleanup.** Available. It uses the small model of OpenCode's default provider, the one OpenCode picks by default to name sessions (for example Claude Haiku when the default model is a Claude model). It keeps the default model when that provider has no small model or the default model is free. It needs OpenCode 2.2.6 or later; an older one asks you to run `opencode upgrade`. Your `~/.claude/CLAUDE.md` is not used. Your global OpenCode config still applies: its `AGENTS.md` joins the prompt and its MCP servers start on each cleanup (up to about 3 s more). Each run is archived, so it stays out of OpenCode's own session picker and `--continue`. Details are in voice-input.md.

### On-screen control-key bar

The terminal's on-screen control-key bar is CLI-aware and sends raw PTY bytes. It is Android/iOS only, together with the chord picker and saved shortcuts. The web client removed them because a desktop has a physical keyboard, so every chord types directly into the terminal instead (see [docs/web-client.md](web-client.md)).

| Session kind | Keys | Layout |
|---|---|---|
| Claude, shell, auto-scan | 14 | Mode `Shift+Tab`, Rewind `Esc Esc`, Esc, Ctrl+C, Enter, Tab, Backspace `DEL 0x7f`, arrow keys, `Ctrl+O`, `Ctrl+R`, `Ctrl+L` |
| Codex | 16 | The same bar, with the approval answers Approve `y` / Reject `n` prepended |
| OpenCode | 11 | Mode `Shift+Tab` (cycles the agent), `Ctrl+P` (command palette), then the neutral set: Esc, Ctrl+C, Enter, Tab, Backspace, arrow keys |
| Antigravity | 15 | `Ctrl+K`, `Ctrl+G`, `Ctrl+D`, then Esc, Ctrl+C, Enter, Tab, Backspace, arrow keys, `Ctrl+O`, `Ctrl+R`, and `Ctrl+L` |
| GitHub Copilot | 14 | The same as Claude Code: Mode `Shift+Tab`, Rewind `Esc Esc`, Esc, Ctrl+C, Enter, Tab, Backspace, arrow keys, `Ctrl+O`, `Ctrl+R`, `Ctrl+L` |
| Cursor | 15 | Mode `Shift+Tab` (Agent / Plan / Ask), the approval answers Approve `y` / Reject `n`, then Esc, Ctrl+C, Enter, Tab, Backspace, arrow keys, `Ctrl+O`, `Ctrl+R`, `Ctrl+L`; no Rewind |
| Junie | 13 | Mode `Shift+Tab` (toggles Plan), `Ctrl+P` (opens the plan), then Esc, Ctrl+C, Enter, Tab, Backspace, arrow keys, `Ctrl+O`, `Ctrl+R`. No approval answers (Junie asks with a list), no Rewind and no `Ctrl+L`. |
| Pi | 13 | `Shift+Tab` Thinking (cycles the thinking level), `Ctrl+P` (next model), `Ctrl+L` (model list), `Ctrl+O` (expand tool output), then the neutral set: Esc, Ctrl+C, Enter, Tab, Backspace, arrow keys. No Rewind and no `Ctrl+R`: two taps on Esc open Pi's session tree. |
| Custom agent | 9 | Esc, Ctrl+C, Enter, Tab, Backspace, arrow keys |

Notes on individual keys:

- **Mode `Shift+Tab`** cycles plan/accept-edits/normal.
- **Backspace `DEL 0x7f`** erases characters typed directly into a TUI.
- **`Ctrl+K`** approves the pending subagent action in Antigravity. **`Ctrl+G`** opens the prompt in your external editor, and **`Ctrl+D`** exits.
- **Custom-agent sessions** have a kind-neutral bar with no Claude-specific `Ctrl+O`/`Ctrl+R`/`Ctrl+L`, whose bindings an arbitrary CLI may not share.

### Custom shortcuts

Every kind's bar ends with a custom-shortcut trigger (⌘) that opens a chord picker.

- **Chords.** A chord is Ctrl/Alt/Shift (max two) + A–Z, 0–9, F1–F12, Tab, Enter, Space, or Backspace. Chords that legacy bytes cannot express use a CSI-u fallback and are marked as possibly unsupported per CLI.
- **Recents.** Recently used chords are remembered per session kind, on the device.
- **Saved shortcuts.** A chord can be saved as a button after the ⌘ trigger, with an optional name, per session kind. Tap sends the chord, and long-press offers Rename/Remove. Saved shortcuts are stored server-side per user and sync live across the user's devices.

## Explicit Keyboard & Direct TUI Input

**When the keyboard appears.** The soft keyboard is raised only by explicit user action: tapping the composer text field or the "Show keyboard" button. It never auto-raises from terminal output.

**When it goes away.** It is dismissed when you leave the session. On iOS, touching anywhere on the terminal surface while a keyboard is up also dismisses it, with that touch spent rather than also acting on the terminal. Android and web mirrors are tracked but not yet implemented.

**Hiding the composer.** Composer visibility is purely user-controlled.

- A "Hide command field" button collapses the "Type command…" composer behind a persistent labeled "Command field" chip, docked at the always-visible control-key bar.
- That collapse sticks across TUI episodes and reconnects until revealed.
- While it is hidden, the terminal is the input field. The "Show keyboard" icon button beside the "Command field" chip raises the IME on the terminal surface itself, so typed characters route directly to the remote PTY.

**Sending from the command field.** Send first clears the input line of the program in the session, so the message replaces text already typed there. Shells and CLIs with readline-style keys get Ctrl+A, Ctrl+K. The PC agent sends Esc to the Windows cmd.exe prompt instead, and the terminal's erase-line key (usually Ctrl+U) to a program that reads plain lines on Linux and macOS (dash, a password prompt). While cmd.exe runs another program (PowerShell, Python, ssh), the message goes without a clear, so text typed there before stays in front of it. An agent older than this change runs every message in a cmd.exe session as the command `^A`.

**Terminal size.** The soft keyboard never resizes the terminal grid or the remote PTY.

- The terminal-and-input column pans up and the terminal counter-pans to follow the cursor, so the TUI's active input row stays visible above the IME.
- That holds whether the row sits at the grid bottom (Claude Code, shells with history — full pan, as before) or near the top (a fresh shell prompt, Antigravity's banner + input box).
- Grid resizes happen only on rotation, composer show/hide, and display-mode changes.

## Terminal Sessions

The third tile on the create-session screen opens a raw shell anchored to the selected workspace's cwd. Session cards show the `Terminal` kind label.

| Platform | Shell |
|---|---|
| Windows | `cmd.exe` |
| Linux/Unix | The user's login shell: resolved `$SHELL`, falling back to the account's password-database shell, then `/bin/sh` |

For stored git workspaces, tapping the tile first shows a "Terminal session" config page with a "Create worktree" toggle and an optional branch name, mirroring the Claude Standard config page. Non-git workspaces and custom paths skip the config page and start the shell immediately.

## Worktree Base Branch

When "Create worktree" is on for a git workspace, the config page shows a "Base branch" picker. The new worktree branch starts from the selected branch. This works for Claude, Codex, Antigravity, OpenCode, GitHub Copilot, Cursor, Junie, Pi and Terminal sessions.

- **List.** The picker lists the local branches and the remote-tracking branches. Before it lists, the agent runs a best-effort fetch of all remotes, so new remote branches appear and deleted ones disappear. The fetch has a 10 s limit, never asks for a sign-in, and is reused for 30 s. Offline, or when one of the remotes fails, the picker shows the last fetched branches and says that remote branches may be out of date. It has a search field. The default branch is first, then the newest branches.
- **Refresh.** The open picker has a Refresh button. It fetches all remotes again at once, even within the 30 s reuse, and replaces the list when the agent answers. The old list stays on screen meanwhile. If the picked branch is gone after the refresh, the picker selects the last used or the default branch again.
- **Default.** The agent picks `origin/HEAD` first, then `origin/main`, then the local `main`.
- **Memory.** The agent remembers the last base branch for each workspace. Every client and device preselects it the next time. A pick of "Default branch" clears it. If that branch is gone, the picker selects the default.
- **Fresh start.** For a remote base, the agent fetches that remote before it creates the worktree. The fetch has a 10 s time limit and never asks for a sign-in. If the remote does not answer in time, the worktree starts from the last fetched state, and the next minute of creates in that workspace skips the fetch.
- **Older agents.** Clients hide the picker without `capabilities.git.worktree_base`.
- **Location.** New worktrees go to `<MOBAIDE_WORKTREES_DIR>/<workspace folder name>/<slug>`, outside the workspace, so no `.gitignore` entry is needed. The default is `~/.mobaide/worktrees` (`%USERPROFILE%\.mobaide\worktrees` on Windows). `~` and environment variables are expanded, and a relative path starts at the home folder. A workspace sub-folder holds a `.mobaide-project` file that names its repo; a second repo with the same folder name gets `<name>-<8 hex>`. A linked worktree that already exists at `<workspace>/<WORKTREE_BASE>/<slug>` (default `mobaide_worktree`) is still reopened, but new ones never go there. Uninstall does not delete the worktrees folder. A chat in a worktree uses the folder trust of the main checkout: when the agent already trusts that folder, the chat does not ask, and it records the trust for the worktree too. When it does not, the chat asks once, and the answer covers the main checkout and all its worktrees. This holds for every agent whose chat asks for folder trust, and for worktrees made outside Mobaide.

Wire details are in PROTOCOL.md, *Delta 2026-11-09: worktree base branch*.

## Custom Path Sessions

A "Custom path…" entry in the workspace picker launches a one-off Claude or Terminal session in any folder on the agent machine, without adding it to `projects.json`. The agent validates the path (absolute, exists, is-directory) and returns a clean 400 on bad input.

The last 5 per-agent paths are offered again, and each can be forgotten. A path is recorded only after the session is actually created. The list is device-local, and it is cleared on sign-out and account deletion, since the paths name the user's own workstation.

## Reorderable New-Session Lists

In the new-session wizard, users can drag workspaces and agent modes into the order they want. For example, the most-used workspace or agent goes to the top. The sessions panel and the Sessions screen also order the workspaces and the agents (see "Sessions panel").

| List | Where the order is saved | Scope |
|---|---|---|
| Workspaces | The agent's `projects.json`, through `PATCH /api/projects/order` | Per agent. It is the same order as on the Workspaces screen. |
| Agent modes (built-in and custom) | The central server, through `PUT /api/session-mode-order` | Per account. |

- **Sync.** Every client shows the saved order, also in later sessions. A change reaches the other open clients live: `projects.changed` for workspaces, `session_mode_order.updated` for modes.
- **Cost.** One request per drop, never per drag step. Saves of one list run one at a time, in drop order. A drop that changes nothing sends nothing.
- **Fixed rows.** "Custom path…", "Create new workspace…" and "Add custom agent…" stay at the bottom.
- **New items.** A custom agent created after the last reorder goes below the ordered ones.
- **Failure.** If a save fails, the list goes back to the saved order and a "Reorder failed — reverted." message shows.

| Platform | How to reorder |
|---|---|
| Android | Drag the handle left of a card. The list scrolls near its edges. TalkBack offers "Move up" / "Move down" actions on each card. |
| iOS | Tap **Reorder**, drag the ≡ handles, then tap **Done**. |
| Web | Drag the ⠿ handle with a mouse, finger or pen. Or focus the handle and press ArrowUp / ArrowDown. |

The wire details are in [PROTOCOL.md](../PROTOCOL.md).

## Auto Scan Mode

Auto Scan watches an issue source for matching issues. It creates a git worktree for each issue and launches an AI agent session to work on it. The wire contract is in [PROTOCOL.md](../PROTOCOL.md) ("Delta 2026-11-18: Auto Scan sources and agents").

- **Issue source.** The wizard is four numbered sections: 1 Where to find issues, 2 Which issues, 3 AI agent, 4 Instructions and schedule. A "How Auto Scan works" callout and a Templates card sit above them.
- **GitHub.** The scan reads the open issues of the workspace's own GitHub repository. An issue matches when it has any trigger label (case-insensitive). Starting work removes the trigger labels and adds an optional "label to add". The label to add must not be one of the trigger labels: the agent rejects such a filter with `422`, and the clients block Start. A closed issue counts as done, and its worktree is removed without `--force` once no session runs in it. The wizard says that each issue runs in its own git worktree, and that the worktree is removed when the issue is closed (GitHub) or reaches Done (Linear).
- **How issues are picked up.** The wizard shows tips: use a dedicated label such as `auto-scan`, avoid common labels, keep the label out of issue templates and workflows, and use one label per kind of work with a template for each. **Hide tips** / **Show tips** toggles them, and the choice is remembered per device.
- **Issue types.** A GitHub filter can also match issue types (Bug, Task, Feature and so on). The agent lists the types of the repository with the labels.
- **Templates.** The wizard saves the Auto Scan settings as named templates and applies them later. The agent stores them in `autoscan_templates.json` (up to 50, shared by all workspaces).
- **GitHub CLI.** The wizard shows the `gh` status. **Install GitHub CLI** and **Sign in to GitHub** open a setup terminal on top of the wizard. The agent runs the installer (brew, winget, apt-get, dnf, pacman or zypper) or `gh auth login`.
- **Linear.** The scan uses the workspace's Linear API key. The wizard has a **Save key** action and a Linear filter.
- **Filters.** Filters start empty, with no built-in defaults. The last choices are remembered per workspace on the agent (`auto_scan` in the workspace record).
- **AI agent.** The user picks the agent that runs each issue: Claude Code, Codex, Antigravity, OpenCode, GitHub Copilot, Cursor, Junie or Pi. Before the first claim the agent checks that the CLI is installed, and that Codex is signed in. With **Open sessions in** set to **Chat**, it also checks that a Claude Code chat can start (see the `claude.cmd` cases under [Chat Sessions](#chat-sessions)). If it cannot, the start is refused with the reason, and a running scan ends its cycle without taking the issue.
- **Time between scans.** Step 4 sets the scan interval, from 1 minute to 24 hours (default 5 minutes). It is saved per workspace and in templates.
- **Open sessions in.** **Chat** (the default) or **Terminal**. Chat opens each issue's session in the chat view, with the issue as the first message. It is offered for agents listed in `capabilities.chat`.
- **Terminal size.** An Auto Scan terminal session starts at the size your app last set on any terminal session (the agent remembers it across restarts), or 120 columns by 24 rows when none is saved. Change the default with `AUTO_SCAN_TERMINAL_ROWS` and `AUTO_SCAN_TERMINAL_COLS` in the agent's `.env`. The app still sets the size when you open the session.
- **Worktree trust.** Auto Scan trusts each worktree it creates, so agents do not ask to trust the folder. Chat sessions skip the question. Before a terminal or chat session starts, the scan writes the agent's own trust record: Claude Code (`~/.claude.json`), Codex (`config.toml`, for that worktree only), Antigravity (`settings.json`), Copilot (`config.json`), Cursor (marker file) and Pi (`trust.json`). Mobaide cannot write Junie's records, which are keychain-signed, but Junie trusts a worktree whose main checkout it trusts. A non-git workspace gets no record, and a chat there still asks.
- **Initial prompt.** The first prompt is the instruction plus the issue title, URL and description.
- **Remembered choices.** The wizard remembers the last-used launch options on-device, in a bucket separate from the Claude Code sheet.
- **Permissions.** Claude Code has its own options, with Skip permissions as a live toggle (default ON). Codex reasoning effort offers **Agent default**. Codex also offers **Auto review** (when the PC agent advertises it): a Codex reviewer approves safe requests, so the scan keeps the workspace sandbox, but a denial can still stop it for a person. Each agent shows the same options as its normal New session screen, without the worktree checkbox, because every issue gets a worktree and the session starts at once. The options are remembered per workspace on the agent (`auto_scan.<kind>_options`). Where the permission option is switched OFF, the scan pauses at permission prompts and raises the normal attention notification.
- **Code Mode.** The Auto Scan wizard shows the **Code Mode** toggle for Claude Code, OpenCode and Pi, with the same defaults as a new session. It is saved per workspace and in templates (`code_mode` in `claude_options`, `opencode_options` and `pi_options`). For Claude Code it sits under Advanced and works like the new-session wizard: with **Chat** in **Open sessions in** it shows only when the agent's Claude chat honours Code Mode, and a chat scan on an older agent starts without it. A start with Code Mode on and a Claude Code or Pi that is too old fails with the version message before any issue is claimed.
- **Card and detail.** In the New session list, the Auto Scan mode has a radar icon and the Terminal mode a terminal icon. A running scan's card and detail screen show "Source · Agent", plus "· Chat" when its sessions open in the chat view. The detail screen counts down to the next scan, and a failed scan cycle also sets the new time. After Stop, or when the scan is no longer running on the PC, the detail screen shows "Stopped" and hides the countdown, **Run now** and **Stop**. If the same workspace is scanned again from another place while the detail screen is open, the screen starts over on the new run: it clears the log, phases and issues, and shows the new run live.
- **Older agents.** An agent without `capabilities.autoscan` keeps the Linear and Claude panel, with an "Update Mobaide on your PC" note. The workspace form shows the Auto Scan filter section only for those agents.

## Reconnection

A per-session replay buffer ensures seamless reconnect after network drops. There are two buffers, deliberately:

| Buffer | Size | Used by |
|---|---|---|
| Rolling ring, `RING_MAX_BYTES` (`core/session.py`) | 4 MiB | The realtime WS path, which replays byte-exactly |
| Deque of read *chunks*, `scrollback_size` | 10,000 entries, at most `ring_buffer_bytes` (4 MiB) | The REST `/scrollback` endpoint |

So "10K lines" is not the reconnect guarantee.

## Secure Access

Going through the relay, every hop is authenticated over WSS:

| Hop | Credential |
|---|---|
| Android app → central server | A JWT |
| Agent → central server | Its own opaque per-agent bearer token, verified by SHA-256 hash comparison, not as a JWT |

On top of that, a device that is enrolled with a computer uses the end-to-end **secure channel** for all its traffic to that computer (PROTOCOL.md, "proto-v8"). The relay moves those bytes, but it cannot read or change them. Other traffic is transport security per hop only: the relay terminates TLS and forwards plaintext frames through its in-memory routing. It never persists them; see `central_server/legal/privacy.md` §3.4. A computer in compatible mode (the default) serves both kinds; one in strict mode refuses every plaintext path (see "Device Management"). Dev-server previews always pass the relay in plaintext; in strict mode they are off until the user allows them (see "Dev-server Preview").

No client exposes a direct connection to the agent: the relay is the only path a client can take.

## Cross-Platform

| Part | Platforms | Notes |
|---|---|---|
| Agent | Windows, macOS, Linux | Runs via a PTY abstraction (pywinpty / stdlib pty) |
| Android app | Android | Native, Kotlin, Jetpack Compose |
| iOS app | iOS 17+, iPhone only | Native, SwiftUI. Its wire layer is contract-locked to Android's by CI, see [docs/ios-client.md](ios-client.md) |
| Web client | Browser, at `app.mobaide.com` | See [docs/web-client.md](web-client.md) |

## Keep the Computer Awake

An opt-in setting per agent stops the agent's computer from going to sleep while it is idle, so its sessions stay reachable from a phone. It is mostly useful on a laptop. The default is off.

- **Where.** Android and iOS: **My Agents → ⋯ → Settings** on the agent (the Android menu icon is ⋮). If that agent is not the connected one, the app connects to it first. Web: **Agents → Settings** on an online agent.
- **Storage.** The agent stores the choice in `agent_settings.json` in its state folder, so every client of the agent sees one setting. A change on one device shows on the others at once (`agent_settings.changed`).
- **No restart.** The agent applies a change before it answers. After an agent restart (for example, an update), it applies the stored choice again as its first step. During an update restart, the old process keeps the computer awake until the new process holds its own lock: for 2 minutes on macOS and Linux, and for one full sleep timeout on Windows. On Linux this needs a signed-in user.
- **Limits.** The screen can still turn off, except on a Windows laptop with Modern Standby on battery (see below). The hint of the setting says "on most computers"; on such a laptop the agent's own note says that the screen stays on. Closing a laptop lid still puts it to sleep on every OS.
- **Windows laptops with Modern Standby.** On battery, Windows ends the normal power request 5 minutes after the sleep timeout. Only a request that keeps the screen on stops this. So while such a laptop runs on battery, the agent also keeps the screen on, and the screen does not lock by itself. On mains power the screen turns off as usual. The agent checks the power source every 30 seconds. The clients show a note about this under the checkbox.
- **Per OS.**

  | OS | How | Check it |
  |---|---|---|
  | macOS | IOKit `PreventUserIdleSystemSleep` assertion | `pmset -g assertions` |
  | Windows | `PowerRequestSystemRequired` power request, plus `PowerRequestDisplayRequired` on battery on a Modern Standby laptop | `powercfg /requests` (as admin) |
  | Linux | `systemd-inhibit` (`sleep`, else `idle`), plus `gnome-session-inhibit --inhibit suspend` on the user's session bus | `systemd-inhibit --list` |

  The OS releases each lock when the agent process ends, also after a crash.
- **Linux details.** The agent runs as a system service. Before anyone signs in to the desktop, polkit gives it only logind's `idle` lock. The automatic suspend of GNOME and KDE ignores that lock, and KDE reads it as "keep the screen on". After a desktop sign-in, polkit usually allows logind's `sleep` lock, which blocks suspend on every desktop. So within a minute of a sign-in the agent swaps `idle` for `sleep`, and the screen can lock again. On GNOME it also takes a GNOME session lock. It tries a missing lock again every minute. After a log-out and a new sign-in, it takes the GNOME lock again in the new session within a minute. With nobody signed in since boot, the login screen can still suspend the computer.
- **Status.** When the agent cannot keep the computer awake, the clients show why under the checkbox. When the agent has a note on how it keeps the computer awake (the Windows screen case above), they show it there as plain text. An agent inside WSL reports `unsupported`: Windows decides when that computer sleeps, so turn the setting on for an agent installed on Windows itself.
- **Older agents.** An agent without `capabilities.agent_settings.keep_awake` shows "runs a Mobaide agent without this setting".

## Interrupted Chats

An opt-in setting per agent, on the same screen as **Keep awake**: **Continue interrupted chats after a restart**. The default is off, because a continue uses tokens and a command that was cut may run again.

- When it is on, a chat whose turn a restart cut asks its AI agent to continue, once. Its queued messages follow.
- It does nothing when the computer or the agent was away for an hour or more, when the chat waited for your approval or answer, or when the agent restarts again before the chat finished a turn. The chat then waits for you, as with the setting off.
- An agent that is too old, or that runs with `RESTORE_CHAT_SESSIONS=false`, does not show the setting.

## Dev-server Preview

A private preview of a dev server that runs on the user's computer (for example Vite or Next.js on `http://localhost:5173`), for a browser tab on the phone or in the web client. The page travels through the Mobaide relay, so no tunnel or network setup is needed. Wire details are in [PROTOCOL.md](../PROTOCOL.md), "Dev-server preview".

- **Where.** **Preview…** in the ⋯ menu of a chat session or a terminal session, on Android, iOS and web. The entry shows only when the relay offers previews (`capabilities.preview` of its `GET /api/version`). The terminal ⋯ menu also shows for a session without a folder when Preview is its only entry.
- **The sheet** (a bottom sheet on Android and iOS, a dialog on web). **Detected in this session** lists the ports that the session's processes listen on. **Open previews** lists every open preview of the computer, each with **Open** and **Stop**. **Another port…** takes a port from 1024 to 65535 and checks it before any call. A fixed note says that preview pages pass the relay without end-to-end encryption. The port list is read again every 5 seconds while the sheet is open; the open previews follow `previews.changed`.
- **States.** An agent without `capabilities.preview`: "Update Mobaide on the computer to use previews." Strict mode without the user's consent (the agent's `reason`, never the agent list): the sheet says that the computer accepts only encrypted connections and that preview pages are not end-to-end encrypted. The phones add a button to the agent settings; the web client names an enrolled phone and `mobaide-agent previews allow`. An agent that cannot take the consent (no `capabilities.agent_settings.previews_strict`): "Previews are off while “Encrypted devices only” is on for this computer." The switch off: "Previews are turned off for this computer.", with a button to the agent settings. An agent that says the relay has no previews: "This server does not offer previews."
- **Open.** **Open** makes the grant (or reuses the open one for that port), asks the relay for a one-time launch link, and opens it outside the app: a Custom Tab on Android, an `SFSafariViewController` on iOS, a new browser tab on web. The web client opens the tab inside the click (so popup blockers allow it), cuts `window.opener`, and loads the link when it comes; it closes the tab when the call fails. A preview never shows inside the app or inside the web client. The launch link is never stored or logged.
- **Links in chat output.** A link to `http://localhost:<port>`, `http://127.0.0.1:<port>`, `http://[::1]:<port>` or `http://0.0.0.0:<port>` (port 1024-65535) asks **Open preview** or **Open link**. **Open preview** opens the preview at the link's path and query. Without the relay or agent capability, or while the agent's last `reason` is `strict_mode`, links open as before. iOS does not turn a bare `http://[::1]:<port>` into a link; a Markdown link to it works.
- **Errors.** Each refusal of the agent and the relay has one short text, for example "Nothing listens on port 5173." An unknown code shows the server's own message. A **Stop** that fails says "Couldn’t stop the preview of port 5173. Try again."; a **Stop** of a preview that closed meanwhile is not an error.
- **A device that is not encrypted.** When the computer has an enrolled device and this one is not enrolled, **Open** and **Stop** are refused (`secure_channel_required`). The clients then show "Secure this device first", the reason, and **Secure this computer**: the pairing steps on Android (over the sheet), the steps on the agents list on iOS, and the encryption steps with **Approve from another device** on web. On Android and web, the notice changes to "This device is encrypted now. Open the preview again." after the enrolment. In the agent settings, the same refusal of **Allow previews** or **Stop** points to **Secure this computer** on that screen.

- **Grants.** The user allows one port at a time. The agent refuses its own port, ports below 1024 and ports where nothing listens, and connects only to `127.0.0.1` or `::1`. A dev server that listens on `::1` only works. When two programs hold the same port on the two addresses (for example Vite on Windows and Vite in WSL2), the preview opens the one that runs in the session. At most 8 previews are open on one computer.
- **Expiry.** A preview closes after 2 hours without traffic and 24 hours after it opened. An agent restart closes every preview. The end of the session does not: a dev server can outlive its session.
- **Limits.** A launch link works once, within 60 s, and opens a page that names the computer and the port, with an **Open preview** button. The browser then keeps access for 24 h. Each account can move 2 GiB a UTC day through previews, and 512 MiB while it is younger than 7 days or its e-mail is not verified (relay settings). A request can carry 10 MiB and a response 50 MiB.
- **Port hints.** For a session, the agent lists the ports that the session's processes listen on, so the user does not have to type the port.
- **Previews in the agent settings.** The **Previews** section of the agent settings of each client (shown only when the agent has `capabilities.agent_settings.previews`) has the **Allow previews** setting and the open previews of the computer. Each row names the port, the session that opened it (or "Session closed") and when it opened, and has **Stop**. So a user can stop a preview after its session closed, without a new session.
- **Allow previews.** An agent setting, on by default. Turning it off closes every preview. The CLI equivalent is `mobaide-agent previews [allow|refuse]`.
- **Previews in strict mode.** Off until the user allows them there, because preview pages pass the relay without end-to-end encryption. The computer keeps this choice apart from the choice of compatible mode. So turning strict mode on stops previews, unless the user allowed them in strict mode before. While they are allowed, the text of the strict-mode switch names the exception. On a phone, the same **Allow previews** switch asks first: "Preview pages are not end-to-end encrypted. While a preview is open, the Mobaide server can read its pages and send requests to its port. Your sessions stay end-to-end encrypted." The CLI shows the same text and asks. A browser cannot allow previews on a strict computer (403 `browsers_cannot_weaken`): its switch is disabled, with the two ways to do it. A browser can turn them off, and an enrolled browser can open previews after the consent.
- **Who can open one.** While a device is enrolled with the computer, previews open and close only from an enrolled device (or from the computer itself), never by a plaintext request of the relay. An enrolled client sends these calls on the secure request channel by itself; the launch call is the relay's own route and carries no page content.
- **What the dev server sees.** The agent sends each request as if the browser were at `http://localhost:<port>`, so the host checks of Vite, Next.js and similar servers pass, and hot reload works over the same path.
- **Known limits.** A dev server with HTTPS, or with its own HMR client port (Vite `server.hmr.clientPort`). Absolute `http://localhost:…` URLs inside response bodies. OAuth callbacks to `localhost`. A dev server inside WSL2 that the Windows process tree does not show: its port is not listed as a hint, but the user can still enter it.

## Git Management

An in-app screen, reachable from Edit Workspace on git-backed workspaces and from a session's ⋯ → Git → Branches…

- **Browse.** Local branches, worktrees and remote-tracking branches appear as an alphabetized folder tree, with each tip commit's subject and date.
- **Delete.** Multi-select and batch delete, with undo and force-delete confirmation. One force confirmation removes both the worktree and its unmerged branch. With `capabilities.git.delete_jobs`, a batch runs as a background job that the client polls every second ("Deleting N item(s)…", then "Deleting… c of t done"). The client allows one batch at a time per screen. It reloads the list after every batch, because a reconnect can drop the agent's `git.changed`. It also stops waiting on a 404, or after 2 minutes without a successful poll, and then reloads the list. Deleting on the remote too needs a confirmation and `capabilities.git.delete_remote`.
- **Remove worktree.** This drops only the worktree and keeps the branch.
- **Create and check out.** A New branch sheet (name, start point, optional check out), and a confirmed Check out of a local or remote branch.

Check out is refused while a session or auto-scan works there, while a fetch/pull/push job owns the repository, mid-merge/rebase, or when local changes would be overwritten.

The API is `GET …/git/items?remote=true` and `POST /api/projects/{name}/git/branches|checkout`. See [PROTOCOL.md](../PROTOCOL.md).

## In-session Git Changes

All three clients open these from a session's ⋯ → Git menu. Everything lives under one session-scoped agent prefix and works on Windows, Linux and macOS. The routes, refusals and capability keys are in [PROTOCOL.md](../PROTOCOL.md).

| Group | What you can do | Capability keys |
|---|---|---|
| Status and diff | See branch, ahead/behind, Conflicts / Staged / Changes / Untracked lists, and per-file diffs | `capabilities.git.changes` |
| Stage and commit | Stage, unstage and discard per row, per section or by multi-select. Commit with Summary + Description, Amend and Skip hooks | `capabilities.git.{stage,discard,commit}` |
| Network jobs | Fetch, pull and push in the background, with a progress bar and Cancel | `capabilities.git.{fetch,pull,push}` |
| Rebase | Rebase onto a picked ref, then Continue / Skip… / Abort… from a banner | `capabilities.git.rebase`, `capabilities.git.resolve` |
| Conflict resolver | Resolve one conflicted file at a time, take a whole side, save a draft, or restore the conflict | `capabilities.git.conflicts` |

**Good to know.**

- The git runner is hardened: timeouts, byte caps, a scrubbed environment, and no repo-controlled diff drivers.
- The web client shows Changes in a slide-over beside the live terminal, and polls every 10 s only while the tab is visible and focused.
- Jobs never prompt for credentials on the host. A credential helper or `ssh-agent` there is the only source.
- A second job or a staging write on a busy repository is refused with `job_running`.
- After a rejected push or pull, clients offer confirmed follow-ups: Pull with rebase / merge, and Force push (with lease).
- *Mark resolved* is refused while a file still holds `<<<<<<<`/`>>>>>>>` markers.
- The resolver names the two sides by label and role, never "ours"/"theirs".

## Prompt Templates

Save frequently used inputs as named templates, with optional favorites.

- An in-terminal picker bottom-sheet (recents / favorites / all sections, with search) inserts a template into the input bar. On Android and iOS, chat and terminal composers insert it at the cursor (replacing a selection, keeping the rest of the draft). iOS 17 inserts at the end.
- A save-as-template dialog captures the current input.
- Templates are stored server-side per user and sync across sessions via `template.created/updated/deleted` push events on the user-events WebSocket.

## 1-hour Prompt Cache

Every spawned Claude session runs with `ENABLE_PROMPT_CACHING_1H=1` preset, so the 1-hour prompt-cache TTL ([claude-code ≥ v2.1.108](https://github.com/anthropics/claude-code/releases/tag/v2.1.108)) is always on. That means lower cost and lower latency on long sessions.

## Account Self-Deletion

Users can delete their account from the app's Settings → Danger zone (re-auth required), or from the web client's Account screen at `app.mobaide.com`.

- A 14-day soft-delete grace window allows cancellation via the in-app banner, the web client's grace banner, or the one-click email link.
- After the window, the sweeper permanently purges data.
- The public URL `mobaide.com/portal/delete-account-info` is registered with Google Play Console Data Safety.

See [docs/account-deletion-workflow.md](account-deletion-workflow.md) for the full flow.

## Device Management

Android Settings → "Your devices" lists every paired installation (name, last-seen timestamp) and identifies the current device.

Users can revoke any device with a confirmation dialog. Revocation cuts the device off at once: its access tokens stop working, all its refresh tokens across agents are revoked, and its live connections are closed. On the secure channel, the client also sends a remove order to each computer that it uses with encryption, and shows a result for each computer. A computer that could be encrypted, but that this device has no key for, shows as "Not removed" with the two ways to remove the device there. The title says "Removed from your computers" only when each computer removed it.

The central server exposes `GET /api/devices` and `DELETE /api/devices/{device_id}`.

On the secure channel (PROTOCOL.md, "Secure channel device management"), each computer also has its own device list:

- **Per-computer list.** Each computer's settings list the devices it trusts, with who approved each one. You can remove a device there. The list reloads at once when it changes (`secure_devices.changed`). While the computer is not in strict mode, the remove question says that the computer still accepts connections that are not encrypted, and how to block the device fully.
- **Allow browsers.** A switch per computer. When it is off, the computer refuses the encrypted connections of web clients and closes the ones that are open. While the computer is not in strict mode, the hint says that strict mode is also needed to keep every browser out. The CLI equivalent is `mobaide-agent devices browsers [allow|refuse]`; `mobaide-agent devices` shows an "approved by" column.
- **Strict mode.** A switch per computer, off by default. The CLI equivalent is `mobaide-agent mode [strict|compatible]`. A strict computer refuses every plaintext request of the relay, relay-inserted commands and devices that are not enrolled. The one exception that the user can allow is dev-server previews (see "Dev-server Preview"). Turning it on warns and lists the account devices that are not enrolled. While browsers are allowed, the same question offers to refuse them too (on by default), in the same order. The CLI asks `[Y/n]`, and `--keep-browsers` keeps browsers allowed. A browser cannot turn it off (403 `browsers_cannot_weaken`). A phone asks before it turns it off. In a browser, the confirm button reads "Turn on and disconnect this browser" while browsers are refused too, and with no phone on the list that choice starts off with a warning. The session list, terminal and chat screens show "accepts only encrypted devices" with the ways in. The relay keeps the mode (`agents.strict_mode`) and returns it as `strict_mode` in `GET /api/agents` and in `agent.status_changed`. A device with no key for that computer shows the same text at once and opens no plaintext connection; a device with a key ignores the hint.
- **Approve a new device.** A phone that already works with a computer approves a new device. The new device shows an approval code (`MOBAE`) as a QR and as text. On the phone, scan it (Android, iOS) or paste it. For each computer that reads approval tickets, the phone gives the new device a ticket. The new device brings the ticket when it connects, so the phone need not stay open while the computer is offline. The new device shows "Approved by <name>. Connecting…" or "Approved by <name>. Waiting for this computer to come online.", and its result screen says "Approval received." while it only holds tickets. If the agent is too old, it shows "Update Mobaide on this computer." If the agent refuses the ticket, the device shows the reason in plain words and keeps it over a restart. For any other computer, the phone sends an add order as before. The result names each computer: approved (on the phone, "Approved. The device connects when this computer is online."), waiting, not approved with the reason, or not included because the phone has no key for it. The title is "Approval not finished" when the computers took the device but the keys did not reach it. A ticket that did not reach the new device approved nothing, and its row says so. A browser cannot approve, and a refused-browser computer shows "browsers refused".
- **Encrypt this device prompt.** The first time a signed-in device sees a computer that it has no key for, and that can use the secure channel or is in strict mode, the home screens show one prompt naming those computers. The choices are "Approve from your phone", "Use a code from the computer" and "Not now". Each computer is asked once per account, also over a sign-out. After a pairing with a code, the result adds a line about the account's other devices: a phone says that each one needs an approval, and a browser names the code from `mobaide-agent devices add` (on Windows, as administrator).
- **Offline computers.** Add and remove orders for an offline computer wait in a queue on the device (200 entries, 30 days) and run when the computer is reachable. The queue is only on that device, so the texts say to keep Mobaide on it. A new device that waits for such an approval also offers the code from `mobaide-agent devices add` (on Windows, as administrator). The account Devices screen lists the waiting orders (what, which computer, since when) under "Waiting orders".
- **Sign-out.** A sign-out keeps the device key and the saved computer keys of the account on the device. After the next sign-in its computers are still encrypted, also when another account used the device in between. Only deleting the account on the device deletes them. To end the access of a device for good, remove it from the device list of each computer. When orders wait, the client asks before the sign-out: it names their count and says that they go out only after the next sign-in to this account on this device.
- **Old agents.** A computer whose agent cannot read device orders does not get them. The relay stores this as `supports_device_orders` and returns it in `GET /api/agents`. The phone refuses to send or queue an order and shows "Update Mobaide on this computer". The per-computer device list is not gated.
- **Account removal.** Removing a device from your account also sends remove orders to your computers. The result lists each computer.

## Session Notifications

The apps raise a notification whenever an agent session needs attention. This covers chat sessions and every terminal session kind. Tapping it opens the relevant session.

Alerts come from every paired computer, not only the selected one. Tapping an alert from another computer switches to that computer and opens the session. On Android and iOS, the connected computer alerts in full. Other computers alert with the reason-only text, as the APNs push does: the label is "A session", and a permission alert names only the kind of action. The account-wide event that brings these alerts passes the relay, so the apps never read a title or a workspace from it. Each Android alert shows the name of its computer. On iOS, other computers alert in the foreground as well as through APNs in the background. A permission alert from another computer keeps Allow and Deny. On the web, a computer whose session list the tab holds alerts in full; any other computer alerts with the reason-only text. Switching computers keeps other computers' alerts and removes the previous computer's alerts. An alert from another computer goes away when its attention clears there: the user answered it on that computer or on another device, or the session was removed. On iOS this happens only while the app is open, because a push alert cannot be taken back. Sign-out removes all alerts. Android keeps the background alert service running while you are signed in with no computer selected, if at least one computer is paired.

On Android and iOS, a chat permission alert has **Allow** and **Deny** buttons when one plain tool request is open. A form, the folder trust, a plan approval or a second open request gets no buttons. The buttons answer in the background. Allow needs an unlocked phone. Deny also works on the lock screen, and a paired Apple Watch shows the iOS buttons. The local alert names the kind of action and shows the request title. APNs pushes name only the kind of action, never the title. The buttons answer the computer that raised the alert, also when another computer is selected: the app gets a token for that computer and keeps it in memory only. A computer removed from the account since the alert gets "This computer is no longer paired". If an answer fails, the alert becomes "Could not answer" with the reason. The web alert shows the title but has no buttons, because a browser cannot add them.

| Reason | When |
|---|---|
| `awaiting_permission` | A permission prompt is waiting |
| `awaiting_os_permission` | An OS file-access prompt is blocking on the Mac: "Action needed on your Mac" |
| `turn_finished` | The agent finished its turn |
| `turn_failed` | The turn ended in an error: "Turn failed", chip "Failed" |
| `ended` | The session ended |

- **Source.** One source per session, so nothing alerts twice.
  - Claude and Auto Scan terminal sessions: Claude Code hooks post to the agent's local `POST /internal/hook` endpoint.
  - Claude chat sessions: the same Claude Code hooks, passed through the chat adapter.
    - "Ready" comes 2 s after the turn ends, and only when no background work is left (a workflow, a sub-agent, a shell).
    - A turn that Claude starts by itself (after a background task ends) shows as running in the chat. You can stop it, and **Send now** puts a queued message into it.
    - Without hooks (an old CLI, a policy that blocks them), the turn result raises the reason, as for the other chat sessions.
  - OpenCode, GitHub Copilot and Antigravity chat sessions: the turn result raises the reason, and a turn the agent starts by itself after a background task ends raises `turn_finished` at its own end. In OpenCode, `turn_finished` waits until no background subagent runs: the parent wakes when they end, and that turn alerts. Stopping such a turn raises nothing.
  - Other chat sessions: the agent raises the reason from the turn result. An RPC error on your own prompt gives `turn_failed`.
  - Codex, Antigravity, OpenCode, GitHub Copilot, Pi, Terminal and custom terminal sessions: the CLI writes OSC 7501 program-status reports. The agent maps them to reasons after a 1.5 s quiet window, and one session alerts at most every 5 s.
  - Cursor terminal sessions raise no "your turn" alert and show no activity state, because Cursor's terminal UI does not report its state. Cursor chat sessions raise the alerts.
  - Junie terminal sessions: Junie CLI command hooks run a small script that posts to the same `POST /internal/hook` endpoint, through the same attention gate as Claude.
    - The agent passes a per-session hook file with `--config-location`. Junie adds it to your own `~/.junie/config.json`, so your hooks and MCP servers still load. The file holds no token; the script reads it from the session's environment.
    - Every hook is `async`, so Junie never waits for it and still shows its own approval dialog. A sync `PermissionRequest` hook that exits 0 would approve the action with no dialog.
    - A question form from Junie (its `AskUserQuestion` tool) raises `awaiting_permission`. A turn that ends on an LLM or API error (`StopFailure`) raises `turn_failed`. Esc that interrupts a turn sets the activity to `idle` with no alert, from the `CancelAgentEvent` line in Junie's session `events.jsonl`.
    - No `SessionEnd` hook: Junie fires it on `/restart` too, and then relaunches in the same terminal with the same hook file. The agent deletes the file when the session goes.
    - A Junie whose `--help` does not list `--config-location` starts with no hooks, and so does every Junie session on Windows. A negative answer is checked again after 5 minutes, because a Junie update does not change the `junie` path. Junie chat sessions raise the alerts from the turn result.
    - A session with hooks runs with `JUNIE_PROGRAM_STATUS=off`, so Junie sends no OSC 7501 report and nothing alerts twice.
    - A session with no hooks (Windows, no `--config-location`, a failed hook file write) takes its alerts and its Working state from OSC 7501 reports, as Codex does. The agent sets `JUNIE_PROGRAM_STATUS=on` unless you set it. Junie 26.11.2 and later write the reports; an older Junie writes none, so such a session has no alert. Junie reports a turn stopped with Esc as finished, so a finish within 30 s of an Esc or Ctrl+C sent from the app raises no alert (Junie on Windows reports the stop 8-15 s late). An Esc typed on the PC still alerts.
  - OpenCode 2 reports only `idle`, `working` and `blocked`. A `working` to `idle` change is the turn end (`turn_finished` after the quiet window), unless client input arrived within 2 s before it (an interrupt). `blocked` alerts (`awaiting_permission`) only after it stands 0.5 s, because with `--auto` OpenCode reports `blocked` for about 10 ms per request. OpenCode raises no `turn_failed`. OpenCode 1.x reports nothing, so it has no terminal alerts.
  - `awaiting_os_permission` comes from the agent's own startup-stall watchdog.
- **Process exit.** When the CLI process of a terminal session with no hooks (Codex, Antigravity and the other OSC 7501 kinds, not a plain Terminal) exits by itself, the session raises `ended` with `exit_reason` `process_exited`. Stopping the session yourself raises nothing.
- **Notification label.** With no title and no workspace, the label names the session kind, for example "Codex session". The relay builds push text from the reason only, with the label "A session". It never logs the title or the workspace. The agent sends the relay only a wake notice (`session_id`, `reason`, `request_id`, `request_tool_kind`). The clients read the full alert text from the agent's session row over the secure channel. In compatible mode the wake notice also carries the old plaintext copy, for apps from before this step.
- **Known limits.** Claude terminal sessions do not raise `turn_failed`. Older clients show nothing for `turn_failed`. Junie terminal sessions on Windows have no hooks and use OSC 7501, which passes through ConPTY (checked with Junie 26.11.3); other CLIs are unverified there. Junie labels its hooks Early Access.
- **Shared Codex thread.** A Codex chat and a Codex terminal session in the same folder can see the same turn. They alert once within 6 s.
- **One alert per stop.** An attention gate on the agent holds back `Stop` while background tasks are still running, so you get one alert rather than one per subagent.
- **Android.** A foreground service holds the events socket. No FCM or external push service is required.
- **iOS.** The central server sends APNs pushes to every registered device that has no live events WebSocket of its own (see [docs/ios-client.md](ios-client.md)).

## Help & Support

An in-app screen, reachable from the Login screen and from Settings, even when signed out. It offers "Ask the community" (the project's public GitHub Discussions) and "Email support" (a prefilled `mailto:` with app version, device model, anonymous device id, and the signed-in email when available).

On Android, the destinations are the build-time values `SUPPORT_GITHUB_URL` and `SUPPORT_EMAIL`.
