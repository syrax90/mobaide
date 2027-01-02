# Versioning & Auto-Update

This document is the single reference for how Mobaide versions its four
components, ships releases, and keeps deployed installations up to date.

The system has **two orthogonal version concepts** and you should not conflate
them:

| Concept | Type | Purpose |
|--------|------|---------|
| Component semver (`android-vX.Y.Z`, `ios-vX.Y.Z`, `agent-vX.Y.Z`, `server-vX.Y.Z`, `web-vX.Y.Z`) | Independent semver per component | Human-facing release identity. Ships on its own cadence. **Does not** gate compatibility. |
| `protocol_version` | Single shared integer | The only compatibility signal between Android, `mobaide_agent`, and `central_server`. Bumped when the wire contract changes. |

Wire-contract details and the `protocol_version` history live in
[PROTOCOL.md](../PROTOCOL.md). This doc covers the release machinery and the
update flows that sit on top of it.

**On this page**

- [Tag conventions](#tag-conventions)
- [Compatibility gating: `protocol_version`](#compatibility-gating-protocol_version)
- [Agent rollout manifest](#agent-rollout-manifest)
- [Auto-update on the agent (staged-binary swap)](#auto-update-on-the-agent-staged-binary-swap)
- [Installing the agent (end users)](#installing-the-agent-end-users)
- [Android update flows](#android-update-flows)
- [Protocol-integrity CI gate](#protocol-integrity-ci-gate)
- [End-to-end auto-update verification](#end-to-end-auto-update-verification)
- [See also](#see-also)

## Tag conventions

Each component version gets a git tag. release-please pushes the tag when you
merge its release-PR. **A tag ships nothing by itself.** You ship each release
from your own machine with a local script. No release key is stored on GitHub.

| Tag prefix | Component | How it ships |
|------------|-----------|--------------|
| `android-vX.Y.Z` | Android app | `python deploy/prod/release_android.py` |
| `agent-vX.Y.Z` | `mobaide_agent` | `python deploy/prod/release_agent.py` |
| `server-vX.Y.Z` | `central_server` | `python deploy/prod/deploy_central.py` (the tag only marks the version) |
| `web-vX.Y.Z` | Web client (`web/`) | `python deploy/prod/deploy_web.py` (the tag only marks the version) |
| `ios-vX.Y.Z` | iOS app | Archive and upload from Xcode (the tag only marks the version) |
| `proto-vN` | Wire contract | _(nothing ships)_ |

> [!NOTE]
> No GitHub workflow builds or ships a release, and the repo holds no release
> secrets. Every key lives in the local release folder that the scripts read.

### The local release scripts

Both scripts work the same way:

- Run them from the main checkout. Without a version argument, they release the
  newest `agent-v*` / `android-v*` tag.
- They fetch tags and check that the local tag points at the same commit as on
  `origin`.
- They refuse a dirty working tree unless you pass `--force`.
- They build in a temporary detached `git worktree` at the tag, then remove it.
  The worktree always has LF line endings, also on Windows, so every OS builds
  the same files.
- They read keys from the [local key folder](#local-key-folder).
- They run on macOS, Linux and Windows (Python 3.12+).

```bash
python deploy/prod/release_agent.py [VERSION] [--skip-publish] [--force] [--release-dir DIR]
python deploy/prod/release_agent.py --update-lock | --upgrade-lock | --update-verifier-pin
python deploy/prod/release_android.py [VERSION] [--skip-upload] [--force] [--release-dir DIR]
```

On Windows, use `py deploy\prod\release_agent.py` and `py deploy\prod\release_android.py`.

Shared helpers live in `deploy/prod/release_common.py`.

### What each tag produces

**`android-vX.Y.Z`** — `release_android.py`

1. Finds a JDK 17 or newer and the Android SDK:

   | | JDK | Android SDK |
   |---|---|---|
   | All | `JAVA_HOME` | `ANDROID_HOME` or `ANDROID_SDK_ROOT` |
   | macOS default | Android Studio JBR in `/Applications` | `~/Library/Android/sdk` |
   | Windows default | Android Studio JBR in `%ProgramFiles%\Android\Android Studio` or `%LOCALAPPDATA%\Programs\Android Studio` | `%LOCALAPPDATA%\Android\Sdk` |
   | Linux default | `java` on `PATH` | `~/Android/Sdk` |

2. Checks that `versionName` in `android/app/build.gradle.kts` equals the tag.
3. Computes `inAppUpdatePriority` from the `android/CHANGELOG.md` section
   release-please generated for this tag (rules under
   [Cutting an Android minor or major](#cutting-an-android-minor-or-major)).
   It does **not** read the tagged commit subject: the tag sits on
   release-please's `chore: release main` commit, which is never a
   `feat`/`fix`.
4. Copies `google-services.json` into the worktree and runs the Gradle wrapper
   (`gradle-wrapper.jar` directly, so the same call works on Windows)
   with `bundleRelease` and the upload-key signing values. It removes
   `CENTRAL_SERVER_URL`, `PRIVACY_POLICY_URL`, `SUPPORT_GITHUB_URL` and
   `SUPPORT_EMAIL` from the environment, so the production defaults apply.
5. Checks that the bundle certificate SHA-256 equals the keystore certificate.
   This catches the silent fallback to debug signing.
6. Copies the bundle to `android/app/release/mobaide-X.Y.Z.aab` (git-ignored)
   and prints its SHA-256.
7. Uploads it to the Play Console internal track through the Play Developer API
   as the service account: `edits.insert` → `bundles.upload` →
   `tracks.update` (status `completed`, with `inAppUpdatePriority`) →
   `edits.commit`.

`--skip-upload` stops after step 6.

**`agent-vX.Y.Z`** — `release_agent.py`

1. Checks that the public half of the local signing key equals
   `GET https://api.mobaide.com/api/v1/agent/trust_key`.
2. Checks the relay pairing key: the local file
   `agent/relay-pairing-public-key` is required and must equal the key that
   `GET /api/v1/agent/pairing_key` returns. It must differ from the public half
   of the signing key and from the next release key. Any failure stops the release.
   Before a publish, the script also checks that the relay runs a `central_server`
   at least as new as the version in `.release-please-manifest.json` at the tag
   (`/api/version`): deploy the relay first.
3. Checks that `mobaide_agent/pyproject.toml` has the tag version, and that
   `deploy/install.sh` and `deploy/install.ps1` at the tag contain the public
   half of the signing key, and the same minimum agent version
   (not above the release) and the same hash-pinned verifier list.
4. Builds the wheel and sdist with `uv build --wheel --sdist`. Builds the source
   tarball with Python `tarfile` (no `__pycache__`, no `*.pyc`, owner
   normalised). Computes SHA-256 values.
5. Takes the committed dependency lock `mobaide_agent/requirements.lock`.
   Checks that every line is a pinned version with `sha256` hash lines.
   Re-resolves the lock against the public index and stops when a version or
   marker differs, or the lock lists a hash the index does not have. Files the
   index added later to a pinned version (wheels for a new Python, for
   example) only print a warning: pip installs only files whose hash the lock
   lists, so the lock installs as before. Checks that the lock has a binary wheel for 8
   platforms (macOS, Windows, Linux glibc and musl, each x86_64 and arm64) and
   Python 3.12 to 3.15. macOS is checked for macOS 11 (`LOCK_MACOS_MINIMUM`),
   not for uv's default macOS 13. Python 3.15 on glibc Linux is checked for
   glibc 2.39.
   Runs a trial install with the same pip flags as the agent. Puts the lock at
   the root of the tarball. A release never selects new dependency versions.
   `uv` ignores the uv settings of the machine.
6. Signs the **Ed25519 manifest** (same canonical body as before, plus the lock
   hash and the `trust` object).
7. PUTs the tarball and the wheel to `central_server`, which stores them by
   SHA-256 (details under [Release file hosting](#release-file-hosting)).
8. Downloads every manifest URL anonymously and checks its SHA-256.
9. POSTs the manifest to `central_server` with retries.
10. Reads `/api/v1/agent/manifest.json` back and compares the version.

You can run the script again for the same version at any time. The rebuild
makes new bytes, so the files get new URLs and nothing is overwritten.

To change a dependency version, run `python deploy/prod/release_agent.py --update-lock`
(keeps the pinned versions) or `--upgrade-lock` (takes newer versions). Open a
pull request with the new lock, then release from a tag that contains it.
`--update-verifier-pin` rewrites the hash-pinned verifier list (cryptography,
cffi, pycparser) in both install scripts from the package index.

`--skip-publish` stops after step 6. The script needs `uv`, `gh`, and the
`cryptography` package (`pip install cryptography`).
`release_agent.py --new-relay-pairing-key` prints a new relay pairing key pair
and exits. It saves and publishes nothing.

**`server-vX.Y.Z`**

- The tag only marks the version. No image is built and no workflow runs.
- `deploy/prod/deploy_central.py` is the only server deploy path.

**`web-vX.Y.Z`**

- The tag only versions the `web/` workspace (`release-type: node`); no workflow
  fires on tag push.
- The SPA ships with `deploy/prod/deploy_web.py`.

**`proto-vN`**

- Hand-pushed by a developer alongside the lockstep `PROTOCOL.md` +
  `envelope.py` bump. It is an anchor tag only: no workflow fires and no
  Release object is created.
- `protocol-integrity.yml` enforces that **both**
  `mobaide_agent/.../envelope.py` AND `central_server/.../envelope.py` move
  together, on every PR and every push to `main`.

### Cutting a release

The rule is one line: **the PR title is the release trigger.**

| You want to release… | PR title prefix |
|----------------------|-----------------|
| `mobaide_agent` | `feat(agent): …` or `fix(agent): …` |
| `central_server` | `feat(server): …` or `fix(server): …` |
| Android app | `feat(android): …` or `fix(android): …` |
| Web client | `feat(web): …` or `fix(web): …` |
| iOS app | `feat(ios): …` or `fix(ios): …` |
| Anything else (CI, docs, refactor) | `chore: …`, `docs: …`, `refactor: …` — no release fires |

**How far the version moves is not the same for every component.** Every
automatic bump in this repo is currently a *patch*, but for two different
reasons, and only one of them is permanent:

| Component | `fix` | `feat` | `feat!` | Why |
|-----------|-------|--------|---------|-----|
| Android, iOS | patch | patch | patch | `"versioning": "always-bump-patch"` on the `android` and `ios` packages. **Permanent.** |
| agent, server, web | patch | patch | minor | Root-level `bump-minor-pre-major` + `bump-patch-for-minor-pre-major`. Pre-`1.0.0` only. |

- **Android, iOS.** release-please's `AlwaysBumpPatch` ignores the commit type
  entirely, breaking changes included. **Permanent** — minor and major are
  hand-cut, see [Cutting an Android minor or major](#cutting-an-android-minor-or-major).
- **agent, server, web.** release-please gates both flags on
  `version.isPreMajor`, so this holds **only while the version is below
  `1.0.0`**. The day one of these ships `1.0.0` those flags go inert and it
  silently reverts to plain semver — `feat` → minor, `!` → major — with no
  config change.

#### Squash-only merging and the PR title

The repo enforces **squash-only merging** (merge commits and rebase merges
are disabled at the GitHub repo level). The squash commit **title is the PR
title** and its **body is blank**. So the PR title is the *single* commit on
`main` that release-please reads. The feature branch's own commit messages are
**discarded at merge time** and have no effect on the version bump or the
changelog.

Breaking changes are signalled with `!` in the PR title (e.g.
`feat(agent)!: …`). That always earns the commit a `### ⚠ BREAKING CHANGES`
section in the changelog, but it does **not** force a major here — see the bump
table above.

**This is enforced two ways:**

- The repo merge settings. The source of truth is a
  `gh api -X PATCH repos/<owner>/<repo> -f squash_merge_commit_title=PR_TITLE
  -f squash_merge_commit_message=BLANK -F allow_merge_commit=false
  -F allow_rebase_merge=false`, mirrored as policy-as-code in
  `.github/settings.yml`.
- `pr-title-lint.yml` runs on every pull request. It fails the check if the
  title doesn't match the grammar above, or uses a stale scope like
  `mobaide_agent` / `central_server` instead of the short `agent` / `server`.

What happens after merge:

1. release-please sees the new conventional commit on `main`.
2. It opens (or updates) a release-PR for that component — bumps the
   per-component version in lockstep across:
   - `.release-please-manifest.json` (the manifest of record),
   - the version file of the component: `pyproject.toml` for `mobaide_agent` /
     `central_server`, `android/app/build.gradle.kts` for android (the line
     annotated with `// x-release-please-version`), `ios/Config/Version.xcconfig`
     for ios, or `web/package.json` for web,
   - the component's `CHANGELOG.md` (prepends a new `## [vX.Y.Z]`
     section).
3. Merging that release-PR pushes the corresponding `agent-vX.Y.Z` /
   `server-vX.Y.Z` / `android-vX.Y.Z` / `ios-vX.Y.Z` / `web-vX.Y.Z` tag. Nothing ships yet.
4. You run the matching local script from the tag table above. This is a
   deliberate pause: a bad merge does not ship until you start the release.

release-please runs with `GITHUB_TOKEN` only. A tag that `GITHUB_TOKEN` pushes
does not start other workflows (a GitHub Actions rule), so no release workflow
fires after a merge.

**Release-object side effect of step 3:** release-please-action v4 also
creates an empty GitHub Release on this repo with the tag (see
release-please-action issue #1034). A follow-up step in `release-please.yml`
deletes it and keeps the tag, so the Releases tab here stays empty for
`agent-v*` / `server-v*` / `android-v*` / `ios-v*` / `web-v*`. Artifacts live elsewhere:
agent files on `central_server` itself; android in Play
Console; server and web on the production host. A Release that appears briefly
and vanishes is that cleanup step, not a bug.

### Manual release path (operator escape hatch)

Use this when the conventional-commits flow is the wrong tool:

- release-please opened no release-PR (the merged PR's title was a
  non-release type such as `chore:` / `docs:` / `refactor:`, so no
  version-bearing commit reached `main`);
- you want to ship a hotfix release-please can't represent; or
- you've already hand-bumped the version files and want to ship those exact
  bytes.

The steps below are for `mobaide_agent`. The same shape works for `android`
(`android/app/build.gradle.kts`, `android/CHANGELOG.md`, `release_android.py`).

1. **On a branch**, edit the version files in lockstep:
   - `mobaide_agent/pyproject.toml` — bump `[project] version`.
   - `.release-please-manifest.json` — bump the `mobaide_agent`
     entry to the same version.
   - `mobaide_agent/CHANGELOG.md` — replace `## [Unreleased]` with
     `## [X.Y.Z] - YYYY-MM-DD` and fill in the entries.
2. **Open and merge a PR** to `main`. Commit grammar does not matter for *this*
   path: your own tag replaces release-please.
3. **Tag the merge commit** from your machine:
   `git fetch origin && git tag -a agent-vX.Y.Z origin/main -m "Release agent-vX.Y.Z" && git push origin agent-vX.Y.Z`.
   Check first that the tag does not exist and that `pyproject.toml` and the
   manifest agree.
4. **Run** `python deploy/prod/release_agent.py X.Y.Z`. The script refuses to
   build if `pyproject.toml` does not match the tag, or if
   `mobaide_agent/requirements.lock` does not fit `pyproject.toml`.

> [!WARNING]
> **Pick one path and stay on it.** Either let release-please own the
> bump (the conventional-commits flow above), **or** use the manual
> release path end-to-end (hand-edit the version files, then push the tag
> yourself).

The half-and-half mode (hand-edit `pyproject.toml` and the manifest, then
expect release-please to tag) shipped `agent-v0.1.1` with a stale `0.1.0` wheel
and silently dropped the `agent-v0.1.2` tag: release-please saw no conventional
commits, so it didn't tag, and nothing else watches the manifest. To ship without an upstream change, use the manual release path or
edit the open release-PR before merging.

**Android note.** The `android` component is `release-type: simple`. The
`extra-files` entry in `release-please-config.json` points the generic updater
at `android/app/build.gradle.kts` (the `// x-release-please-version` annotation
marks the `versionName` line), so that file and `.release-please-manifest.json`
are bumped automatically. `versionCode` is computed in `build.gradle.kts` from
`versionName` (`major*10000 + minor*100 + patch`), so Play's
monotonic-versionCode requirement needs no manual edit.

**iOS note.** The `ios` component is also `release-type: simple` with
`always-bump-patch`. The version lives in `ios/Config/Version.xcconfig`, which
`ios/Config/Protocol.xcconfig` includes. The `Mobaide` target does not set it
in `project.pbxproj`, so do not edit the version in Xcode's target settings.

- `MARKETING_VERSION` carries the `// x-release-please-version` annotation.
  The generic updater bumps it by one patch.
- `CURRENT_PROJECT_VERSION` (the build number) is a plain counter that
  release-please cannot bump. A step in `release-please.yml` sets it to main's
  value + 1 on the release-PR branch, with a
  `chore(ios): bump build number to N` commit. The step is idempotent and adds
  the commit again when release-please regenerates the branch.
- The top-level `bootstrap-sha` in `release-please-config.json` limits the
  first iOS changelog to commits after it. release-please uses it only for a
  package with no release yet, so it is inert after the first `ios-v*` tag.
- A minor or major works as for Android: a `Release-As:` footer on a commit
  that touches `ios/**`.

#### Cutting an Android minor or major

The `android` package carries `"versioning": "always-bump-patch"`, so **no
PR title can move its minor or major**. Both are deliberate human acts.

The supported way is a `Release-As:` footer. release-please applies it before
it consults the versioning strategy, so it overrides `always-bump-patch`:

1. Merge the Android PR as usual, but in GitHub's squash dialog **type a body**
   under the title (the repo defaults that body to blank, so it is empty until
   you fill it in):

   ```
   feat(android): whatever the PR title already says

   Release-As: 3.7.0
   ```

2. release-please opens the android release-PR at exactly `3.7.0`, with the
   normal changelog section and `build.gradle.kts` / manifest rewrite. Merging
   it tags `android-v3.7.0`, and `release_android.py` ships the bundle as usual.

The footer is scoped by path like every other commit: it only reaches the
`android` package if the commit touches `android/**`. If you have nothing to
ship alongside the bump, land a `chore(android): …` PR touching an Android file
and put the footer on that. Editing the open release-PR by hand before merging
is the other supported path.

**A breaking change still ships as a patch, and that is fine.**
`release_android.py` derives `inAppUpdatePriority` from the changelog section,
not from the version delta:

- any `### ⚠ BREAKING CHANGES` heading yields priority 5 (immediate in-app
  update)
- a `### Bug Fixes` heading yields 3
- otherwise 1

A breaking `3.6.x` release is therefore still pushed to users at
full urgency.

> [!WARNING]
> That grep reads release-please's *default* section headings, so
> never introduce a `changelog-sections` config for this package — it would
> silently drop the urgency to 1.

#### release-please and `GITHUB_TOKEN`

`release-please.yml` uses only the short-lived `GITHUB_TOKEN`. No PAT is
stored. Two repo settings must allow it:

| Setting | Required value |
|---------|----------------|
| Settings → Actions → General → "Allow GitHub Actions to create and approve pull requests" | On. Without it, release-please cannot open its release-PR. |
| Ruleset "Owner-only protected branches" | GitHub Actions may update `release-please--branches--main` and `gh-pages` (`publish-gh-pages.yml` pushes `gh-pages` with `GITHUB_TOKEN`). |

A release-PR that `GITHUB_TOKEN` opens starts no CI checks. It changes only
versions and changelogs, and no check is required, so this is acceptable.

#### Local key folder

The scripts read every key from one folder outside the repo:

1. `--release-dir DIR`, else
2. the `MOBAIDE_RELEASE_DIR` environment variable, else
3. the default folder:

| OS | Default folder | Access rule the scripts check |
|----|----------------|-------------------------------|
| macOS, Linux | `~/.config/mobaide-release/` | Folder `chmod 700`, each file `chmod 600`. Group and others must have no access. |
| Windows | `%LOCALAPPDATA%\mobaide-release\` | No access for Everyone, Users, Authenticated Users, Guests or Anonymous. The default ACL of `%LOCALAPPDATA%` already meets this. |

The scripts refuse a folder or file that breaks the rule and print the command
that fixes it (`chmod` or `icacls`). On Windows the folder is in `LOCALAPPDATA`,
not `APPDATA`, so a roaming profile does not copy the keys to other machines.
Keep a backup of the folder in a password manager.

| File | Used by | Content |
|------|---------|---------|
| `agent/manifest-signing-key` | `release_agent.py` | Ed25519 private key that signs the manifest: base64 of the 32 raw bytes (the old `AGENT_MANIFEST_PRIVATE_KEY` format), or a PEM file. |
| `agent/relay-pairing-public-key` | `release_agent.py` | Required. Base64 Ed25519 public key of the relay pairing key. Goes into the signed `trust` object of the manifest. |
| `agent/next-manifest-public-key` | `release_agent.py` | Optional. Base64 Ed25519 public key of a second release key. Goes into the signed `trust` object, so agents accept it later. |
| `agent/release-token` | `release_agent.py` | Token for `PUT /api/internal/agent_release/...` and `POST /api/internal/agent_manifest`. |
| `android/upload.keystore` | `release_android.py` | Play upload key. |
| `android/signing.properties` | `release_android.py` | `storePassword`, `keyPassword`, `keyAlias`. |
| `android/google-web-client-id` | `release_android.py` | Google OAuth web client ID, one line. |
| `android/google-services.json` | `release_android.py` | Firebase config of the release app. |
| `android/play-service-account.json` | `release_android.py` | Service account that uploads to the Play Console internal track. |

**Failure modes:**

* Signing key missing, or its public half differs from
  `/api/v1/agent/trust_key`, or the install scripts do not contain its public
  half: the script stops before it creates a release. Nothing changes anywhere.
* `agent/relay-pairing-public-key` does not match `GET /api/v1/agent/pairing_key`
  (or only one side has a key): the script stops before it creates a release.
* `agent/release-token` missing or wrong: the upload fails with HTTP 401 before
  anything is stored. The previous manifest keeps serving. Fix the token and
  run the script again.
* The relay has no upload endpoint (HTTP 404 or 405): `central_server` is older
  than the script. Deploy `central_server` first.
* A file does not download anonymously, or its SHA-256 differs: the script
  stops before it posts the manifest, and the previous manifest keeps serving.
* The bundle is not signed with the upload key: `release_android.py` stops
  before the upload.

#### Server-side counterparts

Two local keys have a matching env var on the production `central_server`
host (typically `/opt/mobaide/.env`). Keep each pair in sync:

| Local key folder | Server `.env` variable | Relationship |
|--|--|--|
| `agent/release-token` | `RELEASE_AUTH_TOKEN` | Identical string. The script sends it in the `X-Release-Token` header; the server compares with `hmac.compare_digest`. |
| `agent/manifest-signing-key` | `MANIFEST_SIGNING_PUBLIC_KEY` | Private and public halves of the same Ed25519 key. The script signs; the server verifies. |
| `agent/relay-pairing-public-key` | `RELAY_PAIRING_PRIVATE_KEY` | Public and private halves of one Ed25519 key (the variable holds the base64 of the 32 raw private bytes). The relay serves the public half at `GET /api/v1/agent/pairing_key` (`null` when unset). The relay signs the pairing push with this key only; it does not hold the release private key. |

- If `RELEASE_AUTH_TOKEN` is unset on the server,
  `POST /api/internal/agent_manifest` returns **HTTP 503** ("Manifest
  publishing is disabled") and the script's publish step fails.
- If `MANIFEST_SIGNING_PUBLIC_KEY` is unset, the server stores manifests
  without verification. Agents that have pinned a trust key will then reject
  the manifest at update time, so set both vars together.

## Compatibility gating: `protocol_version`

`protocol_version` is a single integer carried in every cross-component
handshake. Each side declares the range it supports, and any peer outside that
range is rejected up front.

**Android probe — `GET /api/version`** (before any WebSocket connect):

```json
{
  "name": "central_server",
  "server_version": "0.1.0",
  "protocol_versions": [8, 9],
  "min_client_version": 8,
  "capabilities": {
    "cli": {
      "claude": { "available": true },
      "codex": {
        "available": true,
        "models": ["gpt-5.6-sol", "gpt-5.5"],
        "model_details": [
          { "id": "gpt-5.6-sol", "efforts": ["low", "high", "ultra"], "default_effort": "low" }
        ]
      }
    },
    "git": {
      "changes": true, "stage": true, "discard": true, "commit": true,
      "fetch": true, "pull": true, "push": true, "branches": true,
      "rebase": true, "resolve": true, "conflicts": true
    }
  },
  "latest_agent_version": "0.1.0"
}
```

**Capability keys.** `PROTOCOL.md` (proto-v5 bullet plus the 2026-08-23 proto-v7
additive delta) owns the full shape.

- The agent advertises one `capabilities.git.*` key per route group:
  `capabilities.git.changes` (session git status/diff),
  `capabilities.git.stage` / `discard` / `commit`,
  `capabilities.git.fetch` / `pull` / `push` (background jobs and their
  `git.job.*` events), `capabilities.git.branches` (branch create/checkout),
  `capabilities.git.rebase` (rebase routes and `repo.rebase` on status),
  `capabilities.git.resolve` and `capabilities.git.conflicts` (conflict
  resolution). Additive, no bump: `changes`, `stage` / `discard` / `commit`,
  `fetch` / `pull` / `push`, `branches`, `rebase`, `conflicts`.
- A client shows a control only when its key is `true`, so an older agent keeps
  a read-only viewer. An agent without `changes` answers the session git routes
  with 404, and clients render an "update your agent" state.
- `capabilities.git.resolve` certifies that `stage` refuses an unmerged path
  still holding conflict markers. That makes a conflict row's *Mark resolved*
  action (gated on `resolve` and `stage` together) safe to offer.
- `capabilities.cli` carries one `{ "available": <bool> }` entry per managed CLI
  the agent registers — additive, no `protocol_version` bump. The Android
  mode-select screen disables a per-CLI button when its binary is absent, and an
  absent / old-agent / malformed value counts as available.
- Entries whose model enumeration succeeded also carry `models` and,
  when per-model reasoning levels exist, `model_details`; the New-session
  pickers prefer them over hardcoded fallbacks. Both keys are omitted, never
  emitted empty, on failure. The agent re-enumerates a list older than 300 s
  on the next `GET /api/version` and keeps the last good list if the refresh
  fails. While enumeration is still running,
  `"models_pending": true` marks each entry whose list is not yet produced (its
  absence is provisional).

The signed manifest is not echoed through this REST surface (agents get it
inline over the relay WebSocket since proto-v2); the Android client only needs
`latest_agent_version` for the "agent outdated" banner.

The Android client (`VersionGateRepository`) compares
`BuildConfig.APP_PROTOCOL_VERSION` against the server's
`[min_client_version, max(protocol_versions)]`. Outcome:

* **Compatible** → connect normally; persist `latest_agent_version` for the
  agent-outdated banner.
* **Incompatible** → switch to `IncompatibleServerScreen`. The user sees a
  Play Store deep link (`market://details?id=com.mobaide.app`) and a
  "What changed" link to `PROTOCOL.md`. No further WebSocket attempts.

**Agent ↔ central server tunnel** (`/ws/agent-tunnel`):

1. The agent sends `{type:"auth", protocol_version, agent_version, capabilities}`.
2. If `protocol_version` is not in the server's `SUPPORTED_PROTOCOL_VERSIONS`, the
   server emits `{type:"incompatible", reason, min_client_version,
   server_protocol_versions, manifest_url}` and closes with WebSocket code **4002**
   (`PROTOCOL_INCOMPATIBLE_CLOSE_CODE`).
3. On 4002 the relay's reconnect-backoff jumps to `reconnect_max_delay`.
4. The agent's HTTPS-bootstrap path (see below) fetches the signed manifest
   from the `manifest_url` hint (or the env-derived URL when the hint is
   absent), stages the new release, and the supervisor respawns into the
   upgraded binary.

The agent self-heals without operator intervention; the only terminal case is an
agent that pre-dates the HTTPS-bootstrap release.

### What users see at protocol version 9

The relay accepts versions 8 and 9. Version 9 makes [strict mode](../PROTOCOL.md#strict-mode-by-default) the default of the agent. Release order: relay, agent, web, Android, iOS. An app of version 9 connects only over the secure channel, also to an agent of version 8 or in compatible mode.

| Who | What happens |
|---|---|
| App of version 6 or 7 | It shows the update screen. |
| Agent of version 6 or 7 | The relay closes it with 4002. It updates itself over HTTPS and comes back. |
| Computer whose devices are enrolled | Nothing changes in daily use. |
| Computer with no enrolled device | After the update it accepts no device. The user runs `mobaide-agent devices add` there and scans the code **once**. Other devices then get an approval from that phone. |
| Computer with `mobaide-agent mode compatible` | It stays in compatible mode. An app of version 9 still needs an enrolment there. |
| Agent from before the secure channel | An app of version 9 says "Update Mobaide on this computer. Its version is too old for this app." |

A rollback of the agent keeps strict mode, because the new agent writes the mode to `settings.json` at its first start.

Put the forced app update and the one scan into the release notes and the announcement of the agent release:

> **Your computer now accepts only your own devices.** Mobaide connects to your computer only over an encrypted connection, from devices that you enrolled. If a device says "This computer accepts only encrypted devices", run `mobaide-agent devices add` on the computer and scan the code with the Mobaide app. You do this once. Then approve your other devices from that phone. An older app asks you to update first.

On a successful auth the server persists `agent_version` and
`agent_protocol_version` (the `protocol_version` the agent declared) into the
`agents` DB row. Both are exposed via `GET /api/agents` (`AgentSummary`) and
shown on the admin dashboard's users page in a **Version** column ("Up to date"
or "latest: X.Y.Z" when behind the manifest).

## Agent rollout manifest

The signed manifest is the unit of truth for what version every agent should
be running. It is a small JSON document:

```json
{
  "body": {
    "version": "0.2.0",
    "tarball_url": "https://api.mobaide.com/api/v1/agent/releases/a1b2.../mobaide-agent-0.2.0.tar.gz",
    "tarball_sha256": "a1b2...",
    "wheel_url": "https://api.mobaide.com/api/v1/agent/releases/c3d4.../mobaide_agent-0.2.0-py3-none-any.whl",
    "wheel_sha256": "c3d4...",
    "released_at": "2026-04-26T10:30:00+00:00",
    "min_central_server_version": "0.1.0",
    "dependency_lock_sha256": "e5f6...",
    "trust": {
      "relay_pairing_public_keys": ["<base64 Ed25519 public key>"],
      "release_public_keys": ["<base64 Ed25519 public key>"]
    },
    "managed_python": {
      "version": "3.13.18",
      "build": "20261124",
      "sha256": {
        "aarch64-apple-darwin": "296f...",
        "x86_64-unknown-linux-gnu": "b56c..."
      }
    }
  },
  "signature_b64": "<Ed25519 signature over canonical JSON of body>"
}
```

* **Signing** — Ed25519.
  * Canonical JSON encoding is
    `json.dumps(body, sort_keys=True, separators=(",", ":"))`.
  * `release_agent.py` signs with the local `agent/manifest-signing-key`.
  * The public half is configured on `central_server` as
    `MANIFEST_SIGNING_PUBLIC_KEY` and pinned on each agent host at
    `<prefix>/trust/central_server.pub`. It is also a constant in
    `install.sh` and `install.ps1`.
* **Signed fields** — `dependency_lock_sha256` is the SHA-256 of the
  `requirements.lock` inside the tarball. `trust` lists extra release keys
  and the relay pairing keys. The agent reads them only from a manifest whose
  signature verified (see [Trust data from the manifest](#trust-data-from-the-manifest)).
  `managed_python` is the CPython build that `install.sh` and `install.ps1`
  download (see [Managed Python updates](#managed-python-updates)): version,
  build tag, and the SHA-256 of the `install_only_stripped` archive for each
  target triple. `release_agent.py` reads it from the scripts at the tag, the
  one source of the pin: the macOS and Linux triples from `deploy/install.sh`,
  the Windows triples from `deploy/install.ps1`. It stops when the two scripts
  pin a different version, build or default mirror, when the version is not in
  `LOCK_PYTHON_VERSIONS`, when `LOCK_PLATFORM_FOR_PYTHON` limits the version
  to a newer glibc, or when a triple is not in `LOCK_TARGET_PLATFORMS`. A
  tag whose scripts have no pin gives a manifest without the field; a tag
  whose `install.ps1` has none gives one with the macOS and Linux triples only.
* **Publishing** — `release_agent.py`:
  1. uploads the tarball and the wheel to `central_server` (see
     [Release file hosting](#release-file-hosting));
  2. runs the **anonymous download gate**: a full GET, with retries, of every
     URL the signed manifest names, and a SHA-256 check of each body. When the
     published manifest names another `managed_python` (or none), the gate also
     downloads each python-build-standalone archive of the new pin (about 30 MB
     each) from the default `MOBAIDE_AGENT_PYTHON_MIRROR` of `install.sh`. It
     stops if any URL fails or serves other bytes;
  3. only then POSTs the record to `POST /api/internal/agent_manifest` on
     `central_server` with header `X-Release-Token: <agent/release-token>`.

  The route validates the signature **before** persisting; an invalid
  signature returns 400 and the manifest is not stored.
* **Distribution**
  * Agents receive the signed manifest inline in the `auth_ok` reply on the
    agent tunnel and in `agent_manifest_update` CH_CONTROL push frames
    (proto-v2), as `manifest_body` (the full signed dict) and
    `manifest_signature` (the base64 Ed25519 signature). No HTTP fetch is
    needed to apply an update.
  * After a successful `POST /api/internal/agent_manifest`, the router fans out
    an `agent_manifest_update` frame to every connected agent
    (`broadcast_manifest_update`), so running agents get it within one
    heartbeat without a reconnect.

### Release file hosting

`central_server` hosts the agent release files itself. Until 0.3.22 they lived
in GitHub Releases of `syrax90/mobaide-agent-releases`. Anonymous downloads
from there failed with HTTP 504 for long periods, for every repository, so the
update path no longer depends on GitHub.

| Endpoint | Access | Purpose |
|---|---|---|
| `PUT /api/internal/agent_release/{sha256}/{filename}` | `X-Release-Token` | Upload one file. The body is the raw bytes. |
| `GET` or `HEAD /api/v1/agent/releases/{sha256}/{filename}` | Anonymous | Download one file. Range requests work. |

* **Content-addressed.** The URL holds the SHA-256 of the file. The server
  rejects an upload whose body has another digest (HTTP 400). A second upload
  of the same file returns `"created": false` and changes nothing.
* **Cache-safe.** A file response carries
  `Cache-Control: public, max-age=31536000, immutable`, so the Cloudflare edge
  can keep it. A 404 carries `no-store`, so a miss is never cached.
* **Storage.** Files live in `AGENT_RELEASE_DIR` (default
  `data/agent_releases`, inside the `central-server-data` volume in
  production). A release adds about 0.8 MB (tarball + wheel). Each upload
  enforces these limits:
  * at most 20 files and 128 MiB in total. The newest files stay, and so do the
    files of the live manifest. This leaves room to roll back about 10
    releases;
  * at most 16 MiB for one file (HTTP 413);
  * at least 1 GiB of free disk after the write, or the upload fails with
    HTTP 507 and writes nothing;
  * temp files from a killed upload are deleted after 1 hour.

  Only the release token can write. Anonymous downloads never write to disk.
* **Clients.** Agents and the install scripts download whatever URL the signed
  manifest names, and check the SHA-256. They need no change, and older agents
  work too.

If a previous release left a stale manifest record on `central_server`
that points at unreachable URLs, clear it by deleting the file at the
configured `MANIFEST_STORE_PATH` on the central_server host (default
`data/agent_manifest.json`). The endpoint then returns 404 ("no manifest
published yet") until the next successful `release_agent.py` run.

## Auto-update on the agent (staged-binary swap)

The agent updates itself in place using a **staged-binary** pattern: every
release lives in its own directory and a single pointer file selects the
"current" one. There is no in-process patching.

**HTTP wrapper.** All outbound HTTP calls (manifest polling, tarball/wheel
downloads) go through `mobaide._http`. It sends
`User-Agent: mobaide-agent/<version>` (so Cloudflare does not classify it as
generic `Python-urllib` bot traffic, error 1010) and pins TLS trust to the
bundled `certifi` store, so HTTPS fetches verify regardless of the host's
OpenSSL CA store.

### Install layout

```
<prefix>/                            # /opt/mobaide, /usr/local/mobaide, or %ProgramFiles%\MobaideAgent
├── current_version                  # text file: "0.2.0"
├── trust/
│   ├── central_server.pub           # base64 Ed25519 public key, pinned at install time
│   └── manifest_trust.json          # keys from a verified manifest's "trust" object
├── mobaide_agent/
│   └── .env                         # JWT_SECRET_KEY, RELAY_*, etc. (generated by init-env)
├── releases/
│   ├── 0.1.0/
│   │   ├── .installed              # completion sentinel — release is runnable
│   │   └── venv/                   # python venv with the wheel installed
│   └── 0.2.0/
│       ├── .installed
│       ├── requirements.lock       # hashed dependency lock, checked against the manifest
│       └── venv/
├── python/                          # when the install script got the agent's own Python
│   ├── cpython-3.13.18+20261124/    # used by 0.1.0/venv (pyvenv.cfg "home")
│   └── cpython-3.13.19+20261220/    # used by 0.2.0/venv, installed by the updater
├── svc/                             # Windows only: the Scheduled Task's supervisor
│   ├── mobaide_launcher.py          # windows_launcher.py; a release can replace it
│   └── runtime/                     # venv the task runs it with, on the agent's own Python
├── run/
│   └── release_state.json           # trial of the current release (see Release trial below)
└── bin/                             # launcher wrapper; Windows mobaide-agent.cmd
```

The `mobaide-agent` command the installers put on PATH
(`/usr/local/bin/mobaide-agent` on Linux/macOS, `bin\mobaide-agent.cmd` on
Windows) reads `current_version` on every call, so an update or rollback never
strands it on a pruned release.

**Complete releases.** A release is **complete/runnable** only once a
`.installed` marker file exists in `releases/<v>/`, written as the last install
step (after pip + the wheel). Releases that predate the sentinel count as
complete if their `mobaide-agent` console script exists.
`mobaide.agent.install_paths.is_release_complete` is canonical; the updater,
launcher rollback/prune, and the install.sh / Windows supervisor self-heal share
it, so a half-built release is never selected or booted.

**Service unit and self-heal.** The service unit (`systemd`, `launchd`, Windows
Scheduled Task) does **not** invoke a release directly. On Linux/macOS its entry
point is the generated `<prefix>/bin/mobaide-agent-launcher.sh` wrapper (written
by `write_launcher_script` in `install.sh`); on Windows it is the stdlib-only
`windows_launcher.py` supervisor.

The wrapper/supervisor first **self-heals** a missing, corrupt, or
**incomplete** current-release venv:

- If `<prefix>/releases/<current_version>` has no runnable interpreter or lacks
  the completion sentinel, it rolls `current_version` *forward* to the newest
  complete sibling release (skipping `.staging-*` / `.old-*` scratch and any
  non-version dir) before exec. This turns a permanent crash loop into
  automatic rollback to the last good release.
- With no complete sibling at all it exits 70 rather than looping.

It then execs
`releases/<version>/venv/bin/python -m mobaide.launcher`, which:

1. Reads `<prefix>/current_version`.
2. Appends the boot attempt to `<prefix>/.boot_journal` (timestamp + version).
3. If the current version is still on trial and has **3 failed starts** (see
   **Release trial** below), picks the highest-versioned sibling release from
   `<prefix>/releases/`, atomically rewrites `current_version` to that target,
   and logs `ERROR — version <X> failed 3 starts; rolling back to <Y>`. It skips
   a sibling that lacks a usable `venv`, the version in
   `<prefix>/rolled_back_from`, and any release above both that version and the
   current one, so a chain of rollbacks only goes down. It also writes `<X>` to `<prefix>/rolled_back_from` (one version
   string), so the updater does not install `<X>` again (see **Rolled-back
   release** below). With no eligible sibling, it logs that and continues into
   the failing release. systemd's start limit stops a loop of fast crashes;
   launchd and Windows keep restarting.
4. Garbage-collects superseded release directories, keeping the current version
   plus the rollback target (`MOBAIDE_AGENT_KEEP_RELEASES`; see
   **Rollback target** below). Then it removes each `<prefix>/python/cpython-*`
   tree that no `releases/*/venv/pyvenv.cfg` (on Windows, nor
   `svc/runtime/pyvenv.cfg`) names (see
   [Managed Python updates](#managed-python-updates)). On Windows it first
   points `svc/runtime` at the Python of the release it starts and updates the
   supervisor file (see [Windows supervisor updates](#windows-supervisor-updates)). Cleanup is
   best-effort — a failed deletion is logged and never blocks startup. It first
   renames the interpreter away, so what stays (Windows, a file in use) no longer
   counts as a release; the updater deletes it later.
5. `os.execv`s into `<prefix>/releases/<version>/venv/bin/python -m mobaide run`.
   On Windows it starts the agent as a child process, waits for it, and
   restarts it after a crash (see **Supervisor restart** below).

**Release trial.** A new release is on trial until it has run well on this
computer, as in the boot counting of systemd. `<prefix>/run/release_state.json`
holds the trial of the current version:

| Field | Meaning |
|---|---|
| `version` | The release this state belongs to. A boot of another version starts a new state. |
| `proven` | The server has run for 10 minutes without a break. The agent sets it and resets `failed_starts`. |
| `failed_starts` | Starts of the release on trial that ended in a crash. A requested restart or a clean stop in between does not change the number. |
| `pending` | Linux and macOS: a start whose end nobody has explained yet. |

* **Proven releases are never rolled back.** When one fails later, the cause is
  most likely the computer (a busy port, a broken `.env`), and the older release
  would fail in the same way. The supervisor keeps trying.
* **Who counts a failed start.**
  * Windows: `mobaide.launcher` reads the agent's exit code. A code other than
    `0` and `75` counts. The launcher writes it after the restart delay, so a
    logoff, a shutdown, `Stop-ScheduledTask` and the kill sweep of the installer
    or the CLI do not count.
  * Linux and macOS: the launcher sets `pending` and the agent replaces it. The
    agent clears `pending` when a stop signal arrives and in `request_restart`.
    The next boot that still finds it counts a failed start.
* **No clock.** The rule has no time window and reads no wall-clock time.
  `.boot_journal` does not take part in it. The Windows restart delay and the
  launchers of older releases still read the journal.
* **Limits.**
  * A fault of the computer during the trial (a busy port for 3 starts) still
    rolls the release back.
  * On Linux and macOS, a power loss, `kill -9`, or a stop in the first seconds
    of a start counts as a failed start.
  * A release that exits `75` again and again, or that hangs, is not rolled back.
* A missing or damaged file starts a new trial. A source run never writes the
  file. The launcher makes `run/`, the agent never does, so a late write cannot
  bring it back after a self-uninstall.

A swap of `current_version` followed by a process restart is all that rolling
forward (or back) needs. The launcher's rollback gives a deployed install one
automatic recovery step before operator intervention is needed. The supervisor
settings leave room for the 4 boots of a rollback:

- systemd: `StartLimitBurst=10`/`StartLimitIntervalSec=600`
- launchd: `ThrottleInterval=10`
- Windows: `mobaide.launcher` waits 5 s after each of the first 3 crashes, then
  10, 20, 40, … up to 300 s, with no limit on the number of restarts

### State machine

```
+---------------+   manifest    +-----------------+
|  Idle (Run)   |  ----------> |  Verify          |
+---------------+              +-----------------+
                                       |
                           valid sig + sha + new version
                                       v
                               +-----------------+
                               |  Defer if busy  |  -- retry once idle
                               +-----------------+
                                       |
                                    idle
                                       v
                               +-----------------+
                               |  Stage release  |  build --without-pip venv in
                               |   (sidecar)     |  .staging-<v>-<pid>/, then
                               |                 |  os.replace -> releases/<v>/
                               +-----------------+
                                       |
                                       v
                               +-----------------+
                               |  Finalize +     |  pip + wheel via FINAL-path
                               |  sentinel       |  python, then write .installed
                               +-----------------+
                                       |
                                       v
                               +-----------------+
                               |  Swap pointer   |  current_version (atomic)
                               +-----------------+
                                       |
                                       v
                               +-----------------+
                               |  Exit code 75   |  supervisor reboot
                               +-----------------+
```

Properties guaranteed by `StagedBinaryUpdater` (`mobaide_agent/.../updater.py`):

* **Fail-closed signature check** — a malformed or invalid Ed25519 signature
  rejects the manifest; the agent stays on the current version.
* **sha256 verification** — both the tarball and wheel are checksummed against
  the manifest before they are extracted/installed.
* **Tar-extraction safety** — `tarfile.extractall(filter="data")` mitigates
  CVE-2007-4559 path traversal. Required because the tarball arrives over
  the network from a manifest the agent only verified for signature.
* **Non-destructive staging (shebang-safe)**
  * The venv is built with `python -m venv --without-pip` in a sibling scratch
    dir `releases/.staging-<v>-<pid>`, then one `os.replace` swaps it into
    `releases/<v>`, and pip + the wheel are installed with the **final-path**
    interpreter so every `pip` / `mobaide-agent` shebang points at the real
    location.
  * The `.installed` sentinel is written only after that finalize step, and
    `current_version` is flipped only after the sentinel, so a half-built
    release is never selected.
  * A failed stage never touches the running release. Leftover `.staging-*` /
    `.old-*` scratch and stale incomplete releases are garbage-collected
    best-effort on the next run.
* **Signature first** — the updater verifies the signature before it reads
  anything else. The keys are the pinned release key plus the extra release
  keys in the trust store. A bad signature returns `signature_failed`, even
  for the same version or while sessions run.
* **Forward-only on every path**
  * The decision uses the version **inside the signed body**. The unsigned
    version hint that comes with a manifest selects nothing.
  * A version that is not strictly newer than the running one returns
    `no_change` and logs `updater.rollback_refused`. This holds for the auto
    path, operator "Install now" and 4002 protocol-incompatible recovery, so a
    stale or mismatched manifest can never downgrade an install.
  * Only `mobaide-agent update --allow-downgrade` accepts the same or an older
    version.
  * To roll back a bad release, release the earlier code under a **higher**
    version number. Publishing an older manifest again changes nothing:
    agents refuse it, and `GET /api/version` does not offer it in
    `latest_agent_version`.
* **Rolled-back release** — after a rollback from `<X>` (see **Release trial**
  above), the launcher writes `<X>` to `<prefix>/rolled_back_from`.
  * Relay delivery, the hourly check, the pre-connect check, 4002 protocol
    recovery and the idle retry do not stage that exact version. They return
    `no_change` and log `updater.skip_rolled_back version=<X>` (once per
    agent process). The agent stays on the previous release and downloads
    nothing while the manifest names `<X>`. Without the record, each boot of
    the previous release staged `<X>` again and the launcher rolled back
    again, about every 10 s on macOS.
  * A higher version installs as usual. A successful install of `<X>` or a
    higher version deletes the record.
  * The install of a higher version also deletes `releases/<X>/`. Otherwise
    the prune at the next start would keep `<X>` as the rollback target,
    because it is the highest previous version, and delete the release that
    works. The delete first renames the interpreter away, so a part that stays
    because a file is in use (Windows) is never kept or started. If that rename
    fails, the folder and the record stay: the prune deletes the recorded
    release first, and the launcher never rolls back to it.
  * **Override:** operator "Install now" (the apps' banner or
    `POST /api/agent/update/force_now`) and `mobaide-agent update` install
    `<X>` anyway. It starts a new trial. If it fails 3 starts again, the
    launcher rolls back and writes the record again. Deleting `<prefix>/rolled_back_from` also lets the next
    automatic check install it.
  * The apps still show `<X>` as available, so "Install now" stays reachable.
* **Pinned dependencies** — the signed manifest names the SHA-256 of
  `requirements.lock` (`dependency_lock_sha256`). The updater requires that
  file at the root of the extracted tarball and checks its hash. It writes one
  requirements file: the lock plus the wheel with its `--hash`. The finalize
  step runs `ensurepip`, then `pip install --require-hashes --only-binary :all:`
  with that file. It does not upgrade pip and resolves no unpinned
  dependency. A failed install is reported as `signature_failed` and the agent
  stays on the current version. The venv, `ensurepip` and pip child processes
  run with `PYTHONSAFEPATH=1`.
* **Managed Python** — see [Managed Python updates](#managed-python-updates).
* **Retry wait after a failed install** — after a failed stage or pointer
  swap, the agent waits 15 minutes before it tries the same manifest again.
  The wait doubles after each failure, up to 24 hours. A manifest with a
  different signature resets the count. The state is in memory only. The
  attempt returns `signature_failed` while the wait runs. Operator "Install
  now" and `mobaide-agent update` skip the wait. Relay delivery, the hourly
  check and 4002 protocol recovery keep it.
* **Path-component validation** — the signed manifest `version` is checked
  against a safe-path allowlist at the manifest→filesystem boundary (in both
  `updater.py` and `install.sh`) before it is used as a `releases/<v>` path
  component.
* **Manager-release guard**
  * The in-process auto-updater is disabled when the agent runs from a
    developer/source checkout (the interpreter is not under
    `<prefix>/releases`), so a source run that shares the install prefix can
    no longer drive an update that overwrites the installed release.
  * Relay manifests are still recorded but never applied (fail-closed).
  * The explicit `mobaide-agent update` CLI verb is an operator opt-in that
    deliberately bypasses this guard.
* **Activity awareness** — defers the swap while a session blocks it, or
  while voice dictation is open or still being transcribed, a transcript
  cleanup is running, or a dev-server preview is open. The agent keeps the
  deferred release and checks every 60 s (`IDLE_RECHECK_SECONDS`). After 2
  idle checks in a row (`IDLE_CHECKS_BEFORE_RETRY`), about 2 minutes after
  the last such session is done, it installs the release. It does not wait for the next manifest
  delivery. A single pending update deferred for >24h logs a `WARN`.
  * A running terminal session and a running Auto Scan chat always block.
  * Another chat session blocks only while a restart would cost the user
    something: a running turn, background work (also a dev server that Claude
    Code started), an open approval, question or sign-in, queued messages, a
    fork, or a chat that still starts. An idle chat does not block, because
    the agent opens it again after the restart (`mobaide/acp/restore.py`).
    With `RESTORE_CHAT_SESSIONS=false` every open chat blocks.
  * The install takes a minute or more, and the user can send a message
    meanwhile. So the agent checks again after the install. When a session is
    busy then, the new release stays on disk, and the next try only switches
    to it (`updater.deferred_after_install`).
* **Supervisor restart** — the running agent calls
  `mobaide.agent.restart.request_restart`. It stops the uvicorn server
  gracefully, and the process then exits with code `75`. A 60 s watchdog
  hard-exits with `75` if the shutdown hangs. The request also clears
  `pending`, so this end is not a failed start. `RestartForceExitStatus=75`
  (systemd), launchd `KeepAlive`, and the Windows `mobaide_launcher.py`
  supervisor's exit-code-75 respawn loop restart it into the freshly-pinned
  release.
  * On Windows, `mobaide.launcher` reads the agent's exit code: `0` is a
    deliberate stop and nothing restarts, `75` restarts at once, and any other
    code is a crash. After a crash the launcher waits (5 s for the first 3
    crashes in a row, then doubling up to 300 s; an agent run of 10 minutes
    sets it back to 5 s) and then exits `75` itself. The supervisor starts the
    launcher again only on `75`, and Task Scheduler does not restart a task
    whose process exited by itself, whatever the code. Details are in
    [deployment.md](deployment.md#restart-behaviour).
  * Do not call `sys.exit(75)` in the running agent. During lifespan startup
    (the HTTPS bootstrap below), uvicorn turns it into exit code `3`. In a
    FastAPI background task (the "Install now" route), uvicorn logs it and
    keeps serving. On Linux and macOS it also counts as a failed start.
  * The `mobaide-agent update` CLI verb has no server. After an install it
    prints the installed version and returns exit code `75`, and `main()`
    ends the process with that code.
* **Rollback target** — on every boot, `_prune_old_releases` keeps the current
  version plus up to `MOBAIDE_AGENT_KEEP_RELEASES - 1` highest-versioned
  **complete** siblings (default: one previous release). Dirs that are
  incomplete, lack a usable venv, or whose name is not a parseable version are
  never selected. The version in `<prefix>/rolled_back_from` is kept only when
  no other complete sibling needs the place, because the launcher never rolls
  back to it. Set `MOBAIDE_AGENT_KEEP_RELEASES=<n>` (floor `2`) to retain
  more rollback targets.

### Windows supervisor updates

The install script writes the supervisor `<prefix>\svc\mobaide_launcher.py`.
Each agent wheel also ships a copy of `deploy/windows_launcher.py` (at
`mobaide/launcher/windows_launcher.py`, covered by the wheel hash in the signed
manifest), so a supervisor fix reaches existing installs:

* **When.** At each start, `mobaide.launcher` compares the line
  `SUPERVISOR_VERSION = <integer>` of the shipped and the installed file. A file
  without the line counts as 0. It replaces the installed file only when the
  shipped version is higher, so a rollback to an older release keeps the newer
  supervisor.
* **How.** It writes the copy to a temporary file in `svc\`, checks that it
  compiles, and moves it into place. A failure leaves the installed file, writes
  one line to `logs\agent.err.log`, and does not stop the start. It does
  nothing when the file does not exist or `svc` is a link.
* **Effect.** The running supervisor keeps its code. The new file runs from the
  next supervisor start (logon, or `Stop-ScheduledTask` and
  `Start-ScheduledTask`).
* **Changing the supervisor.** Raise `SUPERVISOR_VERSION` only for a change in
  what it does, and check it by hand on a Windows PC first: a supervisor that
  fails at start has no rollback. It must work with the launcher of every release
  that can be on disk (start `python -m mobaide.launcher` with
  `MOBAIDE_AGENT_PREFIX` set, start it again only on exit `75`) and run on every
  Python from 3.12 on. release-please does not watch `deploy/`, so the change
  reaches existing installs with the next agent release.

### Managed Python updates

`install.sh` and `install.ps1` download their own CPython
(python-build-standalone) into `<prefix>/python/cpython-<version>+<build>`
when a computer has no suitable Python (see
[Installing the agent](#installing-the-agent-end-users)). This
Python has its own OpenSSL, which the agent uses for its TLS connection to the
relay. The updater keeps it current:

* **Who moves.** Only an agent whose interpreter (`sys.base_prefix`) is a
  `cpython-<version>+<build>` tree directly in a real (not symlinked)
  `<prefix>/python`, on macOS, Linux and Windows. An agent on a Python that
  the user installed keeps its Python as before.
* **When.** The signed manifest names a `managed_python` build for this
  computer's triple that is newer (version, then build tag) than the running
  one. The triple is found as in the install scripts: the CPU of the running
  interpreter, and on Linux glibc (`CS_GNU_LIBC_VERSION`) or musl
  (`/lib/ld-musl-*`). On Windows it is `x86_64-pc-windows-msvc` or
  `aarch64-pc-windows-msvc`, from the platform of the running interpreter
  (`sysconfig.get_platform()`). An older or equal pin, a manifest without the field, or
  no hash for this triple keeps the running Python. A malformed field fails
  the stage.
* **How.** During the stage, before the venv is built:
  1. Reuse `<prefix>/python/cpython-<version>+<build>` when it is complete:
     not a symlink or junction, has the `.installed` marker, and its
     `bin/python3` (Windows: `python.exe`) runs `import ensurepip, ssl, venv`.
  2. Otherwise download
     `<mirror>/<build>/cpython-<version>+<build>-<triple>-install_only_stripped.tar.gz`
     into `<prefix>/python/.staging-<pid>`. The agent tries
     `MOBAIDE_AGENT_PYTHON_MIRROR` from its environment first, then the
     python-build-standalone GitHub releases (the default of `install.sh`).
     `install.sh` puts a non-default mirror into the service environment
     (systemd `Environment=`, LaunchAgent `EnvironmentVariables`) when it holds
     only `A-Z a-z 0-9 . _ ~ : / + = , -`; otherwise it warns. A URL with
     credentials (`user:token@host`) never goes into the service file.
     `install.ps1` writes such a mirror into the agent's `.env` instead (the
     Scheduled Task has no environment of its own), and the updater reads it
     there when its environment has none. The
     updater ignores a URL with credentials or one it cannot parse in its
     environment, logs `updater.managed_python_mirror_ignored`, and uses the
     default source. An install from before this
     change has no mirror in its service file: run `install.sh` again with
     `MOBAIDE_AGENT_PYTHON_MIRROR` set. Do not put a secret in the mirror URL:
     on Linux every local user can read the unit file and `systemctl show`. A
     download body that runs longer than 15 minutes (plus at most one 120 s
     socket wait) fails. The archives are about 25 to 40 MB, so the computer
     needs about 45 KB/s (360 kbit/s); a slower link gets the update after it
     moves to a faster one.
  3. Check the SHA-256 from the signed manifest. A source that fails, serves
     other bytes, or sends more than 256 MB counts as failed: the updater logs
     `updater.managed_python_source_failed` with the URL and the reason, and
     tries the next source. Then unpack with the `data` tar filter, test-run
     the interpreter, write `.installed`, and rename the tree into place.
  4. Build the release venv with the new interpreter, then finalize it as
     usual.
* **Failures.** A wrong SHA-256, a failed download, unpack or test run fails
  the stage: the agent stays on its current release, and the scratch dir is
  deleted. The usual [retry wait](#state-machine) applies (15 minutes,
  doubling to 24 hours). A Python tree that is already in place stays and is
  reused on the next try.
* **Rollback.** Each release venv keeps the tree it was built on. The previous
  release, kept as the rollback target, still runs on its own Python, so the
  launcher's crash-loop rollback works across a Python change. On Windows the
  supervisor follows the release that the launcher starts, rollback included
  (see **Windows** below).
* **Cleanup.** At each start, after the release prune, `mobaide.launcher`
  removes every `cpython-*` tree that no `releases/*/venv/pyvenv.cfg` names
  (the updater's `.staging-*` dirs count too, and on Windows
  `svc/runtime/pyvenv.cfg`). This is the
  `prune_managed_pythons` rule of `install.sh`. It skips symlinks and junctions, a tree
  whose dir or `.installed` marker changed in the last 24 hours (an update
  beside the launcher may not have built its venv yet), and everything when a
  `pyvenv.cfg` cannot be read or has no `home`. A scratch dir of a stopped update is removed
  by the next stage after 24 hours.
* **Raising the pin.** Change `MANAGED_PYTHON_VERSION`,
  `MANAGED_PYTHON_BUILD` and all six hashes in `managed_python_sha256` of
  `deploy/install.sh`, and `$Script:ManagedPythonVersion`,
  `$Script:ManagedPythonBuild` and both hashes in `$Script:ManagedPythonSha256`
  of `deploy/install.ps1` (from the `SHA256SUMS` file of that
  python-build-standalone release). `release_agent.py` refuses a release when
  the two scripts differ. A new minor version (for example 3.13 to
  3.14) needs `LOCK_PYTHON_VERSIONS` and a lock that cover it first.
  `release_agent.py` refuses a minor version that `LOCK_PLATFORM_FOR_PYTHON`
  limits to a newer glibc (3.15 needs glibc 2.39): the updater does not check
  glibc, so such a pin would stop updates on older Linux computers. The next
  agent release carries the pin, and `release_agent.py` downloads each new
  archive once before it publishes. Agents move with the release after the
  first one that carries this updater.
* **Windows.** The steps above apply, with `python.exe` for `bin/python3`
  and `\` in the `pyvenv.cfg` paths. Two things differ:
  * The Scheduled Task must not run a `pythonw.exe` that the launcher later
    removes. On the agent's own Python, `install.ps1` creates the venv
    `<prefix>\svc\runtime` and the task runs the supervisor with its
    `Scripts\pythonw.exe`, which reads `home` in `pyvenv.cfg` at each
    start. At each start `mobaide.launcher` points that `home` at the Python
    of the release it starts (only a complete tree directly in a real
    `<prefix>\python`), so the supervisor moves to the new Python at the
    next task start (sign-in or reboot). Until then it keeps the old tree,
    which `svc\runtime\pyvenv.cfg` no longer names.
  * Windows lets a running program's folder be renamed, so the launcher
    deletes a tree's `python3X.dll` first. Windows refuses that while any
    process runs on the tree; the launcher then logs `kept the unused agent
    Python <name>` and tries again at the next start.

  An agent on a Python that the user installed (a Python 3.13 or newer on
  PATH, or any Python 3.12+ with `MOBAIDE_AGENT_SKIP_PYTHON_INSTALL`) keeps it,
  and `install.ps1` removes `svc\runtime`. A patch update of that Python
  applies at the next agent start, because the release venvs point at its
  folder. Python 3.12 has no Windows builds after 3.12.10, so `install.ps1`
  no longer uses a Python 3.12 on PATH: a re-run on a computer that runs on
  the winget or python.org Python 3.12 moves the agent to its own Python. The
  Python 3.12 itself stays installed.

### HTTPS bootstrap (side-channel update path)

The in-band manifest delivery (`auth_ok` + `agent_manifest_update`) is the
fast path. It cannot reach an agent whose `protocol_version` is below the
server's `SUPPORTED_PROTOCOL_VERSIONS`: the relay closes with code 4002 before
the pointer is sent, so the binary that would lift the agent into the new
protocol cannot be delivered in-band.

The HTTPS bootstrap breaks that loop. The signed manifest is also served
unauthenticated over HTTPS at `GET /api/v1/agent/manifest.json`.

- The agent fetches it via `mobaide.agent.update_check.run_https_update_check`,
  which verifies through the **same** `StagedBinaryUpdater` the relay path
  uses — no second crypto stack, no skip-signature branch.
- The URL is derived from `RELAY_SERVER_URL` in the agent's `.env` (same
  hardening as the pairing trust refresh: no user-info, no cleartext by
  default).

The bootstrap fires on three triggers:

1. **Pre-connect** — the agent's lifespan runs the HTTPS check **before** the
   first relay connect. An outdated agent self-heals during cold boot; the relay
   client is not started on this run, and the supervisor respawns into the
   freshly-staged release via the same exit-75 path the in-band updater uses.
2. **Protocol-incompatible recovery (close-code 4002)** — the relay client's
   connect loop fires a `protocol_incompatible` callback that re-runs the HTTPS
   check with `force=True`. It prefers the `manifest_url` hint from the
   rejection payload over the env-derived URL but treats it as informational
   only — the signature is the trust anchor either way.
3. **Periodic poll** — a 60-minute background task (`run_periodic_check_loop`)
   against the env-derived URL catches manifests the relay broadcast missed
   (queue saturation, restart races). Failures are logged and the loop
   continues.

The bootstrap is gated by the same trust key as the relay path — an
install without `<prefix>/trust/central_server.pub` runs with the
auto-updater disabled, and both channels stay silent (fail-closed).

**Policy.** When bumping `PROTOCOL_VERSION`, confirm that every deployed
agent in the support window already speaks the HTTPS bootstrap (every
release at or after `agent-v0.2.5`). An agent that pre-dates the bootstrap
is stranded by any incompatible bump — its only recovery is a manual
re-install. See [PROTOCOL.md → How to bump](../PROTOCOL.md) for the
release-checklist item.

### Forced update (operator escape hatch)

```bash
MOBAIDE_AGENT_MANIFEST_URL=https://api.mobaide.com/api/v1/agent/manifest.json \
  /opt/mobaide/releases/$(cat /opt/mobaide/current_version)/venv/bin/python \
  -m mobaide update
```

`mobaide-agent update` skips activity-awareness and applies the manifest if a
higher version is available. It prints one line for the outcome. Add
`--allow-downgrade` to accept the same or an older version. Exit codes:

| Code | Meaning |
|------|---------|
| `0` | Nothing to install: already on this version, or the published version is not higher. |
| `75` | A release was installed. It starts at the next restart of the agent. |
| `2` | The signature, hash or install checks failed (fail-closed), or the manifest has no version. |
| `3` | Cannot read the manifest at the URL, or no public key configured. |
| `4` | Active sessions; deferred. (Use `--force` is implied via this CLI; this code surfaces only when `force=False` callers invoke the underlying API.) |

## Installing the agent (end users)

Linux (requires sudo to write `/etc/systemd/system/` and resolve `$SUDO_USER`):

```bash
curl -fsSL https://get.mobaide.com/install.sh | sudo bash
```

macOS (runs as the invoking user; no sudo required):

```bash
curl -fsSL https://get.mobaide.com/install.sh | bash
```

Windows (self-elevates via UAC if launched from a normal PowerShell — no need to "Run as Administrator" first):

```powershell
irm https://get.mobaide.com/install.ps1 | iex
```

Both scripts are auto-published from `deploy/` to the root of the
`gh-pages` branch (the actual GitHub Pages source for
`get.mobaide.com`) by `publish-gh-pages.yml` — see
[release-publishing.md](release-publishing.md) for the runbook. They:

1. Detect the OS and locate / create `<prefix>` (`/opt/mobaide`,
   `/usr/local/mobaide`, or `%ProgramFiles%\MobaideAgent`). `install.sh` also
   resolves the user that the agent runs as, before any download:
   * **Linux** — `MOBAIDE_RUN_AS_USER` → `$SUDO_USER`. The agent never runs as
     root. A root login has no `$SUDO_USER`, so there the script stops and asks
     for the user:
     `curl -fsSL https://get.mobaide.com/install.sh | MOBAIDE_RUN_AS_USER=<user> bash`.
   * **macOS** — `MOBAIDE_RUN_AS_USER` → `$SUDO_USER` → the invoking user, or
     the console owner in a root shell.
2. Pull the manifest from
   `https://api.mobaide.com/api/v1/agent/manifest.json` (override via
   `MOBAIDE_AGENT_MANIFEST_URL`).
3. Choose the manifest-signing public key: the constant in the script, or
   `MOBAIDE_AGENT_TRUST_KEY_B64` if set. Verify the manifest signature against
   it. Only then pin the key at `<prefix>/trust/central_server.pub`. The install
   fails-closed if the signature does not verify — never silently ships an
   install whose auto-updater can't verify rollouts.
4. **(macOS and Linux, before venv creation)** Pick the Python. Use a suitable
   `python3` on PATH (64-bit, 3.12+, x86-64/ARM64; on macOS not Apple's
   `/usr/bin/python3` placeholder without the Command Line Tools). Otherwise
   download python-build-standalone CPython 3.13.18 (build 20261124,
   `install_only_stripped`, the builds uv installs) for the host CPU and libc,
   check its SHA-256 pinned in the script, and unpack it into
   `<prefix>/python/cpython-3.13.18+20261124`. The release venvs, and the
   auto-updater's later venvs, run on it. A root run always downloads and checks
   it again; a non-root run reuses it. After staging, the script removes
   managed Pythons that no release venv uses. The auto-updater moves the agent
   to a newer build that a signed manifest names (see
   [Managed Python updates](#managed-python-updates)). Set
   `MOBAIDE_AGENT_SKIP_PYTHON_INSTALL` (any non-empty value) to stop instead
   when no suitable `python3` exists. `MOBAIDE_AGENT_PYTHON_MIRROR` points the
   download at a copy of the release assets (`https://`, `file://` or an
   absolute path); the SHA-256 check still applies. The pin must stay inside
   `LOCK_PYTHON_VERSIONS` and `LOCK_TARGET_PLATFORMS` of
   `deploy/prod/release_agent.py`.

   **(Linux only)** Verify that `python3 -c 'import ensurepip'`
   succeeds. If it does not (common on stock Debian/Ubuntu), auto-install
   `python${version}-venv` via the detected package manager (`apt-get`,
   `dnf`/`yum`, `pacman`, `zypper`, or `apk`). Non-root user-prefix installs
   print a distro-aware error instead of attempting a privileged install.

**4a. (Windows only, before venv creation)** Auto-elevate via UAC if the
current PowerShell is not elevated — required for the Scheduled Task
registration and `%ProgramFiles%\MobaideAgent` writes. Then pick the Python:
an agent that already runs on its own Python keeps it. Otherwise use a 64-bit
Python 3.13 or newer on PATH (`py`, `python`, `python3`; not the Microsoft
Store alias). Python 3.12 does not qualify, because it has had no Windows
builds, so no CPython or OpenSSL fixes, since 3.12.10. Without one, download
python-build-standalone CPython 3.13.18 (build 20261124,
`install_only_stripped`) for the computer's CPU (`x86_64-pc-windows-msvc` or
`aarch64-pc-windows-msvc`, read from the registry so an emulated x64
PowerShell on ARM64 gets the ARM64 build), check its SHA-256 pinned in the
script, unpack it with the `tar.exe` of the Windows system directory and move it into
`<prefix>\python\cpython-3.13.18+20261124`. A complete tree of the pinned build
is reused. A failed download or a wrong SHA-256 stops the install with a
message. The auto-updater moves the agent to a newer build that a signed
manifest names (see [Managed Python updates](#managed-python-updates)).
`MOBAIDE_AGENT_PYTHON_MIRROR` (an `https://` or `file://` URL) points the
download at a copy of the release assets. Set
`MOBAIDE_AGENT_SKIP_PYTHON_INSTALL=1` to opt out (`install.sh` honours the same
variable): the installer then requires a Python 3.12+ on PATH (CI /
locked-down hosts). Under `irm | iex`
the elevation re-launch re-fetches the installer from
`MOBAIDE_AGENT_INSTALL_URL`.

   On Linux, a `python3` of 3.15 or later needs glibc 2.39 or newer. The
   installer ignores such a Python on an older glibc and uses its managed
   Python instead (musl is not affected).

   The agent needs 64-bit Python on an x86-64 or ARM64 computer: the
   dependency lock has binary packages for those only. `install.sh` and
   `install.ps1` ask the Python they found and stop with a message
   otherwise (a 32-bit Python, also on a 64-bit kernel, or another CPU).
   `install.sh` skips an unsuitable `python3` and downloads its managed Python
   instead; `install.ps1` does the same for an unsuitable Python on PATH or one
   older than 3.13 (with `MOBAIDE_AGENT_SKIP_PYTHON_INSTALL` it stops instead).

   On macOS, the agent needs macOS 11 or newer: the dependency lock has no
   binary packages for older versions. `install.sh` checks this first and
   stops with a message.

5. Download tarball + wheel, verify sha256s, extract under
   `<prefix>/releases/<version>/`, install the wheel into a fresh venv. When
   the manifest has `dependency_lock_sha256`, the script checks
   `requirements.lock` from the tarball and installs with
   `pip install --require-hashes --only-binary :all:`. The script refuses a
   release without `dependency_lock_sha256`, and a signed release below
   the minimum agent version (0.3.38). If the host Python has no `cryptography`,
   the manifest check uses a venv with cryptography 46.0.3, cffi 2.1.1 and
   pycparser 3.12, installed from a hash-pinned list embedded in the script. A host
   Python that already has `cryptography` is used as it is.
   On Windows, reinstalling the installed version first stops the agent and every
   process running from the prefix (Windows cannot move a release dir whose
   executables are running); the previous release is restarted if staging then
   fails. Service registration (step 8) stops leftover prefix processes too.
6. Atomically pin `<prefix>/current_version`.
7. Generate `<prefix>/mobaide_agent/.env` via `python -m mobaide.agent.config init-env` — writes a random `JWT_SECRET_KEY` and prefills `RELAY_SERVER_URL=wss://mobaide.com`.
   - On Windows, the path the pre-elevation `Find-ClaudeBinary` helper located
     for `claude.cmd` is forwarded via `MOBAIDE_AGENT_CLAUDE_BIN_HINT` and
     written as `MOBAIDE_CLAUDE_BIN`. The optional Codex and Antigravity CLIs
     work the same way (`Find-CodexBinary` → `MOBAIDE_AGENT_CODEX_BIN_HINT` →
     `MOBAIDE_CODEX_BIN`; `Find-AgyBinary` → `MOBAIDE_AGENT_AGY_BIN_HINT` →
     `MOBAIDE_AGY_BIN`); a miss is silent.
   - The optional GitHub Copilot CLI: `Find-CopilotBinary` →
     `MOBAIDE_AGENT_COPILOT_BIN_HINT` → `MOBAIDE_COPILOT_BIN`. The installer
     writes this key with `set-env` after `init-env`, not with an `init-env`
     argument, so it also works with an agent release that is older than
     Copilot support.
   - The optional Cursor CLI: `Find-CursorBinary` →
     `MOBAIDE_AGENT_CURSOR_BIN_HINT` → `MOBAIDE_CURSOR_BIN` (`Set-CursorBinIfMissing`).
     The installer writes this key with `set-env` after `init-env`, the same
     way as Copilot.
   - The optional Junie CLI: `Find-JunieBinary` →
     `MOBAIDE_AGENT_JUNIE_BIN_HINT` → `MOBAIDE_JUNIE_BIN` (set with `set-env`,
     the same way as Cursor).
   - The optional Pi CLI works the same way: `Find-PiBinary` (PATH,
     `%USERPROFILE%\.pi\agent\bin\pi.cmd`, npm folders) →
     `MOBAIDE_AGENT_PI_BIN_HINT` → `MOBAIDE_PI_BIN`, written with `set-env`.
   - Re-running never overwrites an already-paired `.env` (pass `--force` to
     regenerate; paired credentials are preserved regardless).
8. Register the service:
   * **Linux** — write `/etc/systemd/system/mobaide-agent.service`,
     `daemon-reload`, `enable`, `restart`. The unit runs as the user from
     step 1 (not a `mobaide` system account), uses `ProtectSystem=strict` with
     `ReadWritePaths=$HOME /opt/mobaide`, and sets `RestartForceExitStatus=75`.
   * **macOS** — `chown` the prefix to the user from step 1, write
     `~/Library/LaunchAgents/com.mobaide.agent.plist`, and load it into the
     user's GUI domain via `launchctl bootstrap gui/<uid>` (run with
     `launchctl asuser` from root), falling back to a legacy `launchctl load`
     on headless hosts. The agent runs as the GUI user, not root.
   * **Windows** — download `windows_launcher.py` from
     `https://get.mobaide.com/windows_launcher.py` (override via
     `MOBAIDE_AGENT_WINDOWS_LAUNCHER_URL`) into
     `<prefix>\svc\mobaide_launcher.py`, then register a per-user
     Scheduled Task named `MobaideAgent` that runs it with `pythonw.exe`
     (on the agent's own Python, the one of `<prefix>\svc\runtime`), pinned
     to `$env:USERNAME` with
     `-LogonType Interactive` and `-AtLogOn`. The supervisor starts the
     launcher again on exit code 75, which covers updates and agent crashes;
     Task Scheduler's `-RestartCount` / `-RestartInterval` is only a backstop
     for a task that fails to start.

Re-running an install script is idempotent: a higher-versioned manifest stages
into a sibling `releases/<version>/` and re-pins the pointer, so the same
one-liner is also the operator-driven upgrade path.

### Trust-key bootstrap

The first install needs the public key that signs every manifest. Two paths:

1. **Built-in key (default):** `install.sh` and `install.ps1` carry the release
   public key as a constant (`MOBAIDE_RELEASE_PUBLIC_KEY_B64` /
   `$Script:ReleasePublicKeyB64`). Nothing fetches the key from the server.
   `release_agent.py` checks that the scripts at the release tag contain the
   public half of the signing key.
2. **Operator-pinned via env var (self-hosted release pipeline):**
   ```bash
   curl -fsSL https://get.mobaide.com/install.sh \
     | sudo MOBAIDE_AGENT_TRUST_KEY_B64=<base64> bash
   ```
   The variable overrides the built-in key. Use it when you sign releases with
   your own key.

The script writes `<prefix>/trust/central_server.pub` only **after** the manifest
signature verified. A key that does not verify the manifest never replaces the
key of an existing install. If the signature does not verify, the script stops
and its message names `MOBAIDE_AGENT_TRUST_KEY_B64`. There is no "skip
signature verification" branch.

**Repair.** The `mobaide-agent fetch-trust-key` verb is gone. To restore a
missing or wrong key file, run the installer again.

Both scripts set `PYTHONSAFEPATH=1` while they run, so Python does not import
modules from the current directory.

The installers keep the earlier manifest URL hardening: user-info in the
manifest URL is rejected, and cleartext `http://` is refused by default. Set
`MOBAIDE_AGENT_ALLOW_INSECURE_TRUST_KEY_FETCH=1` to allow it on a trusted local
network. The key value is validated as a 32-byte Ed25519 public key before any
file lands on disk.

### Trust data from the manifest

A manifest whose signature verified can carry a `trust` object. The agent
stores it at `<prefix>/trust/manifest_trust.json` (in memory when the folder is
read-only). The updater records it only when the manifest version is not lower
than the running version.

* `release_public_keys` are add-only (at most 4). The updater accepts a manifest
  signed by the pinned key or by any of them.
* `relay_pairing_public_keys` are replaced by the newest manifest, ordered by
  the signed `released_at`. An older or equal `released_at` is ignored.
* Before pairing, an agent has no updater. `pair` and `pair-qr --wait`
  fetch the signed manifest over HTTPS, verify it and record its trust data.
  The pairing monitor does the same at most every 15 minutes (every 60 seconds
  after a failed fetch). The agent then accepts a pairing push signed only by a relay pairing key in
  the trust data. The pinned release key is not accepted for the push. With no
  pairing key known, `pair` and `pair-qr` exit 7, and the monitor shows no QR.

## Android update flows

The Android client has four distinct update paths that work together:

* **Pre-flight version gate** — `MainActivity.onResume` triggers
  `VersionGateRepository.probe()`. On `Incompatible`, the navigation graph is
  replaced with `IncompatibleServerScreen` until the user installs a new app
  build. Tunnel close code `4002` reaches the same screen via the
  `onIncompatibleServer` callback, in case the gate races a server upgrade.
* **Flexible Play in-app update** — `InAppUpdateManager.checkForUpdate()` runs
  every `Activity.onResume`, except within 60 s of a Play in-app review card
  launch (see [in-app-review.md](in-app-review.md)). When Play Core reports an
  update and the build allows the flexible flow, the user gets a non-blocking
  download prompt, once per version and app process, and again after a failed
  download. Play does not install the download by itself: when it is complete,
  and on each return of the app to the foreground after that, a snackbar offers
  "Restart", which installs it. Failures are silent.
* **Immediate Play in-app update** — `InAppUpdateManager.requestImmediateUpdate()`
  is reserved for recovery from `IncompatibleServerScreen` and runs
  automatically on screen entry. Sideloaded builds silently no-op and the user
  falls back to the screen's Play Store deep-link button. The server-side gate
  stays authoritative: if Play reports nothing, the user stays on the upgrade
  screen.
* **Agent-outdated banner** — `AgentVersionMonitor` fetches `GET /api/version`
  from the authenticated agent (proxied through `central_server`) and compares
  `server_version` (running agent) with `latest_agent_version` (manifest
  pointer the agent received over its relay). The agent reports
  `latest_agent_version` only when it is higher than the running version
  (`null` otherwise), because the updater installs only a higher version.
  Mismatch → `SessionListScreen`
  renders `AgentOutdatedBanner`. The result belongs to one computer: a switch
  to another computer clears the banner until that computer's probe answers,
  and a late answer from the previous computer is dropped. Dismissing the
  banner only hides the prompt; the agent's staged-binary updater still
  installs silently once idle. The banner's "Install now" CTA hits `POST /api/agent/update/force_now` on the
  agent, which routes through `StagedBinaryUpdater.force_update_now` to skip
  the idle deferral.

## Protocol-integrity CI gate

`protocol-integrity.yml` runs on every push and PR to `main`:

1. Runs `tests/test_protocol_integrity.py` under pytest: (a) asserts that the
   two `envelope.py` copies agree on `PROTOCOL_VERSION`,
   `MIN_CLIENT_PROTOCOL_VERSION`, `SUPPORTED_PROTOCOL_VERSIONS`,
   `PROTOCOL_INCOMPATIBLE_CLOSE_CODE`, and the channel-type constants;
   (b) compares the live wire shape against `tests/protocol_golden.json`. Any
   handshake-shape change **must** update the golden file in the same commit.
2. **Client constants check:** asserts that `APP_PROTOCOL_VERSION` in
   `ios/Config/Protocol.xcconfig` and in `web/src/api/bootstrap.ts` equals the
   `buildConfigField` value in `android/app/build.gradle.kts`, so a proto bump
   that misses `ios/` or `web/` fails here. `MIN_SERVER_PROTOCOL_VERSION` stays
   an iOS↔Android comparison; the web version gate has no client-side floor.
3. **Diff guard (PR-only):** a PR that modifies one of the two `envelope.py`
   files must modify the other.
4. **Web protocol fixtures** (separate `web-protocol-fixtures` job, Node 22):
   `npm ci` + `npm run test:protocol` in `web/` runs the TypeScript arm of the
   `tests/protocol_fixtures/` goldens (the same files the iOS tests read) and
   the `web/src/securechannel` tests and
   fails when a new fixture file is neither asserted by a web test nor assigned
   an owning milestone.

   The other two arms are CI-gated too: `ios-build.yml` runs the Swift suite
   on PRs that touch `ios/` or `tests/protocol_fixtures/`, and the `android`
   job of `unit-tests.yml` runs the Kotlin suite on every PR. It reads every
   fixture file, and `ProtocolFixtureCoverageTest` fails when one is neither
   covered nor deferred with a reason. This job is still the only arm that runs on every PR with no
   paths filter, so keep the load-bearing assertion in the TypeScript arm.

This is the safety net that lets the two component packages duplicate
`envelope.py` (a deliberate constraint — the two packages are independent
deployables and cannot share runtime code) without going out of sync.

## End-to-end auto-update verification

`tests/test_e2e_autoupdate.py` runs the release pipeline in one in-process
pytest run: a signed synthetic agent v0.2.0 manifest is POSTed to
`/api/internal/agent_manifest`, served at `GET /api/v1/agent/manifest.json`, and
applied by `StagedBinaryUpdater.consider_manifest()` (stubbed installer), which
stages the release and atomically swaps `current_version`. A corrupted tarball
sha256 makes the updater return `signature_failed` and leave `current_version`
untouched (fail-closed); an invalid `X-Release-Token` returns 401 without
persisting.

`.github/workflows/e2e-update.yml` runs it on every PR and on push to `main`
(5-minute timeout). Real supervisor behaviour (systemd / launchd / Scheduled
Task) is not exercised here; see `mobaide_agent/tests/test_launcher_rollback.py`,
`tests/e2e/test_e2e_windows_supervisor.py` (the real Windows supervisor and
launcher, without Task Scheduler) and the install scripts' own integration tests.

## See also

* [PROTOCOL.md](../PROTOCOL.md) — wire-contract version history and the
  step-by-step procedure for bumping `protocol_version`.
* [docs/deployment.md](deployment.md) — full deployment guide for both the
  central server and per-machine agents (legacy from-source layout, new
  versioned `releases/<v>/` layout, troubleshooting checklist).
* [docs/release-publishing.md](release-publishing.md) — install-script
  publishing pipeline (`deploy/` → `gh-pages` → `get.mobaide.com`) and
  the manual gh-pages sync runbook.
* `android/CHANGELOG.md`, `mobaide_agent/CHANGELOG.md`,
  `central_server/CHANGELOG.md` — per-tag release notes.
