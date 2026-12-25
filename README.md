<h1 align="center">Mobaide</h1>

<p align="center">
  <a href="https://mobaide.com">
    <img src="central_server/static/site/img/og.png" width="760" alt="Mobaide: run AI coding agents on your computer, from your phone. Claude Code, Codex CLI, Antigravity CLI, OpenCode, GitHub Copilot, Cursor, Junie, Pi, plus any agent.">
  </a>
</p>

<p align="center">
  Start, watch and steer <b>Claude Code</b>, <b>Codex CLI</b>, <b>Antigravity CLI</b>, <b>OpenCode</b>, <b>GitHub Copilot CLI</b>, <b>Cursor CLI</b>, <b>Junie CLI</b>, <b>Pi</b> or your own agents<br>
  on your Windows, macOS or Linux computer, from your phone or browser.<br>
  Free. No public IP, port forwarding, VPN or SSH.
</p>

<p align="center">
  <a href="https://play.google.com/store/apps/details?id=com.mobaide.app"><img src="central_server/static/site/img/google-play-badge.png" width="194" align="middle" alt="Get it on Google Play"></a>
  &nbsp;
  <a href="https://apps.apple.com/app/id6797191741"><img src="central_server/static/site/img/app-store-badge.svg" height="50" align="middle" alt="Download on the App Store"></a>
</p>

<p align="center">
  <a href="https://mobaide.com"><b>Website</b></a> &nbsp;·&nbsp;
  <a href="https://app.mobaide.com"><b>Open the web app</b></a> &nbsp;·&nbsp;
  <a href="https://mobaide.com/voice-input"><b>Voice input</b></a> &nbsp;·&nbsp;
  <a href="https://mobaide.com/auto-scan"><b>Auto Scan</b></a> &nbsp;·&nbsp;
  <a href="https://mobaide.com/localhost-preview"><b>Localhost preview</b></a> &nbsp;·&nbsp;
  <a href="https://mobaide.com/#faq"><b>FAQ</b></a> &nbsp;·&nbsp;
  <a href="https://github.com/syrax90/mobaide-community/discussions"><b>Community</b></a>
</p>

## Quick start

1. Install the agent on your computer:

   ```bash
   curl -fsSL https://get.mobaide.com/install.sh | bash   # macOS / Linux
   ```

   ```powershell
   irm https://get.mobaide.com/install.ps1 | iex          # Windows (PowerShell)
   ```

