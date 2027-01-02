"""Staged-binary auto-updater for ``mobaide_agent``.

State machine
-------------

    +---------------+   manifest    +-----------------+
    |  Idle (Run)   |  ----------> |  Verify         |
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
                                  |  Stage release  |  releases/<v>/
                                  +-----------------+
                                          |
                                          v
                                  +-----------------+
                                  |  Swap pointer   |  current_version
                                  +-----------------+
                                          |
                                          v
                                  +-----------------+
                                  |  Exit code 75   |  supervisor reboot
                                  +-----------------+

* ``current_version`` swap is atomic via ``os.replace``.
* The previous release dir is retained as a rollback target; the launcher
  GCs releases older than the retained set (current + rollback target) on
  its next boot (``mobaide.launcher._prune_old_releases``).
* Activity-awareness: the updater queries ``SessionManager.list_sessions()``
  and defers while a session blocks it (``SessionInfo.blocks_update``; an idle
  chat that comes back after the restart does not). A deferred release is kept
  and tried again once the agent has stayed idle for
  ``IDLE_RECHECK_SECONDS * IDLE_CHECKS_BEFORE_RETRY``, so the end of the last
  blocking session installs it without waiting for the next manifest delivery.
* Signature verification is fail-closed: a malformed or invalid signature
  rejects the manifest and the agent stays on the current version.
* Forward-only: the version inside the signed body must be higher than the
  running version, so a replayed older manifest is refused.
* Rolled-back release: after a crash-loop rollback the launcher writes the
  failing version to ``<prefix>/rolled_back_from``. The automatic paths do not
  stage that exact version again, so the rollback holds while the manifest
  still names it; a higher version installs as usual and deletes that release
  and the record (the record stays when that release cannot be disabled).
* Dependencies install only at the versions and hashes of the lock file
  that the signed manifest names.
* Managed Python: an agent that runs on the CPython that ``deploy/install.sh``
  or ``deploy/install.ps1`` put under ``<prefix>/python`` builds the new
  release on the newer build the signed manifest names (``managed_python``),
  after a SHA-256 check of the download. Older releases keep their own tree for
  rollback, and the launcher removes a tree once no venv uses it. Any other
  Python is kept.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import platform
import posixpath
import re
import shutil
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import mobaide._http as _http
from mobaide.agent._env_writer import env_path_for_prefix, parse_env_file
from mobaide.agent.install_paths import RELEASE_SENTINEL, is_release_complete
from mobaide.agent.trust_store import (
    record_manifest_trust,
    release_verification_keys,
)
from mobaide.manifest_signing import (
    ManifestSignatureError,
    verify_signature_any,
)


logger = logging.getLogger(__name__)


# Exit code requested by the updater when a swap has happened. Linux
# ``RestartForceExitStatus=75`` and the Windows supervisor
# (``deploy/windows_launcher.py``) both interpret this as "please bring me
# back up", so the launcher boots into the freshly-staged release on the next
# start. The running agent requests it through ``mobaide.agent.restart``.
EXIT_RESTART_REQUESTED = 75

# A deferred release is tried again after this many idle checks in a row,
# one check every IDLE_RECHECK_SECONDS. Two checks give a person who closes
# a session and opens the next one a minute before the agent restarts.
IDLE_RECHECK_SECONDS = 60
IDLE_CHECKS_BEFORE_RETRY = 2

# A release that failed to install is tried again after this wait, doubled
# after each further failure up to the maximum. "Install now" and the command
# at the computer skip the wait. Without it, a release that cannot install on
# this computer would be downloaded again at every manifest delivery.
STAGE_RETRY_BASE_SECONDS = 15 * 60
STAGE_RETRY_MAX_SECONDS = 24 * 60 * 60

# Log a WARN if a single update has been deferred for longer than this.
LONG_DEFER_WARN_SECONDS = 24 * 60 * 60

# A ``.staging-*`` / ``.old-*`` scratch dir older than this is treated as a
# crashed-stage leftover safe to GC even if its pid is not this process's — a
# concurrent in-flight stage uses a fresh mtime, so it is never swept.
_STALE_SCRATCH_SECONDS = 24 * 60 * 60

# Suppress the transient console window every ``python -m venv`` and
# ``pip install`` would otherwise pop into the user's session. The agent
# runs under ``pythonw.exe`` via the Scheduled Task (no parent console),
# so a default ``subprocess.run`` of a console-mode child creates a fresh
# console for the child. ``CREATE_NO_WINDOW`` suppresses that while
# preserving ``capture_output=True``'s stdio inheritance.
_WINDOWS_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

# Hash-pinned pip requirements file at the root of the release tarball. The
# signed manifest names its SHA-256 in ``dependency_lock_sha256``.
DEPENDENCY_LOCK_NAME = "requirements.lock"
_SHA256_HEX_RE = re.compile(r"[0-9a-f]{64}")

# The agent's own CPython (python-build-standalone) lives in
# <prefix>/python/cpython-<version>+<build>. The download source, the
# archive name and the ".installed" marker match install_managed_python in
# deploy/install.sh and Install-ManagedPython in deploy/install.ps1;
# MOBAIDE_AGENT_PYTHON_MIRROR has the same meaning there.
MANAGED_PYTHON_MIRROR_ENV = "MOBAIDE_AGENT_PYTHON_MIRROR"
MANAGED_PYTHON_DEFAULT_MIRROR = (
    "https://github.com/astral-sh/python-build-standalone/releases/download"
)
MANAGED_PYTHON_MARKER = ".installed"
_MANAGED_PYTHON_VERSION_RE = re.compile(r"\d+\.\d+\.\d+")
_MANAGED_PYTHON_BUILD_RE = re.compile(r"\d{8}")
_MANAGED_PYTHON_NAME_RE = re.compile(r"cpython-(\d+\.\d+\.\d+)\+(\d{8})")
# A download that is still running after this long fails, so a trickling
# peer cannot hold the update lock (and the relay reader that awaits the
# stage) for hours. The check runs between socket reads, and each read waits
# at most the 120 s socket timeout.
DOWNLOAD_DEADLINE_SECONDS = 15 * 60
# The archives are 25 to 40 MB. A source that sends more stops here, before
# the SHA-256 check, so it cannot fill the disk.
MANAGED_PYTHON_MAX_BYTES = 256 * 1024 * 1024
_MANAGED_PYTHON_ARCH = {
    "x86_64": "x86_64",
    "amd64": "x86_64",
    "arm64": "aarch64",
    "aarch64": "aarch64",
}
_MANAGED_PYTHON_WINDOWS_ARCH = {"win-amd64": "x86_64", "win-arm64": "aarch64"}


def _install_env() -> dict[str, str]:
    """Environment for the venv and pip children: they must not import
    modules from the directory the agent or the CLI was started in."""
    return {**os.environ, "PYTHONSAFEPATH": "1"}


def _version_tuple(version: str) -> tuple[int, ...]:
    """Leading numeric ``X.Y.Z`` components of a version string.

    Strips PEP 440 build/pre-release metadata (``+local``, ``-rc1``) and stops
    at the first non-numeric component, returning ``()`` when nothing parses.
    Deliberately separate from the import-isolated ``launcher._parse_version``
    (which the launcher keeps dependency-free and which only ranks clean
    on-disk ``X.Y.Z`` release-dir names) — do not unify them.
    """
    core = version.split("+", 1)[0].split("-", 1)[0]
    parts: list[int] = []
    for component in core.split("."):
        if component.isdigit():
            parts.append(int(component))
        else:
            break
    return tuple(parts)


def _is_version_newer(candidate: str, current: str) -> bool:
    """Return True only when ``candidate`` is strictly newer than ``current``.

    Conservative: returns False when either version is unparseable, so a
    malformed manifest version never drives a destructive downgrade-style
    stage on the non-forced auto-update path.
    """
    cand = _version_tuple(candidate)
    cur = _version_tuple(current)
    if not cand or not cur:
        return False
    return cand > cur


def version_at_least(candidate: str, current: str) -> bool:
    """True when both versions parse and ``candidate`` is not older than ``current``."""
    cand = _version_tuple(candidate)
    cur = _version_tuple(current)
    return bool(cand) and bool(cur) and cand >= cur


def newer_version(candidate: object, current: str) -> str | None:
    """``candidate`` when it is a higher version than ``current``, else None.

    The apps offer "Install now" for this version. The updater installs only
    a higher version, so a published version that is the same or lower (an
    older manifest published again) must not be offered.
    """
    if isinstance(candidate, str) and _is_version_newer(candidate, current):
        return candidate
    return None


def _release_venv_python(release_dir: Path) -> Path:
    """Path to a release dir's venv interpreter (``Scripts`` on Windows).

    Mirrors ``mobaide.launcher._resolve_python`` — the interpreter the
    supervisor execs — so the updater can verify a staged release is runnable
    before swapping it into ``releases/<v>``.
    """
    if sys.platform == "win32":
        return release_dir / "venv" / "Scripts" / "python.exe"
    return release_dir / "venv" / "bin" / "python"


# Allowlist for manifest versions used as a ``releases/<v>`` path component.
# Mirrors the ``install.sh`` ``stage_release`` charset guard so the two
# manifest->filesystem boundaries agree on what is safe.
_SAFE_VERSION_RE = re.compile(r"[0-9A-Za-z.+_-]+")


def _assert_safe_version(version: str) -> None:
    """Reject a manifest version that could escape ``releases/`` as a path.

    Allowlist: a version may contain only ``[0-9A-Za-z.+_-]`` and may not be
    ``.`` / ``..``. This blocks path separators (``/``, ``\\``), the Windows
    drive marker (``:`` — a ``PureWindowsPath`` join with ``"z:evil"`` is
    *drive-relative* and drops the ``releases/`` anchor), NUL, and any other
    metacharacter by construction. ``version`` is Ed25519-verified, so this is
    defense-in-depth against a compromised / buggy signer; raised as
    ``ValueError`` so ``consider_manifest`` maps it to ``"signature_failed"``.
    """
    if (
        not version
        or version in (".", "..")
        or not _SAFE_VERSION_RE.fullmatch(version)
    ):
        raise ValueError(
            f"manifest version is not a safe path component: {version!r}"
        )


def _scratch_pid(name: str) -> int | None:
    """Trailing ``-<pid>`` of a ``.staging-<v>-<pid>`` / ``.old-<v>-<pid>`` name."""
    tail = name.rsplit("-", 1)[-1]
    return int(tail) if tail.isdigit() else None


def _is_stale_scratch(path: Path, now: float) -> bool:
    """True when ``path`` is older than the stale-scratch horizon."""
    try:
        return (now - path.stat().st_mtime) > _STALE_SCRATCH_SECONDS
    except OSError:
        return False


@dataclass(frozen=True)
class InstallLayout:
    """File-system layout the updater operates on."""

    prefix: Path

    @property
    def releases_dir(self) -> Path:
        return self.prefix / "releases"

    @property
    def current_version_file(self) -> Path:
        return self.prefix / "current_version"

    @property
    def trust_dir(self) -> Path:
        return self.prefix / "trust"

    @property
    def trust_public_key(self) -> Path:
        return self.trust_dir / "central_server.pub"

    @property
    def python_dir(self) -> Path:
        return self.prefix / "python"

    @property
    def rolled_back_from_file(self) -> Path:
        # Written by mobaide.launcher (ROLLED_BACK_FROM_NAME) after a
        # crash-loop rollback; one version string.
        return self.prefix / "rolled_back_from"

    @property
    def release_state_file(self) -> Path:
        # Shared with mobaide.launcher (RELEASE_STATE_FILE).
        return self.prefix / "run" / "release_state.json"


@dataclass(frozen=True)
class ManagedPython:
    """One python-build-standalone build for this computer's target triple."""

    version: str
    build: str
    triple: str
    sha256: str

    @property
    def name(self) -> str:
        return f"cpython-{self.version}+{self.build}"

    @property
    def rank(self) -> tuple[tuple[int, ...], int]:
        return _version_tuple(self.version), int(self.build)

    def url(self, mirror: str) -> str:
        return (
            f"{mirror.rstrip('/')}/{self.build}/"
            f"{self.name}-{self.triple}-install_only_stripped.tar.gz"
        )


