# Persistent terminal sessions

A terminal session is a PTY and the CLI in it (`claude`, `codex`, a shell, …).
By default the agent process owns every PTY, so every terminal session ends
when the agent process ends: a crash, a restart of the agent service, an
update, a re-run of the installer.

With `PERSIST_TERMINAL_SESSIONS=true`, each terminal session runs in a small
**holder** process of its own. The holder outlives the agent. The next agent
process finds the holders and shows their sessions again, with the same id,
screen and state. Clients see a normal reconnect.

- The setting is **off by default**. With it off, the agent runs the code path
  it always ran and starts no holder.
- No wire change and no client change. `PROTOCOL.md` only gets a note.
- Chat sessions are not kept. Windows is not supported yet.

## Contents

- [Rollout](#rollout)
- [How it works](#how-it-works)
- [Settings](#settings)
- [Where it works](#where-it-works)
- [What a restart keeps](#what-a-restart-keeps)
- [Limits](#limits)
- [The holder protocol](#the-holder-protocol)
- [Security](#security)
- [Files](#files)
- [Runbook](#runbook)
- [Manual checks](#manual-checks)
- [Why this design](#why-this-design)

## Rollout

| Phase | Content | State |
|---|---|---|
| 1 | Agent core. macOS, and Linux or WSL where the agent is not a systemd service. Off by default. | Shipped |
| 2 | systemd installs: a socket-activated holder unit per session, installer and uninstall helper changes. Off by default. | Planned |
| 3 | On by default after a soak period. Held terminal sessions stop blocking automatic updates; chat sessions still block them. The setting stays as a kill switch. Gate: close the hook-port gap first (see [Security](#security)). | Planned |

Until phase 3, the updater's idle rule is unchanged: an automatic update still
waits while any session runs.

## How it works

```
 phone / web ── relay ── agent (can restart) ── unix socket ──┬── holder ── PTY ── claude
                                                              ├── holder ── PTY ── codex
                                                              └── holder ── PTY ── bash
```

**Start.** For a new terminal session the agent starts
`python -I -S core/pty_holder.py <session id>`. The command, folder and
environment go to the holder through a pipe. The holder forks twice around
`setsid`, so it leaves the agent's process group and session and is adopted by
init or launchd. Then it opens the PTY, starts the CLI (the same spawn code as
the in-process backend, `core/pty_spawn.py`) and listens on a Unix socket.

**While the agent runs.** The agent talks to the holder through
`HeldPtyBackend` (`core/held_pty.py`), which implements the same `PtyBackend`
interface as the in-process backend. Nothing above it changes.

**While no agent runs.** The holder keeps reading the CLI's output into a ring
(4 MiB, the size of the agent's replay ring), so the CLI never blocks on a full
terminal. Terminal queries the CLI sends in that time get no answer; CLIs time
out on them.

**Flow control.** While an agent is attached and reads, the holder never gets
more than one ring ahead of it: it stops reading the CLI, as a terminal holds a
program back, so the agent gets every byte. If the agent sends nothing on for
1 s, the holder reads again and the ring drops its oldest bytes. Input works
the other way: the holder tells the agent how much it wrote to the PTY
(`INPUT_ACK`), and a write in the agent returns when its bytes are in the PTY.

**Take-over.** At start, before the relay connects and before the HTTP server
accepts requests, `SessionManager.adopt_held_sessions()` asks every holder of
this agent for its state (at most 2 s each, all at once):

| The holder answers | Result |
|---|---|
| The CLI runs | The session is back: same id, pid and creation time, in the same place in the session list. The recorded output seeds the replay ring. |
| The CLI ended | The holder is ended and the hook file removed. The session is gone, as after any CLI exit. |
| An unknown protocol version | The holder and its CLI are ended (`session.adopt_refused reason=holder_version`). |
| Another agent's namespace | Skipped. |
| A session id that is not the one of its socket, or unusable metadata | The holder and its CLI are ended (`session.adopt_refused`). |
| Nothing, or no valid answer in time | Skipped. A socket nobody listens on is deleted. |

A holder that the other kind of agent started is not asked at all: an installed
agent takes over only holders of installed releases, and a source run only
those of a source run (see [Files](#files)).

**Shutdown.** `SessionManager.shutdown()` lets go of held sessions and stops
every other session as before. A deliberate stop (the app, Auto Scan, a
session delete) still ends the CLI: SIGTERM, 2 s, SIGKILL for its process
group, then the holder exits.

## Settings

Agent `.env` (`<prefix>/mobaide_agent/.env`). Restart the agent after a change.

| Key | Default | Meaning |
|---|---|---|
| `PERSIST_TERMINAL_SESSIONS` | `false` | Run terminal sessions in holders. |
| `PERSIST_TERMINAL_SESSIONS_ORPHAN_HOURS` | `24` | A holder that no agent connects to for this long ends its session. `0` means no limit. |
| `MOBAIDE_TEST_PTY_HOLDER` | `false` | Tests only: use real holders under `MOBAIDE_ENV=test`, which otherwise keeps the echo backend. |

The setting is not shown in the apps. If it is added to the agent settings
dialog later, Android, iOS and web must ship it together.

## Where it works

| Host | Sessions kept | Why |
|---|---|---|
| macOS (LaunchAgent or a source run) | Yes | launchd cleans up by process group; the holder has its own. |
| Linux or WSL, agent not under systemd | Yes | Same mechanism. |
| Linux, agent as a systemd service | No, until phase 2 | systemd ends every process in the unit's cgroup, also a forked holder. |
| Windows | No | The agent owns the ConPTY and the supervisor's Job Object ends all children. |

When holders cannot be used, sessions run in the agent process as before and
the agent logs one line per reason:

| `session.held_fallback reason=` | Meaning |
|---|---|
| `windows` | Windows host. |
| `systemd_units_missing` | The agent runs in a systemd service cgroup. |
| `test_mode` | `MOBAIDE_ENV=test` without `MOBAIDE_TEST_PTY_HOLDER`. |
| `socket_path_too_long` | The socket path does not fit a Unix socket address (104 bytes on macOS, 108 on Linux). |
| `socket_dir_unusable` | The socket folder cannot be created, or another user could control it. |
| `another_agent_runs` | Another agent process with the same state folder and port runs. It owns the sessions; this process neither takes them over nor ends them. |
| `exits_when_done` | A session that runs one command to its end (a CLI sign-in). |
| `spawn_failed` | This session's holder did not start. The session runs in the agent process. |

Creating a session never fails because of a holder. Hidden sign-in terminals of
chat sessions always stay in the agent process.

## What a restart keeps

| State | After the restart |
|---|---|
| Session id, kind, label, workspace, folder, command, worktree fields, pid, creation time | Kept. |
| Screen content | Kept. The replay ring holds the output from before and during the gap, once. |
| Title, attention badge, exit reason | Kept as they were. No new push is sent. A title set during the gap is taken from the recorded output. The "needs permission" badge follows the last recorded OSC 7501 report: set when the CLI still waits, dropped when the prompt was answered. |
| Activity of sessions that report with OSC 7501 (Codex, Copilot, OpenCode, Antigravity, Pi) | Rebuilt from the recorded reports. |
| Activity of hook sessions (Claude Code, Junie) | Unknown until the next hook. |
| Claude Code and Junie hooks | Keep working. The hook file stays, and the token of the process that started the session is accepted for that session only. |
| Terminal size | The first client that attaches sets it, as after a network drop. |
| Auto Scan terminal sessions | Kept, with their worktree fields, so "stop and remove worktree" works. Scan loops stop at shutdown, as before. |
| Chat sessions, running git jobs, voice | Not kept. |

## Limits

- A hook that fires while no agent runs is lost. Claude Code hooks do not
  block; Code Mode already continues on a failed hook.
- A prompt that appears while no agent runs sends no push alert. After the
  restart, a CLI that reports with OSC 7501 has the badge on its session row
  if it still waits. For Claude Code and Junie the badge comes with the next
  hook.
- A reboot, a logout or a holder crash ends the session. A holder crash ends
  only its own session.
- A holder that stops answering (a loaded computer, a debugger) is tried
  again for 60 s while its process runs. After that, or when the process is
  gone, the session shows as ended and the holder ends its CLI within 30 s.
- A CLI in a holder has the agent's umask and, when the session has no folder,
  the agent's working folder, as a session in the agent process.
- **Keep the computer awake** belongs to the agent process. If the agent stays
  down, the computer may sleep while holders run.
- Memory: one Python process per terminal session (about 10–20 MB), plus up to
  4 MiB for its ring.
- Sessions are found again only by an agent with the same state folder and
  port. A changed `PORT` or `MOBAIDE_AGENT_PREFIX` leaves them to the orphan
  time limit.

## The holder protocol

One frame is a 4-byte big-endian payload length, a 1-byte type and the payload.

| Type | Frame | Direction | Payload |
|---|---|---|---|
| 1 | `HELLO` | holder → agent | JSON: `protocol`, namespace, session id, pids, ring offsets, exit status, stored metadata. Sent first on every connection. |
| 2 | `ATTACH` | agent → holder | 8-byte offset: send the output from this byte on. |
| 3 | `OUTPUT` | holder → agent | 8-byte offset of the first byte, then raw PTY bytes. |
| 4 | `INPUT` | agent → holder | Raw bytes for the PTY. |
| 5 | `RESIZE` | agent → holder | 2-byte rows, 2-byte columns. |
| 6 | `SIGNAL` | agent → holder | `TERM` or `KILL`, for the CLI's process group. |
| 7 | `META_SET` | agent → holder | JSON the holder keeps and returns in `HELLO`. |
| 8 | `EXIT` | holder → agent | JSON with the CLI's exit status, after its last output. |
| 9 | `SHUTDOWN` | agent → holder | Empty. End the CLI if it runs, then exit. |
| 10 | `INPUT_ACK` | holder → agent | 8-byte count of `INPUT` bytes received on this connection, 8-byte count of bytes not yet written to the PTY. |

- The frame layout, the `protocol` key of `HELLO`, `SIGNAL` and `SHUTDOWN`
  never change. So every agent version, and the launcher, can end every holder.
- Output offsets are absolute, so a reconnect continues with no gap and no
  repeat. One agent connection at a time; a newer one replaces the older one.
- The metadata holds what the session list shows, the creation time, title,
  attention, exit reason and the session's hook token. Never the environment.

## Security

- The socket folder (`<state prefix>/run/pty-<namespace>/`) is `0700`. The
  agent and the holder refuse it when it is a symlink, belongs to another user
  or is open to others. Sockets are `0600`.
- The holder checks the user id of every connection (`SO_PEERCRED` on Linux,
  `LOCAL_PEERCRED` on macOS) and refuses another user.
- No TCP. No frame starts a program. The command, environment and hook token
  reach the holder through a pipe: never an argv, never a file.
- The holder's log has life-cycle lines only: no terminal content, no
  environment, no token.
- An old hook token is valid only for the session that was started with it.
- A process of the same user could already type into that user's terminals, so
  the socket gives no new privilege.
- An agent that starts unpaired ends the kept sessions instead of taking them
  over, and `mobaide-agent re-pair` and `mobaide-agent pair` on a host that
  was paired before end them at once. So the account that pairs next does not
  get the sessions and recorded output of the last one. One case is left:
  `pair --force --no-restart` on a host that still has its credentials keeps
  the sessions that start before the restart.

**Known gap: the hook port while no agent runs.** Claude Code sessions send
their hooks to `http://127.0.0.1:<PORT>/internal/hook`, with the hook token in
the URL. With the setting off, the CLI ends with the agent, so nothing posts to
a closed port. With the setting on, the CLI keeps posting while no agent runs.

- In that time another local user can listen on the port. That listener gets
  the hook token and the hook data, and Claude Code accepts its answers as hook
  results.
- On a computer with one user this adds nothing: a process of the same user
  already has full control.
- On a shared computer, turn the setting on only if you trust the other users.
- Phase 3 must close this gap before the setting is on by default, for example
  with hooks that post through a Unix socket in the `0700` folder.

## Files

| Path | Content |
|---|---|
| `<state prefix>/run/pty-<namespace>/<session id>.sock` | The holder's socket. |
| `<state prefix>/run/pty-<namespace>/<session id>.json` | The holder's pid and the release it runs from. No secrets. |
| `<state prefix>/run/pty-<namespace>.lock` | Locked by the one agent process that serves the folder. |
| `<state prefix>/run/hooks-<port>/<session id>.json` | Hook settings of the session. With the setting off they stay in the temp folder. |
| `<state prefix>/logs/pty-holder.log` | Holder life-cycle log, rotated at 1 MiB. |

The namespace is `sha256(realpath(state prefix) + ":" + port)[:12]`, so two
agents with different state folders or ports never take each other's sessions.
A source run and an installed agent with the same folder and the same port
share one namespace (on macOS this is the default). They still keep apart:
each holder's record names the release that started it, and an agent takes
over, or ends at an unpaired start, only the holders of its own kind.

| Code | Role |
|---|---|
| `mobaide_agent/mobaide/core/pty_holder.py` | The holder: stdlib only, runs as a script. Also the frame constants. |
| `mobaide_agent/mobaide/core/pty_spawn.py` | The PTY spawn code shared with the in-process backend. |
| `mobaide_agent/mobaide/core/held_pty.py` | `HeldPtyBackend`, holder discovery, `end_all_holders`. |
| `mobaide_agent/mobaide/core/session.py` | `TerminalSession.adopt()` and `detach()`. |
| `mobaide_agent/mobaide/core/session_manager.py` | `adopt_held_sessions()`, shutdown that lets go of held sessions. |
| `mobaide_agent/mobaide/launcher/__main__.py` | Keeps releases in use; ends holders before a release without this feature boots. |

## Runbook

**Turn it on.** Add `PERSIST_TERMINAL_SESSIONS=true` to the agent `.env` and
restart the agent. Sessions that run at that moment still end; new ones are
kept.

**Check that it works.**

1. Start a terminal session. `pgrep -fl pty_holder.py` shows one holder.
2. Restart the agent service:
   - macOS: `launchctl kickstart -k gui/$(id -u)/com.mobaide.agent`
   - Linux without systemd, or a source run: stop the agent process and start
     it again.
3. The session is in the list again, running, with the same screen. The agent
   log has `session.adopted`.

If the agent log has `session.held_fallback`, see the reason table above.

**Stop the sessions.** Stopping the agent no longer ends them.

| Goal | Do this |
|---|---|
| End one session | Stop it in the app. |
| End all sessions of this agent | `mobaide-agent sessions stop-all` |
| End everything | Reboot. A logout ends them only where the system ends a user's processes at logout. |

**Turn it off.** Remove the setting and restart the agent. At that start the
agent ends the holders that are left, because nothing would show their
sessions. Here too, an installed agent ends only holders that an installed
release started, and a source run only those of a source run.

**A second agent process.** An agent started by mistake with the same state
folder and port fails when it binds the port. Before that, it does not touch
the sessions of the agent that runs: the running agent holds a lock on the
holder folder.

**Updates and rollback.**

- The launcher never prunes a release that a running holder was started from.
- When the launcher boots a release that does not have this feature (a
  rollback), it first ends the holders of installed releases.
- Uninstalling the agent from a client ends all holders first.

**Troubleshooting.**

| Symptom | Check |
|---|---|
| Sessions still end with the agent | `session.held_fallback` in the agent log. On a systemd install this is expected until phase 2. |
| A session did not come back | `session.adopt_skipped` / `session.adopt_refused` in the agent log, and `pty-holder.log`. |
| A CLI runs with no session in the app | `mobaide-agent sessions stop-all`. Without it, the holder ends the CLI after the orphan time limit. |

## Manual checks

Run these on an installed agent for each phase and record the result in that
phase's pull request.

- macOS: `launchctl kickstart -k`, `kill -9` of the agent, an "Install now"
  update.
- Linux systemd (phase 2): `systemctl restart`, `kill -9` of the main pid, an
  update, and an uninstall that leaves no holder.
- Each CLI through a restart in the middle of a turn, on Android, iOS and web:
  claude (with and without Code Mode), codex, opencode, copilot, cursor-agent,
  agy, junie (also `/restart`), pi, a shell, a custom agent type. Check the
  screen after replay, typing, resize, and the alert at the next turn end.
- An Auto Scan terminal session, then "stop and remove worktree".
- macOS: after the restart, a session reads a protected folder as before.

## Why this design

| Option | Why not |
|---|---|
| Run each CLI inside a terminal multiplexer | A multiplexer is a terminal emulator. Clients would get its redraw, not the CLI's bytes; it answers terminal queries itself and owns the window size. The byte-exact replay and the "client sets the size" rule would break. |
| Pass the PTY file descriptors to the new agent process | The CLIs stay in the agent's cgroup and are ended anyway. Nothing reads the PTY in the gap, so the CLI blocks. |
| `KillMode=process` on the systemd unit | Leaks every other child on each restart, and does not stop the hang-up when the PTY master closes. |
| One holder process for all sessions | One crash ends every session, and the process would run old code until it restarts. A holder per session isolates faults and ends with its session. |
