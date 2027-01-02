# Documentation Registry

Every documentation file in this repository, grouped by topic. Read this first, then open only the docs you need.

## Start here

| File | What it covers |
|---|---|
| [README.md](../README.md) | Public landing page: what Mobaide is, store and website links, main features, voice input, install steps, data summary, repository map, contributing, support, license. Its claims follow the accuracy gate in [website.md](website.md). |
| [CONTRIBUTING.md](../CONTRIBUTING.md) | How to contribute: local setup per component, test commands, change rules (platform parity, protocol, docs), PR title format, license terms for contributions. |
| [SECURITY.md](../SECURITY.md) | Security policy: how to report a vulnerability in private, what to include, supported versions. |
| [NOTICE](../NOTICE) | Copyright and trademark note for the Apache-2.0 [LICENSE](../LICENSE). |
| [architecture.md](architecture.md) | Why Mobaide exists and how the parts fit: components, the client → relay → agent → CLI data flow, agent stack, project structure. |
| [features.md](features.md) | Detailed behaviour of each feature: limits, per-platform differences, main settings. Wire details are in PROTOCOL.md. |

## Wire contract

| File | What it covers |
|---|---|
| [PROTOCOL.md](../PROTOCOL.md) | The wire contract: `protocol_version`, WebSocket close codes, the HTTPS-bootstrap update path, proto-v9 (strict mode by default, unlink and uninstall, removed messages), voice input API (incl. the opt-in `POST /api/voice/cleanup` transcript cleanup and the central server's Mobaide Cloud voice API with the `cloud_voice.changed` event), the agent settings API (keep the computer awake, `agent_settings.changed`), rich answers in chat (the `card` field of tool items, the card catalog, the action message rule, the `rich_answers` capabilities and kill switch), and the session and workspace git APIs (status, mutations, jobs, branches, rebase, conflict resolver), and the proto-v8 secure channel contract (handshake, records, close codes, test vectors, `MOBA2` codes, `devices` / `key` / `mode` / `previews` commands, device management, device approval with approval tickets, wake-notice alerts, custom agent types on the agent, strict mode), and dev-server preview (grants, the loopback proxy, the preview socket and its stream frames, and the relay part: preview hosts, launch route, limits). Also how to bump the version. |

## Clients

| File | What it covers |
|---|---|
| [ios-client.md](ios-client.md) | iOS app: project layout, theme layer, device support, privacy manifest, build and test commands, simulator and APNs testing, sign-in configuration, notifications, secure channel modules, Android→Swift protocol parity, golden fixtures. |
| [web-client.md](web-client.md) | Web SPA: WEB-01…WEB-13 roadmap, typed API pipeline, CI drift gates, app shell, auth, realtime layer, terminal, sessions, pairing, secure channel, workspaces and git, keyboard, auto-scan and notifications, Sign in with Apple, ad attribution. |
| [web/README.md](../web/README.md) | Web client developer quick start: prerequisites and `npm` commands. |
| [web-keyboard-reserved-keys.md](web-keyboard-reserved-keys.md) | Which chords the browser or window manager takes before the web terminal sees them: the two-fact model behind `reservedKeys.ts`, sources, `/dev/key-sweep` runbook, Keyboard Lock immersive mode. |
| [terminal-view-fork-changes.md](terminal-view-fork-changes.md) | Changelog of edits to the vendored Termux `terminal-view` and `terminal-emulator` Java sources. The source of truth for fork drift on upstream rebase. |
| [in-app-review.md](in-app-review.md) | In-app store review prompt on Android and iOS: shared rules, `review_prompt_*` keys, file map, how to see the card in testing. |
| [android/CHANGELOG.md](../android/CHANGELOG.md) | Android release notes, per `android-vX.Y.Z` tag. |

## Features across components

| File | What it covers |
|---|---|
| [voice-input.md](voice-input.md) | Voice input on Android, iOS and web: the two engines (on this computer, or Mobaide Cloud through the central server) and the first-tap chooser, opt-in flow, per-platform module map, status → mic-button table, dictation rules, opt-in transcript cleanup through the session's CLI (Claude Haiku, Codex Luna, Gemini on low thinking, OpenCode's small model of its default provider, GitHub Copilot's default model, Cursor's Auto model, Junie Lite, Pi's default model), permissions and privacy, release checklist. |
| [qr-pairing.md](qr-pairing.md) | Agent pairing: QR flow, the `MOBA1\|...` and `MOBA2\|...` payloads, printed pairing link, device-code direction (apps and agents of version 8 only), unlinked agents, relay URL persistence, trust-key pinning, re-pair rules, operator runbook, troubleshooting. |

## Account workflows

| File | What it covers |
|---|---|
| [email-verification-workflow.md](email-verification-workflow.md) | Email OTP verification at registration: paths, SMTP setup, rate-limit knobs, security model. |
| [password-reset-workflow.md](password-reset-workflow.md) | Password reset via OTP in the app: paths, rate limits, refresh-token revoke, password-changed notification, security model. |
| [account-deletion-workflow.md](account-deletion-workflow.md) | Self-service account deletion: 14-day grace window, re-auth rules, cancellation paths, sweeper, schema, config knobs, the public `/portal/delete-account-info` URL. |
| [sign-in-setup.md](sign-in-setup.md) | Social sign-in setup: Google OAuth client IDs and the Apple Services ID (`APPLE_WEB_CLIENT_ID`). |

## Deployment and operations

| File | What it covers |
|---|---|
| [deployment.md](deployment.md) | `deploy_all.py` (ship several components in order), central-server and web-SPA deploys, TLS certificates, capacity triggers, agent deployment per OS, agent uninstall (at the computer, from a phone) and removal from the account, security headers and CSP, voice input operations, the Mobaide Cloud voice settings (`CLOUD_VOICE_*`) and the `dl.mobaide.com` voice-model mirror, Google Ads conversion upload, dev-server previews (`PREVIEW_*`, preview certificate). |
| [bootstrap-mobaide.md](../deploy/prod/bootstrap-mobaide.md) | One-time VPS bootstrap before `deploy_central.py` runs: prerequisites, layout, `.env`, ufw, TLS mode, backups. |
| [configuration-profiles.md](configuration-profiles.md) | One PowerShell command swaps env-specific files (agent `.env`, `android/local.properties`, TLS trust config) between named profiles. |
| [central_server/CHANGELOG.md](../central_server/CHANGELOG.md) | `central_server` release notes, per `server-vX.Y.Z` tag. |

## Releases

| File | What it covers |
|---|---|
| [versioning-and-updates.md](versioning-and-updates.md) | Tag conventions, cutting a release, the local release scripts and key folder, signed manifests, the staged-binary auto-updater, install scripts and trust-key bootstrap, Android update flows, what users see at protocol version 9 (with the announcement text), the protocol-integrity CI gate. |
| [release-publishing.md](release-publishing.md) | Publishing the install scripts: `deploy/` on `main` → `gh-pages` → `get.mobaide.com`, with the manual sync runbook. |
| [mobaide_agent/CHANGELOG.md](../mobaide_agent/CHANGELOG.md) | `mobaide_agent` release notes, per `agent-vX.Y.Z` tag. |

## Website and marketing

| File | What it covers |
|---|---|
| [website.md](website.md) | The mobaide.com site and the shared "modern pixel" design system: where files live, the copy-accuracy gate, CSP and headers, assets, consent-gated Google Ads tag, static-page styling, the per-agent pages with their demo clips, the Auto Scan page, the localhost preview page, the rich answers page. |
| [agent-paired-conversion.md](agent-paired-conversion.md) | Umbrella doc for the "Agent paired" Google Ads rollout: stages, history, traps, configuration inventory, monitoring, pause / change / remove runbook. Read this first for that topic. |
| [app-conversion-measurement.md](app-conversion-measurement.md) | The Firebase lane of that rollout: client rules, consent defaults, per-platform integration, DebugView, store privacy answers. |

## Testing

| File | What it covers |
|---|---|
| [e2e-harness.md](e2e-harness.md) | Python E2E harness in `tests/e2e/`: real server + agent subprocesses and a mock mobile client over the real protocol, agents paired by `MOBA2` code and enrolled devices, plaintext, secure channel, hostile-relay and refused-version tests, dev-server preview tests through the relay (Vite, Next.js), the Windows supervisor test. |
| [manual-e2e-testing.md](manual-e2e-testing.md) | `tests/e2e/manual_stack.py`: a LAN-reachable stack for real devices, emulators and the web client, with a paired, end-to-end encrypted (strict mode) agent by default and clients that enrol by themselves, connectivity modes, an optional second agent inside WSL on Windows (`up --wsl`), fake or real cloud voice (`up --fake-cloud-voice`, `up --cloud-voice`), dev-server previews (`up --preview`), enrolment codes for other devices (`devices add`), iOS ATS traps and troubleshooting. |