2. Scan the QR code it prints with the [Android](https://play.google.com/store/apps/details?id=com.mobaide.app) or [iPhone](https://apps.apple.com/app/id6797191741) app, or open the printed link in a browser.
3. Pick a workspace and start Claude Code, Codex or any other agent from your phone.

Requirements and details: [Get started](#get-started).

<p align="center"><sub>
  See it run on the web, Android and iPhone:
  <a href="https://mobaide.com/agents/claude-code">Claude Code</a> ·
  <a href="https://mobaide.com/agents/codex">Codex CLI</a> ·
  <a href="https://mobaide.com/agents/antigravity">Antigravity CLI</a> ·
  <a href="https://mobaide.com/agents/opencode">OpenCode</a> ·
  <a href="https://mobaide.com/agents/github-copilot">GitHub Copilot CLI</a> ·
  <a href="https://mobaide.com/agents/cursor">Cursor CLI</a> ·
  <a href="https://mobaide.com/agents/junie">Junie CLI</a> ·
  <a href="https://mobaide.com/agents/pi">Pi</a>
</sub></p>

<table align="center">
  <tr>
    <td align="center"><img src="central_server/static/site/img/shot-android-chat.webp" width="165" alt="An Antigravity CLI chat: a Markdown answer with a table, mode, model and effort chips, and the command field."></td>
    <td align="center"><img src="central_server/static/site/img/shot-android-sessions.webp" width="165" alt="The sessions panel: two computers with their workspaces, and sessions marked Working, Needs permission and Ready."></td>
    <td align="center"><img src="central_server/static/site/img/shot-android-modes.webp" width="165" alt="The mode picker: Claude Code, Codex, Antigravity, OpenCode, GitHub Copilot, Cursor, Junie, Pi, Auto Scan, Terminal and a custom agent."></td>
    <td align="center"><img src="central_server/static/site/img/shot-android-git-diff.webp" width="165" alt="A file diff with line numbers and a Changes / Full file switch."></td>
  </tr>
  <tr>
    <td align="center"><sub>A live session, driven from the phone</sub></td>
    <td align="center"><sub>Several sessions at once</sub></td>
    <td align="center"><sub>Built-in agents, or your own</sub></td>
    <td align="center"><sub>Read every diff before you commit</sub></td>
  </tr>
</table>

## Features

- **A chat view built for the phone.** Claude Code, Codex, Antigravity, OpenCode, GitHub Copilot, Cursor, Junie and Pi sessions open as a native chat: Markdown answers, one card per tool call with its diff, approval buttons, questions, plan progress, mode and model chips. It runs over the [Agent Client Protocol](https://agentclientprotocol.com), and it can continue a Claude Code, Codex, Antigravity, OpenCode, GitHub Copilot, Junie or Pi session you started in a terminal on your computer, or an earlier Cursor chat session. Codex chats stay in sync with a session open in a terminal.
- **A real terminal, not a log tail.** Full two-way PTY, so TUIs behave: arrow keys, Ctrl-C, plan mode, approval prompts. A rolling buffer of recent output replays after a dropped connection. Claude Code, Codex, Antigravity, OpenCode, GitHub Copilot, Cursor, Junie and Pi sessions offer it as Terminal under Open sessions in; raw shells and custom agents always use it.
- **Your agents, your options.** Launch Claude Code, Codex CLI or Antigravity CLI with their own model, effort, sandbox and approval settings, OpenCode or Pi with the model you pick inside the session, GitHub Copilot CLI with its allow-all choice and Copilot Fusion tier, Cursor CLI with its run-everything choice, or Junie CLI in Plan or Brave mode. Open a raw shell, or define an agent from any command your shell can run.
- **Several sessions at once.** Keep a Claude Code run, a Codex review and a shell side by side, each with its own state.
- **[Voice input](#voice-input).** Dictate prompts instead of thumb-typing them. Mobaide Cloud transcribes at once in 28 languages, or your own computer does it privately in 25. Opt-in, and the audio is never stored.
- **Git from your phone.** Read diffs, stage, commit, fetch, pull, push, rebase, resolve conflicts and manage branches. Git runs on your machine, with the credentials it already has.
- **Optional Git worktrees.** Start any session in its own worktree so parallel runs do not collide. Opt-in per launch, Git workspaces only.
- **[Auto Scan](https://mobaide.com/auto-scan).** Label a GitHub issue, and the AI agent you pick starts on it in a new worktree of its own. It works with [Linear](https://linear.app) issues too.
- **[Localhost preview](https://mobaide.com/localhost-preview).** Tap the `localhost` link of a dev server in the chat, and the page opens on your phone, with hot reload, on any network. It opens for your account only.
- **Notifications.** Get an alert when a session needs your approval, finishes a turn or ends. A Cursor session sends the first two from the chat view only.
- **Prompt templates and shortcuts.** Save prompts and reuse them in any session. Build custom key chords as buttons on the mobile control bar. Both sync across your devices.
- **Set up once.** The agent installs as an OS service, restarts itself if it dies, and updates itself from signed releases.

See the [feature reference](docs/features.md) for the details.

## Voice input

Say your prompt instead of thumb-typing it. Mobaide Cloud or your own computer turns the speech into text, and the text waits in the command field until you send it. Voice input works in the Android and iOS apps and in the browser, for every session kind.

<table align="center">
  <tr>
    <td align="center"><img src="central_server/static/site/img/shot-android-voice.webp" width="150" alt="Mobaide for Android recording a dictation: a cancel button, the elapsed time, a level meter and a stop button under the command field."></td>
    <td align="center"><img src="central_server/static/site/img/shot-web-voice.webp" width="563" alt="The Mobaide web app recording a dictation: a Recording dialog with the elapsed time, a level meter, Cancel and Stop."></td>
  </tr>
  <tr>
    <td align="center"><sub>Android</sub></td>
    <td align="center"><sub>Browser</sub></td>
  </tr>
</table>

- **Two ways to transcribe.** The first mic tap for a computer asks where your speech becomes text. You can switch at any time in that computer's voice input settings.
- **Mobaide Cloud (recommended).** Nothing to install. The recording goes over TLS to Mobaide's own speech service, which returns the text. It works in 28 languages and detects the language as you speak. The audio is not kept. The text is kept for up to 14 days to prevent abuse.
- **On your own computer.** The agent runs NVIDIA's open Parakeet speech model on your CPU. It needs no GPU, and nothing outside your computer hears the audio. The relay routes the audio in memory, and the relay and the agent never store or log the audio or the text. The model detects the language as you speak, in 25 languages. The download is about 0.7 GB, once. Transcription uses about 700 MB of memory, released after three idle minutes. You can remove it at any time.
- **Never sent on its own.** You read the transcript, edit it and send it yourself, so a misheard word cannot become a command.
- **Opt-in per computer.** Nothing is recorded or downloaded until you choose.

Read more on the [voice input page](https://mobaide.com/voice-input): [how it works](https://mobaide.com/voice-input#how), [setup](https://mobaide.com/voice-input#setup), [requirements](https://mobaide.com/voice-input#requirements), [languages](https://mobaide.com/voice-input#languages), [privacy](https://mobaide.com/voice-input#privacy) and [FAQ](https://mobaide.com/voice-input#faq).

## Get started

**You need** a computer with at least one agent CLI installed and signed in. Mobaide launches the CLIs you already have. It does not resell or proxy any model provider. The agent needs an x86-64 or ARM64 computer. On macOS, it needs macOS 11 or newer. The installers get Python for you when the computer has no suitable one.

**1. Install the agent** on the computer you want to reach.

```bash
# macOS / Linux
curl -fsSL https://get.mobaide.com/install.sh | bash
```

```powershell
# Windows (PowerShell)
irm https://get.mobaide.com/install.ps1 | iex
```

**2. Get a client and pair.** Install the [Android](https://play.google.com/store/apps/details?id=com.mobaide.app) (8.0+) or [iPhone](https://apps.apple.com/app/id6797191741) (iOS 17+) app, then scan the QR code the agent prints. In a browser, open the pairing link the agent prints and sign in at [app.mobaide.com](https://app.mobaide.com).

**3. Start a session.** Pick a workspace, pick what to run, and drive it from the chat view, or from the terminal view for shells and custom agents.

## How it works

The agent on your computer dials out to the relay, so it works behind any router, NAT or firewall, on mobile data or any Wi-Fi.

```text
  Phone or browser              Relay                  Your computer
┌──────────────────┐        ┌───────────┐        ┌──────────────────────┐
│  Android         │  WSS   │           │  WSS   │  Mobaide agent       │
│  iOS             ├───────►│ mobaide   │◄───────┤    │ PTY             │
│  Web             │        │   .com    │ dials  │    ▼                 │
│                  │        │           │  out   │  Claude Code, Codex, │
└──────────────────┘        └───────────┘        │  Antigravity,        │
                                                 │  OpenCode,           │
                                                 │  GitHub Copilot,     │
                                                 │  Cursor, Junie, Pi,  │
                                                 │  shell               │
                                                 └──────────────────────┘
```

**End-to-end encryption.** Pair a device with the QR code or the printed link, and all its traffic to your computer is end-to-end encrypted. The private keys stay on the device and on the computer. The relay moves the data, but it cannot read or change it. The channel uses the [Noise protocol](https://noiseprotocol.org) (`Noise_IK_25519_AESGCM_SHA256`), and [PROTOCOL.md](PROTOCOL.md) holds the full specification.

These parts are not end-to-end encrypted. TLS protects them, but the relay can read them:

- **Devices without a key:** a device that you paired with a typed code, or an app from before this feature. The app marks such a computer as "Not encrypted". Turn on **Encrypted devices only** for a computer to refuse these connections.
- **Alerts:** the relay gets the session title and the workspace name of an alert. With **Encrypted devices only** on, it gets neither.
- **Localhost preview** pages.
- **Mobaide Cloud** voice recordings. On-computer voice stays inside the encrypted channel.

In a browser, the encryption code itself comes from the Mobaide server. If you do not want to trust the server for that, use the Android or iPhone app.

**Your data.** Going through the relay, every hop is TLS-encrypted (WSS). Session traffic passes through the relay's in-memory routing and is never written to its database, logs or backups. The relay does store what must sync across your devices: your account, paired devices, prompt templates and saved shortcuts. Your custom agent types stay on your computer.

The agent carries no analytics SDK. The mobile apps carry Google's Firebase Analytics for one purpose, telling Google Ads which installs went on to pair an agent, and it never sees your sessions. The [privacy policy](https://mobaide.com/privacy.html) lists every field.

## Repository

| Path | What |
|---|---|
| [`android/`](android) | Android app (Kotlin, Jetpack Compose) |
| [`ios/`](ios) | iOS app (Swift, SwiftUI) |
| [`web/`](web) | Web client (React, TypeScript) |
| [`mobaide_agent/`](mobaide_agent) | Agent for your computer (Python, FastAPI) |
| [`central_server/`](central_server) | Relay server and website (Python, FastAPI) |
| [`deploy/`](deploy) | Agent install scripts and deploy tooling |
| [`docs/`](docs/doc-list.md) | Documentation, indexed in [`doc-list.md`](docs/doc-list.md) |

Start with [architecture](docs/architecture.md), the [wire protocol](PROTOCOL.md), [deployment](docs/deployment.md), and [versioning and releases](docs/versioning-and-updates.md).

## Contributing

Bug fixes and improvements are welcome. [CONTRIBUTING.md](CONTRIBUTING.md) tells you how to set up the code, run the tests and open a pull request.

## Support

Ask questions in the [community discussions](https://github.com/syrax90/mobaide-community/discussions), or email [support@mobaide.com](mailto:support@mobaide.com).

## License

Mobaide is licensed under the [Apache License 2.0](LICENSE). See [NOTICE](NOTICE) for the copyright.

---

<sub>Developed by Pavel Timonin. Mobaide is an independent app and is not affiliated with or endorsed by Anthropic, OpenAI, Google, GitHub, Anysphere, JetBrains, Apple, NVIDIA, Linear or the makers of OpenCode or Pi. "Claude" and "Claude Code" are trademarks of Anthropic. "Codex" is a trademark of OpenAI. "Antigravity" is a trademark of Google. "GitHub" and "GitHub Copilot" are trademarks of GitHub, Inc. "Cursor" is a trademark of Anysphere, Inc. "Junie" is a trademark of JetBrains s.r.o. NVIDIA is a trademark of NVIDIA Corporation. Google Play and the Google Play logo are trademarks of Google LLC. Apple and the Apple logo are trademarks of Apple Inc., registered in the U.S. and other countries; App Store is a service mark of Apple Inc. All other trademarks are the property of their respective owners.</sub>
