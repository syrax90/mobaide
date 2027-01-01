# Cross-platform E2E harness (`tests/e2e/`)

Boots the **real** central server and **real** mobaide agent as subprocesses on
ephemeral loopback ports and drives the full **mobile ↔ server ↔ agent** path
with a headless Python client speaking the actual REST + WebSocket protocol the
Android app uses. No Docker, no PowerShell, real shells in one test only — and
guaranteed teardown with no orphan processes/files.

This catches integration regressions that the in-process ASGI tests
(`tests/test_e2e_autoupdate.py`) cannot: the real relay auth handshake, proxy
routing, binary envelope framing, and the Windows `WindowsSelectorEventLoop`
requirement (only the subprocess path exercises it).

For hands-on **manual** testing of the same stack from a real phone or emulator,
see [manual-e2e-testing.md](manual-e2e-testing.md) — `tests/e2e/manual_stack.py`
reuses this harness's recipe outside pytest.

## What it does

`tests/e2e/conftest.py`'s session-scoped `e2e_stack` fixture:

1. picks two free loopback ports and a per-run temp dir,
2. boots `python -m central_server` (test mode, tmp DB/manifest, email off),
3. registers an owner user over the **real REST flow** (`POST /api/auth/register`)
   and publishes a signed manifest made with run-time test keys,
4. boots `python -m mobaide` **unpaired**, as after an install, pointed at the local
   `ws://` relay with `MOBAIDE_ENV=test` (fake PTY, insecure-ws opt-in, tmp state),
   plus `MOBAIDE_VOICE_FAKE=1` and an empty `MOBAIDE_VOICE_DIR` (voice input runs
   against a tiny generated model under the temp prefix and answers
   `fake transcript <n> ms`; `test_e2e_voice.py` drives enable → dictate →
   finish → delete → remove through the relay),
5. pairs it through the **real QR flow**: reads the `MOBA2` code with
   `mobaide-agent show-qr --require-pending` (the service log never holds it),
   claims it at the relay, and enrols `e2e_stack.device` on the secure channel.
   No fixture creates an agent over REST, as no user does,
6. gates readiness on `GET /api/health` → `agents_online >= 1` (not bare HTTP 200,
   which races into WS close 4012), then yields a `MockMobileClient`.

`agents_online`/`agents_registered` are admin-gated (anonymous callers only get
`{"status": "ok"}`), so the server is booted with `ADMIN_SEED_EMAIL`/
`ADMIN_SEED_PASSWORD` set to `E2E_ADMIN_EMAIL`/`E2E_ADMIN_PASSWORD`, and step 6
polls with that admin's token (`client.login(...)`), not the mobile-owner's —
if this wiring is ever dropped, the readiness wait fails silently as a 45s
timeout rather than an auth error.

`e2e_stack.app` is that enrolled device, bound to the stack agent (`EnrolledApp` in
`mock_mobile_client.py`). Its `request`, `create_session`, `drive_session` and
`sessions_list` calls all go over the secure channel. A new test uses it, except when
the test is about plaintext.

Tests that remove, restart or break their agent use the function-scoped `spawn_agent`
fixture instead (`tests/e2e/conftest.py`): it boots a dedicated unpaired agent on the
shared relay with its own `MOBAIDE_AGENT_PREFIX`, pairs it by its `MOBA2` code, and
terminates it at test end, so the shared stack agent stays online (see
`test_e2e_agent_uninstall.py`). The result has its own `app`.

`compatible_agent` is the fixture for plaintext: an agent in compatible mode, for a device
that is not enrolled. It runs `mobaide-agent mode compatible`, because an agent starts in
strict mode. `test_e2e_compatible_mode.py` and `test_e2e_device_management.py` use
it. `tapped_agent` also starts in compatible mode, for the tests that compare the two modes.
Both stay until the plaintext path goes away.