def _is_link(path: Path) -> bool:
    """True for a symlink, and for a junction on Windows."""
    return path.is_symlink() or path.is_junction()


def _managed_python_interpreter(tree: Path) -> Path:
    """The interpreter of a python-build-standalone tree."""
    if sys.platform == "win32":
        return tree / "python.exe"
    return tree / "bin" / "python3"


def _running_managed_python(layout: InstallLayout) -> tuple[tuple[int, ...], int] | None:
    """Rank of the managed Python this process runs on, or None.

    None for any interpreter outside ``<prefix>/python``. A ``<prefix>/python``
    that is a symlink or a junction also gives None: the updater never
    follows it.
    """
    root = layout.python_dir
    try:
        if _is_link(root) or not root.is_dir():
            return None
        base = Path(sys.base_prefix).resolve(strict=True)
        if base.parent != root.resolve(strict=True):
            return None
    except OSError:
        return None
    match = _MANAGED_PYTHON_NAME_RE.fullmatch(base.name)
    if match is None:
        return None
    return _version_tuple(match.group(1)), int(match.group(2))


def _managed_python_triple() -> str | None:
    """This computer's python-build-standalone target triple.

    Mirrors ``managed_python_triple`` in deploy/install.sh and
    ``Get-ManagedPythonTriple`` in deploy/install.ps1. The CPU comes from the
    running interpreter, which is already the build the installer chose.
    """
    if sys.platform == "win32":
        # The build of the interpreter: Windows on ARM also runs x64 programs.
        arch = _MANAGED_PYTHON_WINDOWS_ARCH.get(sysconfig.get_platform())
        return f"{arch}-pc-windows-msvc" if arch else None
    arch = _MANAGED_PYTHON_ARCH.get(platform.machine().lower())
    if arch is None:
        return None
    if sys.platform == "darwin":
        return f"{arch}-apple-darwin"
    if not sys.platform.startswith("linux"):
        return None
    try:
        glibc = bool(os.confstr("CS_GNU_LIBC_VERSION"))
    except (ValueError, OSError):
        glibc = False
    if glibc:
        return f"{arch}-unknown-linux-gnu"
    if any(Path("/lib").glob("ld-musl-*")):
        return f"{arch}-unknown-linux-musl"
    return None


