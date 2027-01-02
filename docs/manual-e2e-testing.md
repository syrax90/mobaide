# Manual E2E testing (real phone / emulator / simulator against a local stack)

`tests/e2e/manual_stack.py` boots the **real** central_server + **real** mobaide agent on your PC and wires the **real Android app** — and, on macOS, the **real iOS app** on the simulator — to them. A human tester can then exercise the full mobile ↔ server ↔ agent path hands-on: registration, login, agent list, SHELL terminals and managed claude/codex/antigravity sessions.

With `up --web` it also serves the **web client** (`web/`) on `http://localhost:5173`, proxied to the same stack, and opens it in a browser tab that signs in with the throwaway account by itself.

It is the manual-testing counterpart of the automated pytest harness in [e2e-harness.md](e2e-harness.md) and reuses its recipe outside pytest.

One command, cross-platform (Windows / macOS / Linux), repeatable, and safe: **no tracked file is ever modified and release builds are unaffected** (see [Production safety](#production-safety)).

**On this page**

- [Quickstart](#quickstart)
- [Encrypted by default](#encrypted-by-default)
- [What the script does](#what-the-script-does)
- [What the script writes into your checkout](#what-the-script-writes-into-your-checkout)
- [Connectivity modes](#connectivity-modes)
- [Second agent in WSL (Windows)](#second-agent-in-wsl-windows)
- [Day-2 commands](#day-2-commands)
- [Troubleshooting](#troubleshooting)
- [Production safety](#production-safety)

## Quickstart

The whole loop is one command, from any directory, in the main checkout or any worktree:

```
# activate a Python 3.12+ env first (example: conda activate mobaide-e2e-tests)
python <checkout>/tests/e2e/manual_stack.py up --all
```

`--all` = `--install-app --web --emulator`, plus the iOS simulator on macOS. Android gets the emulator URL `http://10.0.2.2:<port>`, except when `--host` binds one specific interface: then that address is used, because 10.0.2.2 reaches only the host's loopback and wildcard listeners. When the stack is READY:

- **Android:** the emulator `Mobaide-E2E` is booted (visible), and the debug app is installed, launched, signed in and enrolled.
- **iOS (macOS):** a simulator is booted and shown in Simulator.app, and the debug app is installed, launched, signed in and enrolled. An already booted simulator is reused; `--simulator NAME_OR_UDID` picks one.
- **Web:** a browser tab opens on `http://localhost:5173`, signs in and enrols (`--no-browser` skips the tab). The first run installs `web/node_modules` with `npm ci`.

Stop it with `Ctrl+C`, or from any other shell (the only graceful stop on Windows):

```
python <checkout>/tests/e2e/manual_stack.py stop
```

The pieces also work one by one: plain `up` boots only server + agent; `android --install-app` and `ios --install-app` (re)build and (re)install one app against a running stack. `--install-app` boots the default emulator when no Android device is attached, and a simulator when none is booted.

On the first run the script pip-installs `mobaide_agent[dev]` and `central_server[dev]` editable into the active interpreter if they are missing.

### Main checkout and worktrees

All checkouts share one state dir, so one stack runs at a time:

- The server and agent always run **the code of the checkout that holds the script**. The script puts that checkout's `central_server/` and `mobaide_agent/` ahead of the env's editable install (which usually points at the main checkout). The first log line names the checkout, and a WARNING appears if Python would still import another copy.
- `up` from checkout B while a stack from checkout A runs stops A's stack first (A's client files are restored), then starts B's.
- `stop`, `clean` and `android/ios --revert` restore the client files in the checkout that wrote them, even when run from another checkout. A worktree that was deleted in between is skipped.
- A fresh worktree has no gitignored `google-services.json` / `GoogleService-Info.plist` / Google client ids. Debug builds work without them; only Google Sign-In and Firebase Analytics stay off.

### Automatic sign-in

The apps that the script launches sign in by themselves with the banner account. They receive it at launch: iOS as the `-MobaideDevLoginEmail`/`-MobaideDevLoginPassword` launch arguments, Android as two `am start` extras (`DevLoginHandoff`). Only **debug** builds read them (`#if DEBUG`, `BuildConfig.DEBUG`), only once per app process, and never after a manual sign-out in that process. So a manual sign-out stays signed out, also in an app that started signed in. The web form follows the same rule per page load. An app that is already signed in ignores them.

On a real phone, or for an app you launched yourself, **log in** with the credentials from the banner (email `dev@test.local`, password `Qwe>1234` — both fixed, easy dev-testing defaults; override with `--email`/`--password`), pick the `manual-e2e-agent`, and start testing.

### A paired agent and enrolled devices

The stack works as a user's computer does:

- The stack agent starts unpaired, as after an install. A device of the script claims its `MOBA2` code at the relay and enrols with it on the secure channel. The next `up` uses the same agent and the same device again.
- The apps and the browser that the script opens enrol by themselves (see [Encrypted by default](#encrypted-by-default)).
- Enrol every other device with `devices add`: a real phone, a second browser, or an app that lost its keys (a cleared app).

`Ctrl+C` stops the stack and **restores `android/local.properties` and `ios/Config/Local.xcconfig`** to their previous `CENTRAL_SERVER_URL` (e.g. `https://mobaide.com`), so the checkout is left as it was found.

State persists, so the next `up` reuses the same account, agent, and database — the phone stays logged in. Pass `--keep-android` / `--keep-ios` to leave the test URL in place across restarts instead.

## Encrypted by default

`up` starts its agents in **strict mode**: they accept only end-to-end encrypted connections from enrolled devices.

**The clients that the script launches enrol by themselves.** With `up --all`, the Android emulator, the iOS simulator and the browser are encrypted with the stack agent from the start, with no scan and no dialog. The log names each one (`encrypted end to end: android client '…' is enrolled`), and warns after 2 minutes about a client that did not enrol.

- Each client gets its own one-time code from `devices add`: Android as an `am start` extra (`DevEnrolment.kt`), iOS as the `-MobaideDevEnrolCode` launch argument (`DevEnrolment.swift`), the browser through the Vite dev server (`web/src/securechannel/devEnrol.ts`). Only debug builds and `vite dev` read it.
- The browser code goes to the first browser that opens the page, within 10 minutes. With `--no-browser`, open the page in that time.
- `android --install-app` and `ios --install-app` against a running stack do the same.
- `up --no-enrol` turns this off, to test a device that is not enrolled. `--unpaired` also turns it off.
- The WSL agent of `up --wsl` still needs a code by hand.

Any other app or browser (a real phone, a second browser) shows "This computer accepts only encrypted devices". Enrol it once, from another shell while `up` runs:

```
python <checkout>/tests/e2e/manual_stack.py devices add         # the stack agent
python <checkout>/tests/e2e/manual_stack.py devices --wsl add   # the WSL agent of `up --wsl`
```

- **Phone or emulator:** scan the QR, or paste the code line into the app.
- **iOS simulator:** `ios --pairing-code CODE` with the code line.
- **Browser:** open the printed `/pair#` link. With `--web` it opens the stack's web client.
- With `--unpaired`, the pairing scan already enrols the device.

A code works once. The agent keeps the enrolment (the stack agent in the state dir, the WSL agent in its distro), so later `up` runs need no new code. After `--fresh`, `clean` or `--wsl-reset`, enrol again the devices that you enrolled by hand.

`up --compatible` starts the agents in compatible mode, which also accepts connections that are not encrypted. Use it for apps from before the secure channel. The apps of this checkout connect only when they are enrolled, in both modes. Each `up` sets the mode again, so a change made in an app lasts until the next `up`. The browser setting stays as it was; browsers are allowed at first.

## What the script does

1. Ensures both packages are installed editable (Python 3.12+).
2. Boots `python -m central_server` bound to `0.0.0.0:9000` with `MOBAIDE_ENV=test`: throwaway SQLite DB, in-process email sink (no SMTP), `EMAIL_VERIFICATION_REQUIRED=false`.
3. Registers (or logs back into) the tester account over the real REST flow, and publishes a manifest signed with the stack's own release key. The agent learns the relay pairing key from it.
4. Boots `python -m mobaide` in **production mode** — a **real PTY**, so SHELL sessions run a real shell and claude/codex/antigravity/opencode/copilot/cursor/junie/pi sessions run the real CLIs.
   - It is pointed at the local relay over `ws://127.0.0.1:9000` (`MOBAIDE_AGENT_ALLOW_INSECURE_WS=1`).
   - All agent state is isolated under a throwaway `MOBAIDE_AGENT_PREFIX`.
   - On the first run the script pairs it (see [above](#a-paired-agent-and-enrolled-devices)). A state dir from before the stack paired its agent gets a new agent, and the old one leaves the account.
   - It is in strict mode unless you pass `--compatible` (see [Encrypted by default](#encrypted-by-default)).
5. Gates readiness on the agent's `online` flag in `GET /api/agents`, so no app meets close code 4012.
   - `status` shows `agents_online` from `/api/health`. That count is admin-gated, so the server is also booted with an internal, script-only admin account (`ADMIN_SEED_EMAIL`/`ADMIN_SEED_PASSWORD`, distinct from your tester login). `status` falls back to bare status if that login fails.
6. Syncs the **gitignored** client overrides (next section) and prints the READY banner, then streams `[server]` / `[agent]` logs until `Ctrl+C` (logs are also written under the state dir).
   - iOS is synced only on macOS, where the app can actually be built; `--ios` forces it elsewhere.
7. With `--web`, boots `npm run dev` in `web/` on port 5173 (`--web-port` to change) with the Vite proxy pointed at the actual `--host`/`--port` via `MOBAIDE_WEB_PROXY_TARGET`, auto-running `npm ci` first when `web/node_modules` is missing or older than the lockfile.
   - Once the stack is READY it opens the web client (`/login`) in a new browser tab (`--no-browser` to skip, e.g. over SSH; on macOS through `open`, which also brings the browser to the front). The form is pre-filled and submits itself once per page load, so a later sign-out stays signed out.
   - The credentials travel to the login form's `defaultValues` as `MOBAIDE_WEB_DEV_LOGIN_EMAIL`/`_PASSWORD`, which `web/vite.config.ts` injects **only** under `vite dev` -- `vite build` always bakes `null`, so no production bundle can carry them.
   - The web child is supervised, logged (`[web]`, `<state>/logs/web.log`), stopped and crash-reaped like server and agent. It writes nothing to the checkout except the gitignored `web/node_modules` (kept across runs).
8. With `--emulator [AVD]` (default AVD `Mobaide-E2E`), reuses that AVD if it is already running, otherwise boots it (detached, log in `<state>/logs/emulator.log`).
   - A missing AVD is created once with `avdmanager` from the best installed phone system image for the host CPU, on the `pixel_7` profile with the host keyboard enabled.
   - With `--install-app` the APK is assembled *while* the emulator boots, installed with `ANDROID_SERIAL` pinned to it, and launched (signed in) once the stack is READY.
   - `--install-app` with no `--emulator` and no attached device uses `Mobaide-E2E` too.
   - On macOS, `--simulator [NAME_OR_UDID]` (or `--install-app` alone) picks a simulator: the requested one, else a booted one, else `iPhone 16`, else the newest iPhone. It boots it, opens Simulator.app on it, and the app is installed before the server boots and launched (signed in) once the stack is READY. The simulator is left running on stop.
   - The SDK is found via `ANDROID_HOME` / `ANDROID_SDK_ROOT`, else Android Studio's per-OS default location.
9. On stop, restores both `CENTRAL_SERVER_URL` values to what they were, removes the generated Android debug override (skip with `--keep-android` / `--keep-ios`), and shuts down an emulator it booted with `adb emu kill`.
   - `adb emu kill` saves the quick-boot snapshot, so the next boot takes seconds. `--keep-emulator` leaves it running; an emulator it only reused is never touched.

### Stopping, and why Windows needs more than Ctrl+C

`Ctrl+C` in the `up` console and `kill -TERM <pid>` on macOS/Linux both run the normal teardown.

`python tests/e2e/manual_stack.py stop` does the same from any other shell on every OS. It drops a `stop.request` file into the state dir, which `up` polls once a second, and waits (`--timeout`, default 90 s) for that `up` to exit.

- Windows has no `SIGTERM` a second shell could send, so `stop` is the way to end a detached or background run there.
- If the run does not exit in time it is killed.
- If it was already gone (hard-killed), `stop` reaps what it left behind — children, an emulator it booted, the client files — honouring the `--keep-*` flags that run was started with.

**Windows job object.** On Windows every child (server, agent, Vite) is assigned to a kill-on-close **job object** owned by `up`. A `TerminateProcess` (Task Manager, `Stop-Process`, a closed terminal) skips every `finally` block, but the kernel still kills the whole child tree, PTY shells included, so no orphan keeps ports 9000/5173 busy. The client files of such a run are restored by the next `stop`, `clean`, or `up`.

**State directory.** State lives in `<system-temp>/mobaide-manual-e2e` by default (`--state-dir` to move it):

- `state.json` (JWT secret, account, agent id, the key of the script's own device, last-used port),
- `trust-key` and `relay-pairing-key` (the stack's release key and relay pairing key),
- `server/` (DB + manifest),
- `agent/` (isolated agent prefix, with the identity from the pairing in `mobaide_agent/.env`),
- `logs/`.

An explicit `--port` is remembered; bare re-runs reuse it.

### Why the agent runs in production mode

`MOBAIDE_ENV=test` on the **agent** selects the fake echo PTY backend — no real shells, no real CLIs — which suits the automated harness but not manual testing. The script therefore runs the agent in production mode by default. If you *want* the dependency-free echo mode (e.g. to verify the infrastructure on a machine with no CLIs), use `--fake-pty`, and `--fake-pty --smoke` to also drive one echo session end-to-end (over the secure channel, with the device of the script).

Chat sessions follow the same switch. In production mode they run the real ACP adapters (Node.js on the PC and a signed-in `claude` or `codex`; for Antigravity, a signed-in `agy` that supports `agy acp`; for GitHub Copilot, a signed-in `copilot`; for Cursor, a signed-in `cursor-agent`; for Junie, a signed-in `junie`; for Pi, a signed-in `pi`, driven through the agent's own RPC bridge). `MOBAIDE_ACP_CODEX_COMMAND`, `MOBAIDE_ACP_ANTIGRAVITY_COMMAND`, `MOBAIDE_ACP_COPILOT_COMMAND`, `MOBAIDE_ACP_CURSOR_COMMAND` and `MOBAIDE_ACP_JUNIE_COMMAND` override the Codex adapter, the `agy acp` command, the `copilot --acp` command, the `cursor-agent acp` command and the `junie --acp=true` command. `MOBAIDE_ACP_PI_COMMAND` overrides the Pi chat command (it must speak ACP). With `--fake-pty` they run the scripted fake ACP agent (`mobaide_agent/mobaide/acp/fake_agent.py`), so every chat state is reachable without an account: the message text picks the scenario — `tools`, `permission`, `question`, `plan`, `markdown`, `slow` (also use it to try Send now), `external` (a message from another app), `card` (every chat created with rich answers on: a card with the 14 blocks of the first catalog, a card with the newer blocks and options, a card the tool refuses, and a form; `card permission` also has the agent ask to run the form's call, which the PC agent allows without a prompt, except in a Copilot chat, where you answer it; Junie's form asks for every call, and you answer only for the card that the tool refuses; `deferred card` is the form of Antigravity's calls for a tool that it did not load at the start, with a file read first; in an OpenCode or a Junie chat, `card subagent` has a subagent show the first card, which then shows as a tool row with its text, and in the Junie chat you answer its request first), `fail`, `crash`, `readonly` (GitHub Copilot only: a read-only command, which asks only in an Auto Scan chat without allow-all), anything else echoes. To try the sign-in card, create the marker file named by `MOBAIDE_FAKE_ACP_SIGNED_OUT`: the fake agent then answers authRequired. `fake_agent.py login` is the scripted login command, and it clears the marker. Codex sessions use `--flavor codex` of the fake agent, Antigravity sessions use `--flavor antigravity`, Cursor sessions use `--flavor cursor`, Junie sessions use `--flavor junie`, and Pi sessions use `--flavor pi`. OpenCode sessions use `--flavor opencode`; there, the message `retry` shows the model-retry wait in the chat header (two retries `MOBAIDE_FAKE_ACP_RETRY_DELAY` seconds apart, default 3, then an answer). Continue a session lists two fake stored sessions. Every flavor but Copilot and Cursor supports forking a chat (`session/fork`; the OpenCode, Antigravity and Pi flavors copy the whole chat): a fork is saved under the directory named by `MOBAIDE_FAKE_ACP_STORE` (default: a temp directory), so the new chat can reload it in another process.

This is safe on a machine with a production agent install: the auto-updater is off for an agent that runs from a checkout, the stack's manifest names the checkout's own version, and the explicit child environment + throwaway `MOBAIDE_AGENT_PREFIX` keep the test agent away from any real install's `.env`, stores, and state.

The `show_card` tool has its own check with the real Claude Code, Codex, Cursor, Antigravity, GitHub Copilot, OpenCode, Pi and Junie, without the stack: `cd mobaide_agent && MOBAIDE_REAL_AGENT_TESTS=1 python -m pytest tests/test_real_agent_cards.py -s`. It is skipped without that variable. It uses the logins of your PC, spends a few small model requests, and prints the model, the versions and one line per prompt. `-k '[cursor'` picks one agent (with the bracket: a plain `-k pi` matches every test). An agent that is not installed is skipped. `MOBAIDE_REAL_AGENT_CODEX_MODEL=<model>` (or another agent's name in place of `CODEX`) picks the model when the saved one does not fit the account. Cursor and Copilot run on a copy of their settings; Antigravity, OpenCode, Pi and Junie keep the test conversations in their lists. Junie needs an account or a key that offers it a model over ACP; its free Junie Lite model does not work there. With `MOBAIDE_REAL_AGENT_REPO=<git folder>` it also counts how often each agent adds a card without being asked in a clone of that repository. The file's first lines say what keeps the run harmless.

## What the script writes into your checkout

Only three files, **all gitignored** — `git status` stays clean and there is
nothing to revert before committing:

| File | Content | Why it is safe |
|---|---|---|
| `android/local.properties` | `CENTRAL_SERVER_URL=http://<your-ip>:9000` merged in; every other line (e.g. `sdk.dir`) is preserved | gitignored; read only on developer machines (release CI passes the env var instead) |
| `android/app/src/debug/res/xml/network_security_config.xml` | generated debug-only override permitting cleartext HTTP | gitignored; the **debug source set is never merged into release builds**, and the tracked main config (cleartext disabled) is untouched |
| `ios/Config/Local.xcconfig` | `CENTRAL_SERVER_URL = http:/$()/127.0.0.1:9000` merged in; your `GOOGLE_*` overrides are preserved | gitignored; `#include?`-d by the tracked `Protocol.xcconfig`, which is never written (`protocol-integrity.yml` parses it) |

The server URL is **baked into the app at build time** on both platforms (`android/app/build.gradle.kts` for the APK; on iOS the xcconfig → `$(CENTRAL_SERVER_URL)` → `Info.plist` `CentralServerURL` chain that `AppConfig.swift` reads). Android additionally blocks cleartext HTTP unless the network security config allows it, which is what the second file is for.

After any URL change (new Wi-Fi lease, different `--port`), **rebuild + reinstall the app**; the banner warns when that is needed.

Two iOS-specific notes:

* The `/$()/` in the xcconfig value is **required**, not a typo.
  * xcconfig treats `//` as a comment even inside a value, so a raw `http://host` would be truncated to `http:`. `$()` is an empty build-setting reference that Xcode expands away, so the app sees a plain URL.
* iOS persists the relay base URL in the **keychain** at sign-in (`TokenStore` and `ConnectionStore` both do), so an upgrade install keeps opening agent sockets against the old stack even after the rebuild.
  * **`simctl uninstall` does not clear those items.** Only `xcrun simctl keychain <udid> reset` does, and simctl scopes that per device, never per app.
  * So `--install-app` uninstalls **and** resets that simulator's keychain — which also drops any `simctl keychain add-root-cert` anchors on it. Use `--ios-keep-keychain` to skip the reset and sign out in-app instead.
  * The "what is installed where" record is kept **per simulator UDID**, so a different device gets the cleanup again, and a failed reset leaves the device marked stale so the next run retries.

**All are undone automatically when the stack stops.** The previous `CENTRAL_SERVER_URL` values are put back and the debug override removed, so the checkout returns to its pre-test state with nothing to revert by hand.

- A file the script *created* is deleted whole; one it merged into keeps every other line.
- A `CENTRAL_SERVER_URL` the script did not write (configuration profile, hand edit) is never touched.
- The rebuild prompt tracks the URL the app was last built with, so restoring on stop does **not** make the next `up` nag for an unneeded rebuild.

To undo manually at any other time (e.g. after `--keep-*` or a hard kill that skipped teardown):

```
python tests/e2e/manual_stack.py android --revert
python tests/e2e/manual_stack.py ios --revert
```

## Connectivity modes

| Mode | Command | App URL | Notes |
|---|---|---|---|
| **Android LAN (default)** | `up` | `http://<PC-LAN-IP>:9000` | Phone and PC on the same Wi-Fi/subnet; allow the Windows firewall prompt (Private networks) |
| **Android emulator** | `up --android-url emulator` | `http://10.0.2.2:9000` | `10.0.2.2` is the emulator's alias for the host; add `--host 127.0.0.1` for a loopback-only run with no firewall prompt |
| **Android USB / adb reverse** | `up --android-url reverse`, then `adb reverse tcp:9000 tcp:9000` | `http://127.0.0.1:9000` | No LAN or firewall involvement; re-run `adb reverse` after replugging |
| **iOS simulator (default)** | `up` | `http://127.0.0.1:9000` | The simulator shares the Mac's network stack, so loopback just works — and it is the only cleartext host iOS allows without an ATS exception |
| **iOS, other host** | `up --ios-url lan` or `--ios-url http://…` | as given | Accepted, but see the ATS warning below |

`--advertise-ip <ip>` overrides LAN-IP auto-detection (useful with VPN/Hyper-V/
WSL adapters); the banner lists all candidate IPs to try.

### Why iOS defaults to loopback and a real iPhone does not work

`--ios-url auto` resolves to `127.0.0.1` whenever the server is reachable on
loopback, where Android's `auto` prefers the LAN IP. That is deliberate: the
tracked `ios/Mobaide/Support/Info.plist` carries **no `NSAppTransportSecurity`
exception in any configuration**, and App Transport Security blocks cleartext
`http://` to anything but loopback.

The failure is asymmetric and confusing, which is why the script warns loudly about it:

- REST goes through `URLSession` and fails with `-1022`, so sign-in breaks.
- WebSockets go through Network.framework, which ATS does not police, so terminals look perfectly healthy.

**Testing against a real iPhone over Wi-Fi therefore needs an ATS exception added to that tracked plist by hand**; the script deliberately does not add one, because it would ship in release builds. Use the simulator over loopback instead.

## Second agent in WSL (Windows)

On Windows, `up --wsl` also runs a second agent, `manual-e2e-wsl-agent`, inside a WSL distro. The app then lists two agents: the Windows one and the Linux one. Both run this checkout's code.

**One-time setup.** Copy `tests/e2e/wsl_agent.example.toml` to `tests/e2e/wsl_agent.toml` and fill it in. The copy is gitignored, because it holds paths from your machine:

| Key | Meaning |
|---|---|
| `distro` | WSL distro name (`wsl --list`). Required. |
| `install_dir`, `snapshot` | Only for `--wsl-reset`: where `wsl --import` puts the distro, and the `.tar` it imports. |
| `user` | Optional. Linux user for the agent. Default: the distro's default user. |
| `relay_host` | Optional. Address the WSL agent uses to reach the server. Default: found by itself. |

`--wsl-config PATH` reads another file.

**Commands.**

- `up --wsl`: start the stack with the WSL agent. The distro must already be registered.
- `up --wsl-reset`: first re-create the distro from the snapshot, then the same as `--wsl`. It runs `wsl --unregister <distro>` and `wsl --import <distro> <install_dir> <snapshot>`, so **everything in the distro is deleted**. The snapshot is checked before anything is unregistered.
- Both work with the other `up` flags, for example `up --all --wsl-reset`. On macOS and Linux they stop with an error.

**What it does in the distro.**

1. Checks for Python 3.12+. When `python3-venv` is missing (a fresh Ubuntu image), installs it with `apt-get` as root.
2. Copies `mobaide_agent/` to `~/.mobaide-manual-e2e/src` on every `up`, without `.env`, `users.json`, `projects.json`, `state/` and `tests/`, so the WSL agent never takes the Windows dev agent's identity.
3. Creates `~/.mobaide-manual-e2e/venv` and pip-installs the agent into it. Later runs reinstall only when `pyproject.toml` changed, or with `--reinstall`.
4. Starts the agent through `wsl.exe` with its prefix in `~/.mobaide-manual-e2e/agent`. On the first run the script pairs it by its `MOBA2` code, as the Windows agent. The identity stays in that prefix.
   - The agent runs in a login shell, so CLIs installed in the distro (`~/.local/bin` and so on) are on `PATH` for managed sessions.
5. Waits until the agent is online at the relay. To enrol an app with it, run `devices --wsl add`. Logs show as `[wsl-agent]` and go to `<state>/logs/wsl-agent.log`.

**Networking.** The agent first tries the server directly: `relay_host` when set, else `127.0.0.1` (mirrored networking) and, for a wildcard `--host`, the PC's LAN IP. It uses the first one that serves `/api/health`.

- If none answers (NAT networking, e.g. with `--host 127.0.0.1`), the script listens on the Windows side of the WSL network (the distro's default gateway, e.g. `172.31.112.1`) on the server port + 1 (`9001`) and forwards to the server. Only the WSL network can use that address, so the LAN cannot connect, and the port is the forwarder's alone.
- If the forwarder does not answer either, Windows Defender Firewall most likely blocks this env's `python.exe` on the WSL adapter (a Public network). The script then checks this Python's firewall rules and prints what it found:
  - a block rule for that port (left by a cancelled Defender prompt; block rules beat every allow rule). It suggests removing the rule only when the rule blocks every address; a rule scoped to some addresses is only reported;
  - a `Mobaide manual E2E (WSL)` rule pinned to an old WSL adapter. Windows recreates that adapter with a new id after a reboot or a WSL restart, so a rule pinned to it stops working.

  It then prints a rule to add once in an admin PowerShell. The rule opens only the forwarder's port, from the WSL address range (such as `172.16.0.0/12`), instead of naming the adapter, so it survives reboots and never opens the server to a physical network. Do not allow Python on all **Public** networks instead: that opens it on every public Wi-Fi. Or set `relay_host`.
- The script waits 90 s for a Defender prompt only when this Python has no firewall rule yet; Windows shows the prompt only then. Otherwise it stops at once.

**Stopping.** `Ctrl+C`, `stop` and the reaping after a hard kill also stop the agent inside the distro. `--fresh` also empties `~/.mobaide-manual-e2e/agent`. `clean` leaves `~/.mobaide-manual-e2e` in place, so the next run reuses the venv.

## Day-2 commands

| Command | Effect |
|---|---|
| `up --all` | everything: emulator + simulator booted and visible, both apps installed, launched, signed in and enrolled, web client open and signed in |
| `up` | boot; reuses persisted account/agent/DB (phone stays logged in and enrolled) |
| `up --fresh` | wipe state first: new secret, account, agent, empty DB. The stack's release key stays, because browsers and phones pinned it at their first scan |
| `up --fake-pty [--smoke]` | echo-backend infra check (no shells/CLIs needed); `--smoke` drives one session over the secure channel |
| `up --fake-voice` | voice input against a tiny generated model with deterministic `fake transcript <n> ms` results (`MOBAIDE_VOICE_FAKE=1`), so the enable → dictate flows need no 670 MB download |
| `up --fake-cloud-voice` | cloud voice input against a built-in fake speech service with deterministic `fake cloud transcript <n> ms` results. Create the file `fake-cloud-voice.down` in the state folder to make it answer 503 (the "unavailable" flows); delete it to bring it back |
| `up --cloud-voice` | cloud voice input against a real speech service. It reads `CLOUD_VOICE_URL`, `CLOUD_VOICE_API_KEY`, `CLOUD_VOICE_MODEL` and the optional `CLOUD_VOICE_PROMPT` from `voice/cloud-voice.env` in the release dir (`~/.config/mobaide-release/`, or `MOBAIDE_RELEASE_DIR`; file mode 600, `KEY=value` or `export KEY='value'` lines). A variable exported in your shell overrides the file. Without one of these two flags the stack has no cloud voice input, whatever your environment holds |
| `up --preview` | turn on dev-server previews on the relay, and allow them on the agents (strict mode refuses previews until the user allows them). Preview links are `http://<label>.<ip-dashes>.sslip.io:<port>/` (the LAN IP, or `127-0-0-1` when bound to loopback), over plain HTTP (`PREVIEW_INSECURE_HTTP=true`). The browser's network must resolve `sslip.io`. Browsers send `Sec-Fetch-*` headers only to secure origins, so over plain HTTP a simple `GET` from another preview (`<img>`, `<script>`, a no-cors `fetch`) reaches the dev server; the relay refuses it only on HTTPS. To check the cross-preview rules here, start Chrome with `--unsafely-treat-insecure-origin-as-secure=<both preview origins>` |
| `up --install-app` | build + install the app for every client that was synced |
| `android --install-app` | also run `gradlew :app:installDebug` |
| `ios --install-app [--simulator NAME_OR_UDID]` | also run `xcodebuild` + `xcrun simctl install`, then launch the app signed in; boots and shows a simulator when needed (uninstalling first when the URL changed) |
| `ios --pairing-code CODE` | relaunch the DEBUG app on the simulator, signed in, and hand it a `MOBA2` code (the code line that `devices add` or `show-qr` prints), because the simulator has no camera. The app takes the code once per launch, as if it had scanned it. The script never logs the code |
| `up --web` | also serve the web client at `http://localhost:5173`, proxied to this stack, and open it signed in (`--web-port <n>` changes the port, `--no-browser` skips the tab) |
| `up --emulator [AVD]` | boot (or reuse) an Android emulator, default AVD `Mobaide-E2E`, created once if missing; shut down on stop when this run booted it (`--keep-emulator` leaves it running) |
| `android --emulator --install-app` | boot/reuse the emulator, install the debug app on it and launch it (the emulator stays up; this command has no teardown) |
| `stop` | gracefully stop the running `up` from another shell (any OS; the only graceful stop on Windows); reaps a hard-killed run's leftovers |
| `up --wsl` / `up --wsl-reset` | Windows: also run a second agent inside the WSL distro from `tests/e2e/wsl_agent.toml`; `--wsl-reset` re-imports the distro from its snapshot first (see [Second agent in WSL](#second-agent-in-wsl-windows)) |
| `up --projects '{"MyApp": {"path": "/path/to/my-app"}}'` | seed the agent's workspace list with real directories. The value is JSON: each workspace name with its `path`. `up` refuses other text before it boots anything. On Windows, write paths with `/`, and in Windows PowerShell 5.1 write `\"` for each inner double quote: `'{\"MyApp\": {\"path\": \"C:/path/to/my-app\"}}'` |
| `up --compatible` | start the agents in compatible mode, which also accepts connections that are not encrypted (default: strict mode, see [Encrypted by default](#encrypted-by-default)) |
| `up --no-enrol` | do not enrol the launched apps and browser, to test a device that is not enrolled |
| `devices add` / `devices` / `devices remove <n> --yes` | run `mobaide-agent devices …` for the stack agent, from another shell while `up` runs: `add` shows a secure channel enrolment code (`MOBA2`) for an app signed in to the stack account, `devices` lists the enrolled devices, `remove` removes one. `devices --wsl …` acts on the agent in WSL |
| `up --unpaired` | boot a new unpaired agent, as after an install, instead of the stack agent, so an app pairs it by QR. Run `show-qr` from another shell to see its code. After the scan, `devices` commands act on that agent. Each run starts a new one; a plain `up` uses the stack agent again. Not with `--wsl` or `--smoke` |
| `show-qr` | while `up --unpaired` runs: run `mobaide-agent show-qr` for its agent. It prints the QR, the code line (`MOBA2`) and the `/pair#` link, only to this terminal. With `--web` the link opens the stack's web client |
| `up --keep-android` / `--keep-ios` | on stop, leave the test URL in place (default: restore it) |
| `up --no-android` / `--no-ios` | skip that client's file sync entirely |
| `up --ios` | sync the iOS override off macOS too (default: macOS only) |
| `--ios-keep-keychain` | with `--install-app`, skip the keychain reset on a URL change (leaves the old relay URL behind) |
| `android` / `ios` | (re)sync that client's files without booting the stack |
| `android --revert` / `ios --revert` | manually undo now (also runs automatically on every `up` stop) |
| `status` | probe `/api/health`, show persisted identity |
| `clean` | kill stale processes, revert both clients' files, delete the state dir |

**CLI sessions.**

- SHELL sessions need nothing extra.
- claude / codex / antigravity / opencode / copilot / cursor / junie / pi sessions need that CLI installed on the PC (on `PATH`, or via `MOBAIDE_CLAUDE_BIN` / `MOBAIDE_CODEX_BIN` / `MOBAIDE_AGY_BIN` / `MOBAIDE_OPENCODE_BIN` / `MOBAIDE_COPILOT_BIN` / `MOBAIDE_CURSOR_BIN` / `MOBAIDE_JUNIE_BIN` / `MOBAIDE_PI_BIN`, which the script deliberately inherits from your shell).
- A missing CLI fails only at session-create time with a `<cli>_cli_missing` marker.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `port 9000 is busy` | A previous crashed run (`manual_stack.py clean` reaps it), the root `docker-compose.yml` dev server, or another app. Or use `--port`. |
| Firewall prompt denied / never appeared | Windows Settings → Firewall → Allow an app → allow Python on **Private** networks; or avoid the firewall entirely with the emulator or adb-reverse mode. |
| Phone cannot connect | Open `http://<PC-IP>:9000/api/health` in the phone's browser. If it fails: same Wi-Fi? AP/client isolation? VPN? Windows network profile set to Public? Wrong NIC picked → `--advertise-ip`. After a new DHCP lease, re-run `up` and rebuild + reinstall the app. |
| App or browser says "accepts only encrypted devices" | It is not enrolled with this agent. For a client that `up` launched, look for the `not enrolled` warning in the log. Run `devices add` (WSL agent: `devices --wsl add`). |
| App shows network/cleartext errors | The installed build predates the file sync or is a RELEASE build. Re-run `python tests/e2e/manual_stack.py android`, then rebuild + reinstall the **debug** app. |
| iOS app still hits `api.mobaide.com` | No `ios/Config/Local.xcconfig`, or the build predates it. The URL is baked in at build time — re-run `ios`, then rebuild. Check the built app with `plutil -extract CentralServerURL raw <app>/Info.plist`. |
| iOS: terminals work but sign-in fails | ATS is blocking cleartext REST to a non-loopback host (`-1022`). Use `--ios-url simulator`, or add an `NSAppTransportSecurity` exception to the tracked `Info.plist` by hand. |
| iOS: agent offline / wrong server after a URL change | The relay URL is persisted in the keychain at sign-in, and an uninstall does **not** clear it. `ios --install-app` handles it (uninstall + `simctl keychain reset`); by hand, sign out in-app or `xcrun simctl keychain <udid> reset`. |
| `no booted iOS simulator` | `xcrun simctl boot 'iPhone 16'` (or open Simulator.app) and re-run `ios --install-app`. |
| `could not log in ... state.json no longer match` | DB and state diverged (e.g. deleted one of them). `up --fresh`, or pass matching `--email/--password`. |
| `Trust key changed for …` after a scan or a pairing link | `clean` deleted the stack's release key, which this browser or app pinned for the relay URL. Clear the site data of the web client, or the data of the app. |
| Registration/verification emails | Never sent — the test server uses an in-process email sink. Verification is disabled; password-reset flows are not testable locally. |
| Google Sign-In fails | Expected against the local server (in the apps and in the `--web` browser client alike); use email/password. |
| `--web needs npm on PATH` | Install Node.js in the version range from `web/package.json` `engines.node`, or rerun without `--web`. |
| `port 5173 on 127.0.0.1 is busy` | A plain `npm run dev` (or another stack) already serves there. Stop it, or pass `--web-port`. |
| `the emulator exited during boot` | See `<state>/logs/emulator.log`. On Windows enable the **Windows Hypervisor Platform** feature (hardware acceleration); also check the AVD is not already open in Android Studio. |
| `AVD ... cannot be created` | Install the SDK *Command-line Tools* and a phone system image (`sdkmanager "system-images;android-36;google_apis;x86_64"`), or create the AVD in Android Studio's Device Manager. |
| Background `up` on Windows will not stop | Use `python tests/e2e/manual_stack.py stop`; `taskkill` without `/F` cannot end a console process. |
| `--wsl needs the config file ...` | Copy `tests/e2e/wsl_agent.example.toml` to `tests/e2e/wsl_agent.toml` and fill it in. |
| `WSL: distro '...' did not start (exit -1, no message)` | Usually a slow first start after an import; the script retries for up to 4 minutes and terminates the half-started distro once. If it keeps failing, run `wsl -d <distro>` by hand to see the error. |
| `WSL distro '...' is not registered` | Run with `--wsl-reset` to import it from the snapshot, or fix `distro` in the config. |
| `the agent in '...' cannot reach the server` | Windows Defender Firewall blocks this env's `python.exe` on the WSL adapter (a Public network). The error lists the rules in the way. Run the `Remove-NetFirewallRule` / `New-NetFirewallRule` commands it prints, once, in an admin PowerShell; or set `relay_host`. |
| State vanished after reboot (Linux/macOS) | `/tmp` may be cleared on reboot; use `--state-dir ~/mobaide-manual-e2e`. |

## Production safety

- Rollout writes **no tracked files**: the tracked `android/app/src/main/res/xml/network_security_config.xml` stays byte-for-byte intact (cleartext stays disabled for release), and both generated files are gitignored.
- Android release builds never include the `src/debug` source set, and release CI provides `CENTRAL_SERVER_URL` via environment variable, which outranks `local.properties`. `local.properties` points at the test stack only **while the stack is running**, but can linger with `--keep-android` or after a hard kill that skipped teardown: if you build a **local release APK** then, unset the line first / run `android --revert`.
- iOS has **no equivalent of the `src/debug` isolation**:
  - `Protocol.xcconfig` is the base configuration for *both* Debug and Release, so a lingering `Local.xcconfig` would repoint a local Release archive too.
  - Same mitigation — it is restored on stop; after `--keep-ios` or a hard kill, run `ios --revert` before archiving.
  - The script never writes `Protocol.xcconfig` itself (`protocol-integrity.yml` parses the tracked file for the protocol constants).
- The test server/agent state is fully isolated under the state dir; a co-installed production agent's `.env`, stores, and updater are never touched. Crash recovery kills only processes whose recorded pid **and** create time match a previous run of this script.
- The account password is a fixed, trivial dev-testing value (`Qwe>1234`), chosen for tester convenience over secrecy.
  - Because the default `up` exposes the server on the LAN and the owner account fronts a real shell on this machine, this well-known password lets anyone on the same Wi-Fi open a terminal here.
  - So keep the stack on a trusted network, bind loopback (`--host 127.0.0.1`, e.g. the emulator flow), or pin your own `--password` when that matters.
- If a shell still exports variables like `MOBAIDE_ENV`, `RELAY_*`, `JWT_SECRET_KEY`, the script sanitizes them out of the child processes.
- See [configuration-profiles.md](configuration-profiles.md): while the generated debug override exists, **debug builds ignore the profile-managed main network config**. Run `android --revert` before debug-testing a TLS profile.