`tests/e2e/agent_pairing.py` lays out an agent prefix as the installer does, signs a
manifest, and reads the code from the agent's output. `manual_stack.py` uses it too.

`tests/e2e/test_e2e_session_echo.py` creates a **SHELL** session on the request channel
(the agent's `FakePtyBackend` — no real shell, no `claude`/`codex` CLI), attaches to it
over the secure channel, and asserts that a sent marker is echoed back through the
binary `o` (output) frame.

`tests/e2e/test_e2e_refused_version_update.py` covers an agent whose protocol version the
relay refuses. The agent runs from a real release venv and speaks an old version. It gets
close code 4002, reads the manifest outside the tunnel (plain HTTP here, because the harness
relay has no TLS), installs the new release that the test serves, and exits with the restart
code.

`tests/e2e/test_e2e_real_shell.py` is the one test with a real shell: it boots
its own agent through `spawn_agent` with `MOBAIDE_ENV=production` (real PTY),
so the session runs cmd.exe on Windows and the login shell elsewhere. It sends
what the apps send from the command field (the `0x01 0x0B` line clear, then a
command) after some typed text, and waits for the command's output.

`tests/e2e/test_e2e_session_ended.py` also boots a real-PTY agent, with
`MOBAIDE_CODEX_BIN` and `MOBAIDE_AGY_BIN` pointing at a small Python stand-in
(a `.cmd` launcher on Windows). It checks that a Codex or Antigravity terminal
session whose process exits on its own raises one `ended` alert with
`exit_reason` `process_exited` on the owner's user-events socket, and that a
shell that exits and a session the user stops raise none.

`tests/e2e/test_e2e_secure_channel.py` drives the proto-v8 secure channel
through the real relay and agent: enrolled and unenrolled devices, the request
channel, `devices remove`, and an agent restart. Its tamper, replay and reroute
cases put `tests/e2e/hostile_relay.py`, a WebSocket proxy that changes, repeats,
drops or reroutes frames, between the device and the relay.

`tests/e2e/test_e2e_device_management.py` covers proto-v8 device management: the device list, add and remove orders, the browser setting, the approval through the relay (a `MOBAE` code with an approval ticket, and the older `MOBAD` code with add orders), and the order rules. The mock client (`mock_mobile_client.py`) has the approving-device and new-device helpers.

`tests/e2e/test_e2e_strict_mode.py`, `test_e2e_custom_agent_types.py` and `test_e2e_secure_alerts.py` cover strict mode (plaintext refusals, close code 4026, `mobaide-agent mode`), custom agent types kept on the agent, and wake-notice alerts. They use the `TunnelTap` helper and the `tapped_agent` fixture in `conftest.py`, which record what the relay sees on the agent tunnel.

`tests/e2e/test_e2e_preview.py` covers dev-server previews. Its `preview_stack` fixture (`conftest.py`) boots a second relay with previews on (`PREVIEW_ENABLED`, `PREVIEW_DOMAIN=preview.e2e.test:<port>`, `PREVIEW_INSECURE_HTTP`, as `manual_stack.py up --preview` does), so the shared `e2e_stack` relay keeps them off. Its agent is in compatible mode, which needs no consent for previews; an enrolled device opens the grants on the secure channel. No DNS name resolves a preview host: the test connects to `127.0.0.1` and sends the preview `Host` header itself. A test opens a grant, spends the launch link as a browser does (the GET page, then its same-origin POST), and sends the preview cookie with each request.

- By default (and in CI) four tests run, with small Python servers as the dev server. In the first, a page, a POST body and a WebSocket go through the real relay and agent, and the dev server gets none of the preview's own headers. The second checks that a `304` and the answer to a `HEAD` request arrive complete, without a body. The third uses an agent in the mode of a new install: without a consent it serves no preview, compatible mode turns previews on, and strict mode ends the open page. The fourth puts an enrolled agent in strict mode behind the tapped tunnel of `hostile_relay.py`: no preview opens before the phone's consent, only the preview works after it, and `mobaide-agent previews refuse` ends it within 5 s.
- `MOBAIDE_E2E_PREVIEW=1` adds Vite and Next.js dev servers, installed from npm into a temp dir: each page loads through the relay, and a source edit reaches the page through the HMR socket, from a compatible agent and from a strict agent with the consent. It also checks that a 50 MB preview response does not slow terminal echo in another session. These tests skip when `node`, `npm` or the npm registry is missing.
- `MOBAIDE_E2E_PREVIEW_SLOW=1` turns on the same tests and adds an HMR socket that stays idle for 10 minutes.

```
MOBAIDE_E2E_PREVIEW=1 python -m pytest tests/e2e/test_e2e_preview.py -v
```

`tests/e2e/test_e2e_windows_supervisor.py` (Windows only) uses no relay and no real agent. It builds the agent wheel, takes the supervisor and `mobaide.launcher` from it, and runs them on a temporary prefix whose releases are `venv --without-pip` folders with a stub agent. It covers crash → restart → rollback, exit `75` and `0`, the replacement of an older supervisor file, the end of the supervisor (also during a restart delay), and the kill by image path. The restart delays are real, so it takes about 20 s. Each process gets `MOBAIDE_AGENT_PREFIX`, because a launcher without it works on `%ProgramFiles%\MobaideAgent`, which can be a real install. The wheel build needs `hatchling`, which the `[dev]` extra installs.

## Prerequisites

- Python 3.12+, with **both** packages installed editable from the repo root:
  ```
  python -m pip install -e 'mobaide_agent[dev]'
  python -m pip install -e 'central_server[dev]'
  ```
  The `[dev]` extras add `pytest-xprocess` and `psutil` (the only deps unique to
  this harness; `websockets`, `httpx`, `pytest-asyncio`, `pytest-timeout` are
  already present).
- No `claude`/`codex` CLI, no SMTP server, no Docker, no Caddy/TLS required — the
  harness uses the agent's fake PTY (SHELL sessions) and the server's in-process
  email sink, all over plaintext loopback.

## Run

From the repo root:

```
python -m pytest tests/e2e/ -v
```

Do **not** pass `-p no:cacheprovider` — `pytest-xprocess` stores its per-process
logs via the cache plugin and needs it enabled.

## Cleanup

Teardown is automatic (process-tree kill + temp-dir removal) on pass, fail, or
Ctrl-C. If a run is hard-killed and leaves a straggler, clear it with:

```
python -m pytest --xshow    # list xprocess-managed processes
python -m pytest --xkill     # terminate them
```

xprocess logs live under `.pytest_cache/` (gitignored).

## CI

`.github/workflows/e2e-harness.yml` runs this suite on an
`ubuntu-latest` / `windows-latest` / `macos-latest` matrix (Python 3.12) and runs
`pytest --xkill` as an `always()` post-step to clear any stragglers.

The suite uses the fake ACP agent for chat. `.github/workflows/claude-adapter-smoke.yml`
(started by hand) runs `tests/e2e/smoke_claude_adapter.py` on `windows-latest`: it
installs Claude Code with npm, starts the pinned Claude adapter the way the agent
does, and expects a session from `session/new`, with no login. Run it before a
bump of the adapter pin.

## Notes / gotchas

- **Windows event loop:** the headless client uses the `websockets` asyncio client,
  which hangs under the Proactor loop, so `conftest.py` forces
  `WindowsSelectorEventLoopPolicy` at import. The agent subprocess forces the same
  policy internally.
- **Bind to `127.0.0.1` only** (the harness does) so the first loopback bind does
  not trigger the Windows Defender Firewall "allow public networks" prompt.
- **SHELL, not managed:** managed (claude/codex) sessions still resolve a real CLI
  binary even in test mode; the harness drives SHELL sessions to avoid that. See
  the OS-prep notes for details.