def _managed_python_to_install(
    manifest_body: dict[str, Any], layout: InstallLayout
) -> ManagedPython | None:
    """The managed Python the new release must run on, when it is newer.

    None keeps the running interpreter: an agent not on the managed Python, a
    manifest without ``managed_python``, no build for this computer, or a
    build that is not newer than the running one. A malformed pin raises
    ``ValueError`` before any download.
    """
    current = _running_managed_python(layout)
    if current is None:
        return None
    pin = manifest_body.get("managed_python")
    if pin is None:
        return None
    if not isinstance(pin, dict):
        raise ValueError("manifest managed_python is not an object")
    version, build, hashes = pin.get("version"), pin.get("build"), pin.get("sha256")
    if not (
        isinstance(version, str)
        and _MANAGED_PYTHON_VERSION_RE.fullmatch(version)
        and isinstance(build, str)
        and _MANAGED_PYTHON_BUILD_RE.fullmatch(build)
        and isinstance(hashes, dict)
    ):
        raise ValueError(f"manifest managed_python is malformed: {pin!r}")
    triple = _managed_python_triple()
    sha = hashes.get(triple) if triple is not None else None
    if triple is None or sha is None:
        logger.warning(
            "updater.managed_python_no_build triple=%s python=%s+%s",
            triple, version, build,
        )
        return None
    if not isinstance(sha, str) or not _SHA256_HEX_RE.fullmatch(sha.lower()):
        raise ValueError(f"manifest managed_python sha256 for {triple} is malformed")
    candidate = ManagedPython(version, build, triple, sha.lower())
    if candidate.rank <= current:
        return None
    return candidate


def _managed_python_mirrors(env_file: Path | None = None) -> list[str]:
    """Download sources for a managed Python, in order.

    ``MOBAIDE_AGENT_PYTHON_MIRROR`` from the agent's environment first
    (install.sh puts a non-default one into the service), else from
    ``env_file`` (install.ps1 writes it into the agent's ``.env``, which the
    Scheduled Task does not load into the environment), then the default
    source, so a mirror that went away does not stop updates.
    """
    configured = os.environ.get(MANAGED_PYTHON_MIRROR_ENV, "").strip()
    if not configured and env_file is not None:
        try:
            configured = parse_env_file(env_file).get(MANAGED_PYTHON_MIRROR_ENV, "").strip()
        except (OSError, ValueError):
            configured = ""
    default = MANAGED_PYTHON_DEFAULT_MIRROR
    if not configured or configured.rstrip("/") == default:
        return [default]
    try:
        netloc = urllib.parse.urlsplit(configured).netloc
    except ValueError:
        reason = "malformed_url"
    else:
        # urllib cannot send URL credentials, and the URL goes to the log.
        reason = "credentials_in_url" if "@" in netloc else None
    if reason is not None:
        logger.warning(
            "updater.managed_python_mirror_ignored env=%s reason=%s",
            MANAGED_PYTHON_MIRROR_ENV, reason,
        )
        return [default]
    return [configured, default]


def _check_managed_python(interpreter: Path) -> None:
    """Fail unless ``interpreter`` runs and can build a venv with pip."""
    subprocess.run(
        [str(interpreter), "-I", "-c", "import ensurepip, ssl, venv"],
        check=True,
        capture_output=True,
        timeout=120,
        creationflags=_WINDOWS_NO_WINDOW,
        env=_install_env(),
    )


def _is_managed_python_complete(tree: Path) -> bool:
    if _is_link(tree) or not (tree / MANAGED_PYTHON_MARKER).is_file():
        return False
    try:
        _check_managed_python(_managed_python_interpreter(tree))
    except (OSError, subprocess.SubprocessError):
        return False
    return True


def _local_path(url: str) -> Path:
    """The file a ``file://`` URL or a bare path names.

    On Windows a URL is read as install.ps1 reads it (``[System.Uri]``), so
    ``file:///C:/m/x``, ``file://server/share/x`` and ``file://C:\\m\\x`` work.
    Elsewhere ``file:///srv/m/x`` is percent-decoded and ``file://<path>`` is
    taken as written.
    """
    if not url.startswith("file://"):
        return Path(url)
    if sys.platform == "win32":
        return Path(urllib.request.url2pathname(url.removeprefix("file:")))
    rest = url.removeprefix("file://")
    return Path(urllib.parse.unquote(rest) if rest.startswith("/") else rest)


def _wheel_basename_from_url(url: str) -> str:
    """Return the canonical wheel filename from a manifest ``wheel_url``.

    pip 25.2+ enforces PEP 427 wheel-filename validation
    (``name-version-pyver-abi-platform.whl`` ⇒ ≥4 dashes in the stem). The
    release workflow always emits a compliant URL, so deriving the basename
    from the URL gives pip the filename it needs. A non-compliant URL is
    rejected fail-closed before any download begins.

    ``file://`` URLs go through ``_local_path``, as in ``_download_to``,
    because ``urlparse`` routes Windows paths like ``file://C:\\…\\foo.whl``
    entirely into ``netloc`` (no forward slashes ⇒ empty ``path``).
    """
    if url.startswith("file://"):
        name = _local_path(url).name
    else:
        name = posixpath.basename(urllib.parse.urlparse(url).path)
    # Reject path-separator characters surviving in the basename: a
    # `posixpath`-derived basename leaves Windows backslashes literal, so a
    # crafted `wheel_url` like `https://.../legit/..\..\evil-1-2-3-4.whl`
    # would otherwise pass the PEP 427 shape check below and `Path(tmpdir) /
    # name` would resolve outside ``tmpdir`` on Windows.
    if any(ch in name for ch in ("/", "\\", "\x00")):
        raise ValueError(
            f"manifest wheel_url basename contains path-separator chars: {name!r} (from {url!r})"
        )
    if not name.endswith(".whl") or name.count("-") < 4:
        raise ValueError(
            f"manifest wheel_url has non-PEP427 filename: {name!r} (from {url!r})"
        )
    return name


class StagedBinaryUpdater:
    """Apply signed manifest rollouts via the staged-binary swap pattern."""

    def __init__(
        self,
        layout: InstallLayout,
        public_key_b64: str,
        session_manager: Any | None,
        *,
        current_version: str,
        venv_builder: Any | None = None,
        finalizer: Any | None = None,
        exit_func: Any | None = None,
        busy_probe: Callable[[], bool] | None = None,
        idle_recheck_seconds: float | None = None,
    ) -> None:
        self._layout = layout
        self._public_key_b64 = public_key_b64
        self._session_manager = session_manager
        self._current_version = current_version
        # Extra non-session work that must not be cut by a restart (an active
        # voice dictation); forced updates bypass it like they bypass sessions.
        self._busy_probe = busy_probe
        # Two-phase install: build the pip-less venv in staging (move-safe),
        # then finalize (pip + wheel) at the final path AFTER the swap so no
        # console-script shebang ever encodes the staging dir. Both phases are
        # injectable so tests can stub the subprocess work.
        self._venv_builder = venv_builder or _build_venv_without_pip
        self._finalizer = finalizer or _finalize_wheel_install
        self._exit_func = exit_func or sys.exit
        self._first_deferred_at: float | None = None
        # Set once a release is staged. The agent keeps running for its
        # graceful shutdown after asking for the restart, and a manifest that
        # arrives in that window must not stage the same release again.
        self._staged_version: str | None = None
        # Signature of the manifest whose release is installed but not switched
        # to: a session got busy during the install. The next try only switches.
        self._built_for: str | None = None
        # Signature of the last manifest whose trust data was recorded, so a
        # manifest that arrives again at every tunnel sign-in costs no file I/O.
        self._trust_recorded_for: str | None = None
        # Retry wait after a failed install: the signature of the manifest
        # that failed, how often, and the earliest time of the next try.
        self._stage_failed_for: str | None = None
        self._stage_failures = 0
        self._stage_retry_at = 0.0
        self._lock = asyncio.Lock()
        # The last deferred manifest and the task that installs it once the
        # agent is idle. None disables the task (the CLI and tests).
        self._idle_recheck_seconds = idle_recheck_seconds
        self._closed = False
        self._pending: tuple[dict[str, Any], str, str] | None = None
        self._skip_logged_for: str | None = None
        self._idle_retry_task: asyncio.Task[None] | None = None

    @property
    def current_version(self) -> str:
        return self._current_version

    async def consider_manifest(
        self,
        manifest_body: dict[str, Any],
        signature_b64: str,
        latest_version: str,
        *,
        force: bool = False,
        exit_after_stage: bool = True,
        allow_downgrade: bool = False,
        ignore_retry_wait: bool = False,
        ignore_rollback_record: bool = False,
    ) -> str:
        """Apply the manifest if appropriate.

        ``manifest_body`` is the full manifest dict (the same shape that was
        Ed25519-signed by the release pipeline). Delivered inline over the
        relay WebSocket — no HTTP fetch on this path.

        Returns one of:
            ``"no_change"`` — already on this version.
            ``"deferred"`` — busy session; will retry later.
            ``"staged"`` — release written + ``current_version`` swapped. When
            ``exit_after_stage`` is ``True`` (the default — used by the relay
            callback) ``self._exit_func`` is invoked with
            ``EXIT_RESTART_REQUESTED`` before the function returns. HTTP
            wrappers pass ``False`` so they can flush the response and then
            schedule the exit on the event loop; the CLI passes ``False`` to
            print its result line and return the code. A manifest for the version
            this updater already staged returns ``"staged"`` with no new work
            and no second exit call (the restart is still pending).
            ``"signature_failed"`` — fail-closed; agent stays on current. Also
            returned, with no new attempt, while a release that failed to
            install waits for its next try (``STAGE_RETRY_BASE_SECONDS``).

        ``force`` skips only the wait for idle sessions. ``ignore_retry_wait``
        skips the wait after a failed install: the paths a person starts
        ("Install now", the command at the computer) pass it, the automatic
        ones do not. Every decision uses
        the version inside the signed body: ``latest_version`` comes from the
        sender without a signature, so it never selects what is installed.
        Only ``allow_downgrade`` (the command at the computer) accepts a
        version that is not higher than the running one.

        The automatic paths return ``"no_change"`` for the version the launcher
        rolled back from after a crash loop; ``ignore_rollback_record`` ("Install
        now", the command at the computer) installs it anyway. Installing that
        version or a higher one deletes the record.
        """
        if not latest_version:
            return "no_change"
        if not isinstance(manifest_body, dict):
            logger.error(
                "updater.signature_failed: manifest body is not a dict (got %s)",
                type(manifest_body).__name__,
            )
            return "signature_failed"
        try:
            verify_signature_any(
                manifest_body,
                signature_b64,
                release_verification_keys(self._layout, self._public_key_b64),
            )
        except ManifestSignatureError as exc:
            logger.error("updater.signature_failed: %s", exc)
            return "signature_failed"

        target_version = str(manifest_body.get("version", ""))
        if not target_version:
            logger.warning("updater.manifest_missing_version")
            return "signature_failed"

        if signature_b64 != self._trust_recorded_for and version_at_least(
            target_version, self._current_version
        ):
            # On the event loop on purpose: one small file, and the tunnel
            # sign-in must not wait for a free thread of the shared pool.
            record_manifest_trust(self._layout, manifest_body)
            self._trust_recorded_for = signature_b64

        if target_version == self._staged_version:
            return "staged"
        if not allow_downgrade and not _is_version_newer(
            target_version, self._current_version
        ):
            self._first_deferred_at = None
            if target_version != self._current_version:
                logger.warning(
                    "updater.rollback_refused manifest=%s current=%s",
                    target_version, self._current_version,
                )
            return "no_change"

        rolled_back_from = self._read_rolled_back_from()
        if target_version == rolled_back_from and not ignore_rollback_record:
            self._first_deferred_at = None
            if self._skip_logged_for != target_version:
                logger.warning(
                    "updater.skip_rolled_back version=%s current=%s "
                    "(the launcher rolled back from it after a crash loop; "
                    "a higher release or \"Install now\" installs it)",
                    target_version, self._current_version,
                )
                self._skip_logged_for = target_version
            return "no_change"

        async with self._lock:
            # Re-check under the lock: a caller queued behind a stage of the
            # same release must not rebuild it while the restart is pending.
            if target_version == self._staged_version:
                return "staged"
            if (
                not ignore_retry_wait
                and signature_b64 == self._stage_failed_for
                and time.monotonic() < self._stage_retry_at
            ):
                return "signature_failed"
            if not force and not self._is_idle():
                self._note_deferred()
                self._keep_pending(manifest_body, signature_b64, latest_version)
                return "deferred"

            release_dir = self._layout.releases_dir / target_version
            if signature_b64 != self._built_for or not is_release_complete(release_dir):
                self._built_for = None
                try:
                    release_dir = await asyncio.to_thread(
                        self._stage_release, manifest_body, target_version
                    )
                except Exception as exc:
                    logger.error("updater.stage_failed version=%s: %s", target_version, exc)
                    self._first_deferred_at = None
                    self._note_stage_failure(signature_b64)
                    return "signature_failed"
                self._built_for = signature_b64
            rolled_back_release_gone = True
            if (
                rolled_back_from is not None
                and rolled_back_from != self._current_version
                and _is_version_newer(target_version, rolled_back_from)
            ):
                rolled_back_release_gone = await asyncio.to_thread(
                    self._remove_rolled_back_release, rolled_back_from
                )
            if not force and not self._is_idle():
                # The install took a minute or more, and an idle chat was open:
                # the user went on in it meanwhile.
                logger.info("updater.deferred_after_install version=%s", target_version)
                self._note_deferred()
                self._keep_pending(manifest_body, signature_b64, latest_version)
                return "deferred"
            self._first_deferred_at = None

            self._built_for = None
            try:
                await asyncio.to_thread(self._swap_pointer, target_version)
            except Exception as exc:
                logger.error(
                    "updater.swap_failed version=%s release_dir=%s: %s",
                    target_version, release_dir, exc,
                )
                shutil.rmtree(release_dir, ignore_errors=True)
                self._note_stage_failure(signature_b64)
                return "signature_failed"

            logger.info(
                "updater.staged from=%s to=%s release_dir=%s",
                self._current_version, target_version, release_dir,
            )
            self._staged_version = target_version
            self._pending = None
            if (
                rolled_back_from is not None
                and rolled_back_release_gone
                and version_at_least(target_version, rolled_back_from)
            ):
                self._clear_rolled_back_from()
            if exit_after_stage:
                self._exit_func(EXIT_RESTART_REQUESTED)
            return "staged"

    async def force_update_now(
        self,
        manifest_body: dict[str, Any],
        signature_b64: str,
        latest_version: str,
        *,
        exit_after_stage: bool = True,
    ) -> str:
        """User-triggered update: skips the wait for idle sessions and the wait
        after a failed install, not the version check."""
        return await self.consider_manifest(
            manifest_body,
            signature_b64,
            latest_version,
            force=True,
            exit_after_stage=exit_after_stage,
            ignore_retry_wait=True,
            ignore_rollback_record=True,
        )

    def _read_rolled_back_from(self) -> str | None:
        try:
            text = self._layout.rolled_back_from_file.read_text(encoding="utf-8")
        except OSError:
            return None
        return text.strip() or None

    def _remove_rolled_back_release(self, version: str) -> bool:
        """Delete the release that the launcher rolled back from.

        The launcher keeps the highest previous version as the rollback target.
        Once the record is gone it would keep this broken release and prune the
        working one.

        The interpreter is renamed away first. Windows cannot delete a file in
        use, and the launcher that rolled back still runs on this release, so a
        part of it stays. Every selector needs the interpreter, so that part is
        never kept or started. Returns False when the rename fails: then the
        record must stay, because the launcher never rolls back to the release
        it names.
        """
        try:
            _assert_safe_version(version)
        except ValueError:
            return True
        release_dir = self._layout.releases_dir / version
        if not release_dir.is_dir():
            return True
        python = _release_venv_python(release_dir)
        try:
            os.replace(python, python.with_name(python.name + ".removed"))
        except FileNotFoundError:
            pass
        except OSError as exc:
            logger.warning(
                "updater.rolled_back_release_in_use version=%s: %s "
                "(the release and the rollback record stay)",
                version, exc,
            )
            return False
        shutil.rmtree(release_dir, ignore_errors=True)
        logger.info("updater.rolled_back_release_removed version=%s", version)
        return True

    def _clear_rolled_back_from(self) -> None:
        try:
            self._layout.rolled_back_from_file.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("updater.rollback_record_clear_failed: %s", exc)
            return
        logger.info("updater.rollback_record_cleared")

    def _keep_pending(
        self, manifest_body: dict[str, Any], signature_b64: str, latest_version: str,
    ) -> None:
        if self._idle_recheck_seconds is None or self._closed:
            return
        version = str(manifest_body.get("version", ""))
        if self._pending is not None and not version_at_least(
            version, str(self._pending[0].get("version", ""))
        ):
            return
        self._pending = (manifest_body, signature_b64, latest_version)
        if self._idle_retry_task is None or self._idle_retry_task.done():
            logger.info("updater.deferred_until_idle version=%s", version)
            self._idle_retry_task = asyncio.create_task(
                self._retry_when_idle(), name="updater-idle-retry",
            )

    async def _retry_when_idle(self) -> None:
        """Install the deferred release once the agent has stayed idle."""
        assert self._idle_recheck_seconds is not None
        idle_checks = 0
        while self._pending is not None:
            await asyncio.sleep(self._idle_recheck_seconds)
            idle_checks = idle_checks + 1 if self._is_idle() else 0
            if idle_checks < IDLE_CHECKS_BEFORE_RETRY:
                continue
            pending = self._pending
            if pending is None:
                break
            idle_checks = 0
            body, signature_b64, latest_version = pending
            try:
                outcome = await self.consider_manifest(
                    body, signature_b64, latest_version,
                )
            except Exception as exc:
                logger.warning("updater.idle_retry_failed: %s", exc)
                outcome = "failed"
            logger.info(
                "updater.idle_retry version=%s outcome=%s",
                body.get("version"), outcome,
            )
            if outcome == "deferred":
                continue
            if self._pending is not None and self._pending[1] == signature_b64:
                self._pending = None

    async def aclose(self) -> None:
        """Stop the idle retry; the agent is shutting down."""
        self._closed = True
        self._pending = None
        task, self._idle_retry_task = self._idle_retry_task, None
        if task is None or task.done() or task is asyncio.current_task():
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    def _is_idle(self) -> bool:
        if self._busy_probe is not None:
            try:
                if self._busy_probe():
                    return False
            except Exception as exc:
                logger.warning("updater.busy_probe_failed: %s", exc)
        if self._session_manager is None:
            return True
        try:
            sessions = list(self._session_manager.list_sessions())
        except Exception:
            return True
        return all(
            self._session_is_stopped(s) or getattr(s, "blocks_update", True) is False
            for s in sessions
        )

    @staticmethod
    def _session_is_stopped(session: Any) -> bool:
        state = getattr(session, "state", None)
        value = getattr(state, "value", state)
        return str(value).lower() in {"stopped", "crashed"}

    def _note_stage_failure(self, signature_b64: str) -> None:
        if signature_b64 != self._stage_failed_for:
            self._stage_failed_for = signature_b64
            self._stage_failures = 0
        self._stage_failures += 1
        wait = min(
            STAGE_RETRY_MAX_SECONDS,
            STAGE_RETRY_BASE_SECONDS * 2 ** min(self._stage_failures - 1, 16),
        )
        self._stage_retry_at = time.monotonic() + wait
        logger.info(
            "updater.stage_retry_wait automatic retries wait seconds=%d failures=%d",
            wait, self._stage_failures,
        )

    def _note_deferred(self) -> None:
        now = time.monotonic()
        if self._first_deferred_at is None:
            self._first_deferred_at = now
            return
        elapsed = now - self._first_deferred_at
        if elapsed > LONG_DEFER_WARN_SECONDS:
            logger.warning(
                "updater.deferred_too_long seconds=%d threshold=%d",
                int(elapsed), LONG_DEFER_WARN_SECONDS,
            )

    def _stage_release(
        self, manifest_body: dict[str, Any], target_version: str
    ) -> Path:
        # Validate the manifest shape BEFORE any on-disk side effects so a
        # rejected manifest leaves no empty ``releases/<v>/`` skeleton — the
        # fail-closed contract documented at the top of this module.
        _assert_safe_version(target_version)
        tarball_url = str(manifest_body.get("tarball_url", ""))
        tarball_sha = str(manifest_body.get("tarball_sha256", "")).lower()
        wheel_url = str(manifest_body.get("wheel_url", ""))
        wheel_sha = str(manifest_body.get("wheel_sha256", "")).lower()

        if not tarball_url or not tarball_sha:
            raise ValueError("manifest missing tarball_url/tarball_sha256")
        if not wheel_url or not wheel_sha:
            raise ValueError("manifest missing wheel_url/wheel_sha256")
        wheel_name = _wheel_basename_from_url(wheel_url)
        lock_sha = str(manifest_body.get("dependency_lock_sha256", "")).lower()
        if not _SHA256_HEX_RE.fullmatch(lock_sha):
            raise ValueError("manifest has no dependency lock (dependency_lock_sha256)")
        managed_python = _managed_python_to_install(manifest_body, self._layout)

        releases_dir = self._layout.releases_dir
        releases_dir.mkdir(parents=True, exist_ok=True)
        # Clear scratch dirs and stale half-finalized releases left by a
        # previously-crashed stage before building.
        self._sweep_scratch_dirs()
        self._reclaim_incomplete_releases()

        # Build the release in a scratch dir on the SAME filesystem as
        # ``releases/`` (so the swap is an atomic ``os.replace`` rename), swap
        # the pip-less venv into ``releases/<v>``, then finalize (pip + wheel)
        # at the FINAL path. A failed download / extract / venv build never
        # touches an existing release; a failed finalize tears down the
        # incomplete release and restores the prior copy. The scratch name
        # never parses as a version, and the swapped-but-not-yet-finalized
        # release has no sentinel, so launcher rollback/prune/recovery ignore
        # both until ``_write_release_sentinel`` marks the release complete.
        staging_dir = releases_dir / f".staging-{target_version}-{os.getpid()}"
        if staging_dir.exists():
            shutil.rmtree(staging_dir)
        staging_dir.mkdir(parents=True, exist_ok=False)
        release_dir = releases_dir / target_version
        backup: Path | None = None
        swapped = False
        try:
            with tempfile.TemporaryDirectory(prefix="mobaide-agent-") as tmpdir:
                tarball_path = Path(tmpdir) / "agent.tar.gz"
                wheel_path = Path(tmpdir) / wheel_name
                self._download_to(tarball_url, tarball_path)
                self._verify_sha256(tarball_path, tarball_sha)
                self._download_to(wheel_url, wheel_path)
                self._verify_sha256(wheel_path, wheel_sha)

                with tarfile.open(tarball_path, mode="r:gz") as tar:
                    # `filter="data"` mitigates CVE-2007-4559 (tar path
                    # traversal) and matches the Python 3.14+ default. Required
                    # because the tarball arrives over the network — a malicious
                    # manifest could otherwise write outside ``staging_dir``.
                    tar.extractall(staging_dir, filter="data")

                lock_path = staging_dir / DEPENDENCY_LOCK_NAME
                if not lock_path.is_file():
                    raise ValueError(
                        f"release tarball has no {DEPENDENCY_LOCK_NAME}"
                    )
                self._verify_sha256(lock_path, lock_sha)
                requirements_path = Path(tmpdir) / "requirements.txt"
                requirements_path.write_text(
                    lock_path.read_text(encoding="utf-8")
                    + f"\nmobaide-agent @ {wheel_path.resolve().as_uri()}"
                    f" --hash=sha256:{wheel_sha}\n",
                    encoding="utf-8",
                )

                if managed_python is None:
                    base_python = Path(sys.executable)
                else:
                    base_python = self._install_managed_python(managed_python)
                    logger.info(
                        "updater.managed_python version=%s python=%s",
                        target_version, managed_python.name,
                    )

                # Build the venv WITHOUT pip in staging: only the bin/python
                # symlinks exist (no console-script shebangs that would bake in
                # the staging path and break once the dir is moved). pip + the
                # wheel are installed below, AFTER the swap, at the final path.
                venv_dir = staging_dir / "venv"
                self._venv_builder(venv_dir, base_python)

                # Refuse to swap in a release whose interpreter is missing — that
                # is exactly the bricked state (a launcher that can't exec its
                # venv python) this rewrite exists to prevent.
                staged_python = _release_venv_python(staging_dir)
                if not staged_python.exists():
                    raise RuntimeError(
                        f"staged venv has no interpreter at {staged_python}"
                    )

                # Atomic swap into the final path, capturing any displaced prior
                # release so a post-swap finalize failure can restore it.
                backup = self._swap_into_place(staging_dir, release_dir)
                swapped = True

                # POST-SWAP: bootstrap pip + install the wheel with the FINAL
                # interpreter so every shebang points at releases/<v>/venv, not
                # the (now-gone) staging dir. Still inside the tmpdir context so
                # ``requirements_path`` and the wheel it names are valid.
                self._finalizer(
                    _release_venv_python(release_dir), requirements_path
                )

            # Fully built at the final path: mark complete. Only now is the
            # release eligible for selection, and only now does
            # ``consider_manifest`` flip ``current_version``.
            _write_release_sentinel(release_dir)
            if backup is not None:
                shutil.rmtree(backup, ignore_errors=True)
        except BaseException:
            if swapped:
                # A finalize/sentinel failure left an incomplete release at the
                # final path. Tear it down and restore the prior good copy (if
                # any) so a re-stage is non-destructive.
                shutil.rmtree(release_dir, ignore_errors=True)
                if backup is not None:
                    try:
                        os.replace(backup, release_dir)
                    except OSError:
                        logger.error(
                            "updater.finalize_restore_failed release_dir=%s "
                            "backup=%s (previous release left at the backup path)",
                            release_dir, backup,
                        )
            # If the swap never completed, ``_swap_into_place`` already restored
            # any displaced release itself; only the staging dir needs cleaning.
            shutil.rmtree(staging_dir, ignore_errors=True)
            raise
        return release_dir

    def _sweep_scratch_dirs(self) -> None:
        """Best-effort removal of leftover ``.staging-*`` / ``.old-*`` dirs.

        A stage killed mid-build can leave scratch dirs behind. Only this
        process's own leftovers (matching pid) and dirs old enough that their
        creator is certainly gone (``_STALE_SCRATCH_SECONDS``) are removed —
        NEVER a concurrent process's in-flight scratch (a separate
        ``mobaide-agent update`` run uses a different pid and a fresh mtime), so
        a concurrent stage is not corrupted into a spurious failure. Either way
        these names never parse as a version, so launcher GC ignores them.
        """
        releases_dir = self._layout.releases_dir
        python_dir = self._layout.python_dir
        my_pid = os.getpid()
        now = time.time()
        scratches = [
            *releases_dir.glob(".staging-*"),
            *releases_dir.glob(".old-*"),
        ]
        if not _is_link(python_dir):
            scratches.extend(python_dir.glob(".staging-*"))
        for scratch in scratches:
            if (
                _scratch_pid(scratch.name) == my_pid
                or _is_stale_scratch(scratch, now)
            ):
                shutil.rmtree(scratch, ignore_errors=True)

    def _reclaim_incomplete_releases(self) -> None:
        """Remove stale, never-finalized ``releases/<v>`` dirs.

        The two-phase install swaps a pip-less venv into ``releases/<v>`` and
        only then installs the wheel + writes the sentinel. A crash in that
        post-swap window leaves a version-named dir every selector already
        ignores (it is not :func:`is_release_complete`), but whose name is not a
        ``.staging-*`` / ``.old-*`` scratch pattern, so ``_sweep_scratch_dirs``
        won't reclaim it. Neither does it reclaim what stayed of a deleted
        release that had a file in use on Windows (it has no interpreter).
        Reclaim both here — but ONLY when stale (a release another process just
        swapped in and is mid-finalize on has a fresh mtime and is spared) and
        never the current version.
        """
        releases_dir = self._layout.releases_dir
        now = time.time()
        try:
            entries = [p for p in releases_dir.iterdir() if p.is_dir()]
        except OSError:
            return
        for entry in entries:
            if entry.name == self._current_version:
                continue
            if _version_tuple(entry.name) == ():
                continue  # scratch/foreign name — handled by _sweep_scratch_dirs
            if is_release_complete(entry) and os.path.lexists(
                _release_venv_python(entry)
            ):
                continue
            if not _is_stale_scratch(entry, now):
                continue  # fresh — may be a concurrent finalize in progress
            shutil.rmtree(entry, ignore_errors=True)
            logger.info(
                "updater.reclaimed_incomplete_release version=%s", entry.name
            )

    def _install_managed_python(self, python: ManagedPython) -> Path:
        """Put ``python`` under ``<prefix>/python`` and return its interpreter.

        Same steps as ``install_managed_python`` in deploy/install.sh and
        ``Install-ManagedPython`` in deploy/install.ps1: reuse a
        complete tree, else download, verify the signed SHA-256, unpack,
        test-run and rename into place, so a failure leaves no partial tree.
        """
        root = self._layout.python_dir
        target = root / python.name
        interpreter = _managed_python_interpreter(target)
        if _is_link(root):
            raise RuntimeError(f"{root} is a link; the agent's Python is not changed")
        if _is_managed_python_complete(target):
            return interpreter
        staging = root / f".staging-{os.getpid()}"
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True)
        try:
            archive = staging / "python.tar.gz"
            self._download_managed_python(python, archive)
            with tarfile.open(archive, mode="r:gz") as tar:
                tar.extractall(staging, filter="data")
            unpacked = staging / "python"
            _check_managed_python(_managed_python_interpreter(unpacked))
            (unpacked / MANAGED_PYTHON_MARKER).write_text("", encoding="utf-8")
            if not _is_managed_python_complete(target):
                if target.exists() or _is_link(target):
                    os.replace(target, staging / "old")
                os.replace(unpacked, target)
        except Exception as exc:
            raise RuntimeError(
                f"could not install the agent's Python {python.name}: {exc}"
            ) from exc
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        logger.info("updater.managed_python_installed python=%s", python.name)
        return interpreter

    def _download_managed_python(self, python: ManagedPython, archive: Path) -> None:
        """Download ``python`` to ``archive`` from the first source that
        serves the signed SHA-256; raise with every failure otherwise."""
        failures: list[str] = []
        for mirror in _managed_python_mirrors(env_path_for_prefix(self._layout.prefix)):
            url = python.url(mirror)
            logger.info("updater.managed_python_download python=%s url=%s", python.name, url)
            try:
                self._download_to(url, archive, max_bytes=MANAGED_PYTHON_MAX_BYTES)
                self._verify_sha256(archive, python.sha256)
                return
            except Exception as exc:
                logger.warning(
                    "updater.managed_python_source_failed python=%s url=%s error=%s",
                    python.name, url, exc,
                )
                failures.append(f"{url}: {exc}")
        raise RuntimeError("; ".join(failures))

    @staticmethod
    def _swap_into_place(staging_dir: Path, release_dir: Path) -> Path | None:
        """Atomically move a fully-built staging dir to ``releases/<v>``.

        Returns the ``.old-*`` backup path of a displaced prior release — which
        the caller deletes only after the post-swap finalize + sentinel succeed,
        so a failed finalize can restore it — or ``None`` when there was no
        prior release at ``release_dir`` (the normal new-version case).

        ``os.replace`` renames atomically on the same filesystem when the
        target does not exist. When ``releases/<v>`` already exists (a re-stage
        of an on-disk version), the existing dir is moved aside first and
        restored if the forward move fails, so the swap is all-or-nothing and
        never leaves the release missing. On Windows a re-stage of the
        *currently running* version raises (the live ``python.exe`` is locked);
        that propagates and the caller cleans the staging dir, leaving the
        running release intact — non-destructive by construction.
        """
        if not release_dir.exists():
            os.replace(staging_dir, release_dir)
            return None
        backup = release_dir.parent / f".old-{release_dir.name}-{os.getpid()}"
        if backup.exists():
            shutil.rmtree(backup)
        os.replace(release_dir, backup)
        try:
            os.replace(staging_dir, release_dir)
        except BaseException:
            try:
                os.replace(backup, release_dir)
            except OSError:
                logger.error(
                    "updater.swap_restore_failed release_dir=%s backup=%s "
                    "(previous release left at the backup path)",
                    release_dir, backup,
                )
            raise
        return backup

    @staticmethod
    def _download_to(url: str, dest: Path, max_bytes: int | None = None) -> None:
        if url.startswith(("file://", "/")) or re.match(r"[A-Za-z]:[/\\]", url):
            src = _local_path(url)
            if max_bytes is not None and src.stat().st_size > max_bytes:
                raise ValueError(f"{url} is larger than {max_bytes} bytes")
            shutil.copyfile(src, dest)
            return
        deadline = time.monotonic() + DOWNLOAD_DEADLINE_SECONDS
        with _http.urlopen(url, timeout=120) as resp, dest.open("wb") as fh:
            # read() blocks until it has the full size, however slowly the
            # bytes come; read1() returns after one socket read.
            read = getattr(resp, "read1", resp.read)
            received = 0
            while True:
                if time.monotonic() > deadline:
                    raise TimeoutError(
                        f"download of {url} took longer than {DOWNLOAD_DEADLINE_SECONDS} s"
                    )
                chunk = read(1 << 20)
                if not chunk:
                    break
                received += len(chunk)
                if max_bytes is not None and received > max_bytes:
                    raise ValueError(f"download of {url} is larger than {max_bytes} bytes")
                fh.write(chunk)

    @staticmethod
    def _verify_sha256(path: Path, expected: str) -> None:
        digest = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                digest.update(chunk)
        actual = digest.hexdigest()
        if actual.lower() != expected.lower():
            raise ValueError(
                f"sha256 mismatch for {path.name}: expected {expected}, got {actual}"
            )

    def _swap_pointer(self, new_version: str) -> None:
        target = self._layout.current_version_file
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_text(new_version + "\n", encoding="utf-8")
        os.replace(tmp, target)


def _build_venv_without_pip(venv_dir: Path, python: Path) -> None:
    """Create a pip-less venv — only the ``bin/python*`` symlinks, no scripts.

    A ``--without-pip`` venv carries no console-script shebangs (``pip``,
    ``mobaide-agent``), only interpreter symlinks that point at the stable base
    interpreter and survive an ``os.replace`` move. That makes it safe to swap
    into ``releases/<v>`` before pip and the wheel are installed; the
    shebang-bearing scripts are written later by :func:`_finalize_wheel_install`
    running the FINAL-path interpreter, so they never encode the staging dir
    (the "bad interpreter" bug this avoids). ``python`` is the base
    interpreter: the running one, or a newer managed Python.
    """
    venv_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [str(python), "-m", "venv", "--without-pip", str(venv_dir)],
        check=True,
        capture_output=True,
        creationflags=_WINDOWS_NO_WINDOW,
        env=_install_env(),
    )


def _finalize_wheel_install(python: Path, requirements_path: Path) -> None:
    """Bootstrap pip and install the release using ``python`` at its final path.

    ``requirements_path`` lists the wheel and every dependency with an exact
    version and a SHA-256. ``--require-hashes`` makes pip refuse a file whose
    hash differs and a dependency that the list does not pin.
    ``--only-binary`` refuses source builds, which would run build tools that
    no hash covers. pip itself is the copy bundled with the interpreter.

    Runs AFTER the venv is swapped into ``releases/<v>`` so every shebang pip
    writes (``pip``, ``mobaide-agent``) points at the final interpreter. pip is
    always invoked as ``python -m pip`` — never the ``bin/pip`` script — so the
    finalize step itself never depends on a (possibly not-yet-written) shebang.
    """
    # ``--default-pip`` also writes the unversioned ``pip`` console script so an
    # updater-built venv matches an install.sh-built one (which uses plain
    # ``python -m venv``). All scripts get the final-path shebang because this
    # runs the final-path interpreter post-swap.
    subprocess.run(
        [str(python), "-m", "ensurepip", "--default-pip"],
        check=True,
        capture_output=True,
        creationflags=_WINDOWS_NO_WINDOW,
        env=_install_env(),
    )
    try:
        subprocess.run(
            [
                str(python), "-m", "pip", "install",
                "--no-cache-dir",
                "--disable-pip-version-check",
                "--no-input",
                "--require-hashes",
                "--only-binary", ":all:",
                "-r", str(requirements_path),
            ],
            check=True,
            capture_output=True,
            creationflags=_WINDOWS_NO_WINDOW,
            env=_install_env(),
        )
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or b"").decode("utf-8", errors="replace").strip()
        raise RuntimeError(
            f"hash-pinned dependency install failed on {_platform_label()} "
            "(releases have binary packages for 64-bit Python on x86-64 and "
            f"ARM64 only): {detail[-2000:]}"
        ) from exc


def _platform_label() -> str:
    bits = 64 if sys.maxsize > 2**32 else 32
    return (
        f"{platform.system()} {platform.machine()}, "
        f"{bits}-bit Python {sys.version_info.major}.{sys.version_info.minor}"
    )


def _write_release_sentinel(release_dir: Path) -> None:
    """Mark a release complete — the final step of a successful install.

    Written only after pip + the wheel are installed at the final path, so a
    release carrying ``RELEASE_SENTINEL`` is guaranteed runnable. The launcher
    self-heal, rollback, recovery, and prune logic gate on its presence (or the
    legacy console-script fallback in ``install_paths.is_release_complete``), so
    a half-built release swapped into place but not yet finalized is never
    selected. Content is irrelevant — presence is the signal — so a torn write
    is harmless (finalize has already succeeded by the time this runs).
    """
    (release_dir / RELEASE_SENTINEL).write_text(
        release_dir.name + "\n", encoding="utf-8"
    )
