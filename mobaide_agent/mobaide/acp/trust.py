"""Folder trust for chat sessions.

A coding agent run over ACP is non-interactive, so it skips the "Do you
trust the files in this folder?" prompt its terminal UI shows before it
loads the folder's own settings, hooks and MCP servers. A chat session asks
the same question in the chat UI instead, before the agent opens the folder.
"""
from __future__ import annotations

import json
import logging
import os
import re
import sys
import threading
import time
import tomllib
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from mobaide.agent._env_writer import atomic_write, retry_while_in_use
from mobaide.core.codex_auth import codex_home

from .presence import default_app_data_dir

logger = logging.getLogger(__name__)

_config_locks: dict[str, threading.Lock] = {}
_config_locks_guard = threading.Lock()


def _config_lock(path: Path) -> threading.Lock:
    """One lock per config file: concurrent grants for different folders
    each read, extend and replace the whole file, and would drop each other's
    record."""
    key = os.path.realpath(path)
    with _config_locks_guard:
        return _config_locks.setdefault(key, threading.Lock())


def _read_record(path: Path, encoding: str = "utf-8") -> str:
    """The text of a trust record. A record the agent's CLI replaces right now
    must not count as missing: the chat would ask about a trusted folder."""
    return retry_while_in_use(lambda: path.read_text(encoding=encoding))


class WorkspaceTrust(Protocol):
    """Whether the agent may load a folder's own configuration."""

    @property
    def prompt_title(self) -> str: ...

    @property
    def prompt_text(self) -> str: ...

    def is_trusted(self) -> bool: ...

    def grant(self) -> bool:
        """Record the trust; False when it holds for this session only."""
        ...


def claude_config_path(env: Mapping[str, str] | None = None) -> Path:
    """Where the Claude Code CLI started with ``env`` keeps its global state."""
    config_dir = (env if env is not None else os.environ).get("CLAUDE_CONFIG_DIR")
    if config_dir:
        return Path(config_dir).expanduser() / ".claude.json"
    return Path.home() / ".claude.json"


def _spellings(folder: str) -> tuple[str, ...]:
    # Windows builds of the CLI have keyed folders both as C:\x and C:/x.
    if sys.platform == "win32":
        return (folder, folder.replace("\\", "/"))
    return (folder,)


def _repo_root(folder: Path) -> Path | None:
    for candidate in (folder, *folder.parents):
        if os.path.lexists(candidate / ".git"):
            return candidate
    return None


def _trust_candidates(cwd: str) -> list[str]:
    """The folders whose trust covers ``cwd``, as the CLI walks them: the
    real path and its parents, but not above the enclosing repository, so a
    trusted parent never vouches for a repository cloned inside it."""
    folder = Path(os.path.realpath(cwd))
    root = _repo_root(folder)
    out: list[str] = []
    for candidate in (folder, *folder.parents):
        out.extend(_spellings(str(candidate)))
        if candidate == root:
            break
    return out


def too_broad_to_record(cwd: str) -> bool:
    """The home folder, a folder above it, or a filesystem root: recording
    trust there would trust every folder below it, so the CLI never does."""
    folder = Path(os.path.realpath(cwd))
    home = Path(os.path.realpath(os.path.expanduser("~")))
    return folder.parent == folder or folder == home or folder in home.parents


class ClaudeFolderTrust:
    """Claude Code's own trust record: ``projects[<dir>].hasTrustDialogAccepted``
    in ``~/.claude.json``, where a trusted parent folder covers its children
    up to the enclosing repository root."""

    prompt_title = "Trust this folder?"

    def __init__(self, cwd: str, config_path: Path | None = None) -> None:
        self._cwd = cwd
        self._config_path = config_path or claude_config_path()

    @property
    def prompt_text(self) -> str:
        text = (
            "Claude Code will use this folder's settings, hooks and MCP servers. "
            "They can run commands on your PC. Only trust a folder whose files you know."
        )
        if too_broad_to_record(self._cwd):
            text += " Trust for this folder lasts for this session only."
        return text

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(_read_record(self._config_path))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def is_trusted(self) -> bool:
        projects = self._load().get("projects")
        if not isinstance(projects, dict):
            return False
        for folder in _trust_candidates(self._cwd):
            entry = projects.get(folder)
            if isinstance(entry, dict) and entry.get("hasTrustDialogAccepted") is True:
                return True
        return False

    def grant(self) -> bool:
        """Record trust for the folder the way the CLI does (atomic rewrite).

        Returns False, and writes nothing, for a folder too broad to record.
        """
        if too_broad_to_record(self._cwd):
            return False
        with _config_lock(self._config_path):
            return self._grant_locked()

    def _grant_locked(self) -> bool:
        path = self._config_path
        data: dict[str, Any] = {}
        if path.exists():
            # Never rewrite a file this code cannot read back whole.
            loaded = json.loads(_read_record(path))
            if not isinstance(loaded, dict):
                raise ValueError(f"{path} is not a JSON object")
            data = loaded
        projects = data.get("projects")
        if not isinstance(projects, dict):
            projects = {}
            data["projects"] = projects
        # The last spelling: the CLI on Windows does not read a C:\x key.
        folder = _spellings(os.path.realpath(self._cwd))[-1]
        entry = projects.get(folder)
        entry = dict(entry) if isinstance(entry, dict) else {}
        entry["hasTrustDialogAccepted"] = True
        projects[folder] = entry
        mode = path.stat().st_mode & 0o777 if path.exists() else None
        atomic_write(path, json.dumps(data, indent=2), mode=mode)
        return True


def codex_config_path(env: Mapping[str, str] | None = None) -> Path:
    """The ``config.toml`` of the Codex CLI started with ``env``."""
    return Path(codex_home(env if env is not None else os.environ)) / "config.toml"


def _append_codex_trust(text: str, folder: str) -> str:
    # A JSON string is a valid TOML basic string for any real path.
    block = f'[projects.{json.dumps(folder, ensure_ascii=False)}]\ntrust_level = "trusted"\n'
    if not text:
        return block
    return text + ("\n" if text.endswith("\n") else "\n\n") + block


def _linked_gitdir(root: Path) -> Path | None:
    """The git folder that the ``.git`` file of ``root`` names, or None."""
    dotgit = root / ".git"
    try:
        text = dotgit.read_text(encoding="utf-8").strip() if dotgit.is_file() else ""
        if not text.startswith("gitdir:"):
            return None
        return Path(os.path.realpath(root / text[len("gitdir:"):].strip()))
    except (OSError, ValueError):
        return None


def _main_worktree_root(root: Path) -> Path | None:
    """The main checkout of the linked git worktree at ``root``, or None.

    A linked worktree's ``.git`` is a file naming ``<main>/.git/worktrees/<n>``;
    Codex trusts such a worktree through its main checkout.
    """
    gitdir = _linked_gitdir(root)
    if gitdir is None:
        return None
    try:
        common = Path(os.path.realpath(gitdir / (gitdir / "commondir").read_text(encoding="utf-8").strip()))
    except (OSError, ValueError):
        if gitdir.parent.name != "worktrees":
            return None
        common = gitdir.parent.parent
    if common.name != ".git" or common.parent == root:
        return None
    return common.parent


def _codex_trust_candidates(cwd: str) -> list[str]:
    """The folders Codex looks up, in its order: the folder (real path, then
    as given), then its git repository root, then the main checkout of a linked
    worktree. No other parent folder counts."""
    folder = Path(os.path.realpath(cwd))
    folders = [str(folder), os.path.abspath(cwd)]
    root = _repo_root(folder)
    if root is not None:
        folders.append(str(root))
        main = _main_worktree_root(root)
        if main is not None:
            folders.append(str(main))
    return list(dict.fromkeys(folders))


def _codex_folder_key(folder: str) -> str:
    """``folder`` as Codex compares it. On Windows it ignores the case of ASCII
    letters, and its own records are in lower case."""
    if sys.platform != "win32":
        return folder
    # ``bytes.lower`` changes only ASCII letters.
    return folder.encode("utf-8", "surrogatepass").lower().decode("utf-8", "surrogatepass")


def _codex_recorded_key(projects: Mapping[str, Any], folder: str) -> str | None:
    """The key of the record that Codex reads for ``folder``, or None."""
    wanted = _codex_folder_key(folder)
    if wanted in projects:
        return wanted
    return min((key for key in projects if _codex_folder_key(key) == wanted), default=None)


class CodexFolderTrust:
    """Codex's own trust record: ``[projects."<dir>"] trust_level`` in
    ``config.toml``. The first recorded key decides (see
    :func:`_codex_trust_candidates`), and Codex records a repository by its
    root."""

    prompt_title = "Trust this folder?"

    def __init__(
        self, cwd: str, config_path: Path | None = None, *, exact: bool = False,
    ) -> None:
        """``exact`` records the folder itself, not its repository: Auto Scan
        trusts only the worktree it created, not the user's main checkout."""
        self._cwd = cwd
        self._config_path = config_path or codex_config_path()
        self._exact = exact

    def _record_folder(self) -> str:
        folder = Path(os.path.realpath(self._cwd))
        if self._exact:
            return str(folder)
        root = _repo_root(folder)
        if root is None:
            return str(folder)
        return str(_main_worktree_root(root) or root)

    @property
    def prompt_text(self) -> str:
        if self._recorded_level() == "untrusted":
            return (
                "Codex's config.toml on your PC marks this folder as untrusted. Codex then "
                "skips the folder's settings, hooks and MCP servers, also after you trust it "
                "here. To use them, change trust_level for this folder in that file. "
                "Only trust a folder whose files you know."
            )
        text = (
            "Codex will use this folder's settings, hooks and MCP servers. "
            "They can run commands on your PC. Only trust a folder whose files you know."
        )
        if too_broad_to_record(self._record_folder()):
            text += " Trust for this folder lasts for this session only."
        return text

    def _load(self) -> dict[str, Any]:
        try:
            return tomllib.loads(_read_record(self._config_path))
        except (OSError, ValueError):
            return {}

    def _recorded_level(self) -> Any:
        projects = self._load().get("projects")
        if not isinstance(projects, dict):
            return None
        for folder in _codex_trust_candidates(self._cwd):
            key = _codex_recorded_key(projects, folder)
            if key is not None:
                entry = projects[key]
                return entry.get("trust_level") if isinstance(entry, dict) else None
        return None

    def is_trusted(self) -> bool:
        return self._recorded_level() == "trusted"

    def grant(self) -> bool:
        """Append the trust record (atomic rewrite).

        Returns False, and writes nothing, for a folder too broad to record
        or one the file already lists: an edit of an existing table could
        break the user's own formatting. Codex keeps an "untrusted" record.
        """
        folder = self._record_folder()
        if too_broad_to_record(folder) or self._recorded_level() == "untrusted":
            return False
        with _config_lock(self._config_path):
            return self._grant_locked(folder)

    def _grant_locked(self, folder: str) -> bool:
        path = self._config_path
        text = _read_record(path) if path.exists() else ""
        # Never rewrite a file this code cannot read back whole.
        before = tomllib.loads(text)
        projects = before.get("projects", {})
        if not isinstance(projects, dict):
            raise ValueError(f"{path}: projects is not a table")
        if _codex_recorded_key(projects, folder) is not None:
            return False
        # A record Codex would read first for this folder (an explicit
        # "untrusted" on the main checkout) is the user's choice: keep it.
        if self._exact and any(
            _codex_recorded_key(projects, candidate) is not None
            for candidate in _codex_trust_candidates(self._cwd)
        ):
            return False
        updated = _append_codex_trust(text, folder)
        expected = {**before, "projects": {**projects, folder: {"trust_level": "trusted"}}}
        if tomllib.loads(updated) != expected:
            raise ValueError(f"{path}: could not add the trust record safely")
        mode = path.stat().st_mode & 0o777 if path.exists() else None
        atomic_write(path, updated, mode=mode)
        return True


def antigravity_settings_path(app_data_dir: Path | None = None) -> Path:
    """The ``settings.json`` of the Antigravity CLI (``agy``)."""
    return (app_data_dir or default_app_data_dir()) / "settings.json"


def _same_folder(a: str, b: str) -> bool:
    if sys.platform == "win32":
        return os.path.normcase(a) == os.path.normcase(b)
    return a == b


class AntigravityFolderTrust:
    """Antigravity's own trust record: the ``trustedWorkspaces`` list in its
    ``settings.json``. ``agy`` trusts exactly the listed folders (real path):
    neither a listed parent nor the repository root covers a subfolder."""

    prompt_title = "Trust this folder?"

    def __init__(self, cwd: str, settings_path: Path | None = None) -> None:
        self._cwd = cwd
        self._settings_path = settings_path or antigravity_settings_path()

    @property
    def prompt_text(self) -> str:
        text = (
            "Antigravity will read, edit and run files in this folder, and use its "
            "rules, skills and MCP servers. Only trust a folder whose files you know."
        )
        if too_broad_to_record(self._cwd):
            text += " Trust for this folder lasts for this session only."
        return text

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(_read_record(self._settings_path))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def is_trusted(self) -> bool:
        listed = self._load().get("trustedWorkspaces")
        if not isinstance(listed, list):
            return False
        folder = os.path.realpath(self._cwd)
        for entry in listed:
            if isinstance(entry, str) and entry and (
                _same_folder(entry, folder) or _same_folder(os.path.realpath(entry), folder)
            ):
                return True
        return False

    def grant(self) -> bool:
        """Add the folder to ``trustedWorkspaces`` as ``agy`` does (atomic
        rewrite). Returns False, and writes nothing, for a folder too broad to
        record."""
        if too_broad_to_record(self._cwd):
            return False
        with _config_lock(self._settings_path):
            return self._grant_locked()

    def _grant_locked(self) -> bool:
        path = self._settings_path
        data: dict[str, Any] = {}
        if path.exists():
            # Never rewrite a file this code cannot read back whole.
            loaded = json.loads(_read_record(path))
            if not isinstance(loaded, dict):
                raise ValueError(f"{path} is not a JSON object")
            data = loaded
        listed = data.get("trustedWorkspaces")
        if listed is None:
            listed = []
        if not isinstance(listed, list):
            raise ValueError(f"{path}: trustedWorkspaces is not a list")
        folder = os.path.realpath(self._cwd)
        if any(isinstance(e, str) and _same_folder(e, folder) for e in listed):
            return True
        data["trustedWorkspaces"] = [*listed, folder]
        # agy keeps the file private to the user.
        mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
        atomic_write(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n", mode=mode)
        return True


def copilot_config_path(env: Mapping[str, str] | None = None) -> Path:
    """The ``config.json`` of the GitHub Copilot CLI started with ``env``: the
    state Copilot manages itself, trusted folders included."""
    home = (env if env is not None else os.environ).get("COPILOT_HOME")
    base = Path(home).expanduser() if home else Path.home() / ".copilot"
    return base / "config.json"


# The comment lines Copilot writes above the JSON object.
_COPILOT_CONFIG_HEADER = (
    "// User settings belong in settings.json.\n// This file is managed automatically.\n"
)


def _split_copilot_config(text: str) -> tuple[str, str]:
    """``(comment lines at the top, JSON object)`` of Copilot's ``config.json``."""
    lines = text.splitlines(keepends=True)
    body_at = 0
    while body_at < len(lines) and (
        not lines[body_at].strip() or lines[body_at].lstrip().startswith("//")
    ):
        body_at += 1
    return "".join(lines[:body_at]), "".join(lines[body_at:])


def _inside(folder: str, parent: str) -> bool:
    if sys.platform == "win32":
        folder, parent = os.path.normcase(folder), os.path.normcase(parent)
    try:
        return os.path.commonpath([folder, parent]) == parent
    except ValueError:
        # Different drives, or a relative entry.
        return False


class CopilotFolderTrust:
    """GitHub Copilot's own trust record: the ``trustedFolders`` list in its
    ``config.json``. A listed folder also covers the folders inside it."""

    prompt_title = "Trust this folder?"

    def __init__(self, cwd: str, config_path: Path | None = None) -> None:
        self._cwd = cwd
        self._config_path = config_path or copilot_config_path()

    @property
    def prompt_text(self) -> str:
        text = (
            "GitHub Copilot will use this folder's instructions, hooks and MCP servers. "
            "They can run commands on your PC. Only trust a folder whose files you know."
        )
        if too_broad_to_record(self._cwd):
            text += " Trust for this folder lasts for this session only."
        else:
            text += " The trust also covers every folder inside it."
        return text

    def _load(self) -> dict[str, Any]:
        try:
            body = _split_copilot_config(_read_record(self._config_path))[1]
            data = json.loads(body)
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def is_trusted(self) -> bool:
        listed = self._load().get("trustedFolders")
        if not isinstance(listed, list):
            return False
        folder = os.path.realpath(self._cwd)
        for entry in listed:
            if not isinstance(entry, str) or not os.path.isabs(entry):
                continue
            if _inside(folder, os.path.normpath(entry)) or _inside(folder, os.path.realpath(entry)):
                return True
        return False

    def grant(self) -> bool:
        """Add the folder to ``trustedFolders`` as Copilot does (atomic
        rewrite). Returns False, and writes nothing, for a folder too broad to
        record."""
        if too_broad_to_record(self._cwd):
            return False
        with _config_lock(self._config_path):
            return self._grant_locked()

    def _grant_locked(self) -> bool:
        path = self._config_path
        header = _COPILOT_CONFIG_HEADER
        data: dict[str, Any] = {}
        if path.exists():
            header, body = _split_copilot_config(_read_record(path))
            # Never rewrite a file this code cannot read back whole.
            loaded = json.loads(body) if body.strip() else {}
            if not isinstance(loaded, dict):
                raise ValueError(f"{path} is not a JSON object")
            data = loaded
        listed = data.get("trustedFolders")
        if listed is None:
            listed = []
        if not isinstance(listed, list):
            raise ValueError(f"{path}: trustedFolders is not a list")
        folder = os.path.realpath(self._cwd)
        if any(isinstance(e, str) and _same_folder(e, folder) for e in listed):
            return True
        data["trustedFolders"] = [*listed, folder]
        # Copilot keeps the file private to the user.
        mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
        atomic_write(path, header + json.dumps(data, indent=2, ensure_ascii=False) + "\n", mode=mode)
        return True


def cursor_projects_dir(env: Mapping[str, str] | None = None) -> Path:
    """Where the Cursor CLI started with ``env`` keeps its per-folder state,
    trust markers included."""
    data_dir = ((env if env is not None else os.environ).get("CURSOR_DATA_DIR") or "").strip()
    base = Path(data_dir).expanduser() if data_dir else Path.home() / ".cursor"
    return base / "projects"


_CURSOR_TRUST_MARKER = ".workspace-trusted"
_CURSOR_SLUG_OTHER = re.compile(r"[^a-zA-Z0-9]")
_CURSOR_SLUG_DASHES = re.compile(r"-+")


def _cursor_slug(folder: str) -> str:
    """The name of a folder's state directory, as the Cursor CLI derives it."""
    return _CURSOR_SLUG_DASHES.sub("-", _CURSOR_SLUG_OTHER.sub("-", folder)).strip("-")


def _cursor_covers_children(folder: Path) -> bool:
    """Whether Cursor lets the trust of ``folder`` cover the folders inside
    it: not for the home folder, a folder above it, or a folder fewer than
    three levels deep."""
    home = Path(os.path.expanduser("~"))
    for broad in (home, Path(os.path.realpath(home))):
        if folder == broad or folder in broad.parents:
            return False
    return len([part for part in folder.parts if part.strip("\\/")]) >= 3


class CursorFolderTrust:
    """The Cursor CLI's own trust record: a ``.workspace-trusted`` file in the
    folder's state directory. The record of a parent folder also covers the
    folders inside it."""

    prompt_title = "Trust this folder?"

    def __init__(self, cwd: str, projects_dir: Path | None = None) -> None:
        self._cwd = cwd
        self._projects_dir = projects_dir or cursor_projects_dir()

    @property
    def prompt_text(self) -> str:
        text = (
            "Cursor will use this folder's rules, hooks and MCP servers. "
            "They can run commands on your PC. Only trust a folder whose files you know."
        )
        if _cursor_covers_children(Path(os.path.realpath(self._cwd))):
            text += " The trust also covers every folder inside it."
        return text

    def _marker(self, folder: Path) -> Path:
        return self._projects_dir / _cursor_slug(str(folder)) / _CURSOR_TRUST_MARKER

    def _recorded(self, folder: Path) -> bool:
        """Whether ``folder`` has a trust record. Two folders can share one
        state directory, so a record that names another folder does not
        count; one that names none does, as for the CLI."""
        try:
            data = json.loads(_read_record(self._marker(folder)))
        except OSError:
            return False
        except ValueError:
            return True
        recorded = data.get("workspacePath") if isinstance(data, dict) else None
        if not isinstance(recorded, str) or not recorded:
            return True
        return _same_folder(recorded, str(folder))

    def is_trusted(self) -> bool:
        folder = Path(os.path.realpath(self._cwd))
        if self._recorded(folder):
            return True
        return any(
            _cursor_covers_children(parent) and self._recorded(parent)
            for parent in folder.parents
        )

    def grant(self) -> bool:
        """Write the folder's trust record as the CLI does. Cursor records
        every folder: the record of a broad folder covers only that folder."""
        folder = Path(os.path.realpath(self._cwd))
        marker = self._marker(folder)
        record = {
            "trustedAt": datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "workspacePath": str(folder),
        }
        atomic_write(marker, json.dumps(record, indent=2), mode=0o644)
        return True


def junie_home(env: Mapping[str, str] | None = None) -> Path:
    """Where the Junie CLI started with ``env`` keeps its settings, sessions
    and trust markers."""
    custom = ((env if env is not None else os.environ).get("JUNIE_HOME") or "").strip()
    return Path(custom).expanduser() if custom else Path.home() / ".junie"


# Junie's kinds of trust marker: one folder, or every folder inside one.
_JUNIE_EXACT = "EXACT_PROJECT"
_JUNIE_RECURSIVE = "RECURSIVE_DIRECTORY"
# Junie writes one small marker per trusted scope; more is not a marker folder.
_JUNIE_MARKERS_MAX = 2000


class JunieFolderTrust:
    """Junie's trust question, asked by the chat.

    Over ACP Junie loads a folder's MCP servers and skills without asking.
    Junie signs its trust markers with a keychain key, so the chat only reads
    them and keeps its own answers in ``record_path``.
    """

    prompt_title = "Trust this folder?"

    def __init__(
        self, cwd: str, *, junie_dir: Path | None = None, record_path: Path | None = None
    ) -> None:
        self._cwd = cwd
        self._junie_dir = junie_dir or junie_home()
        self._record_path = record_path

    @property
    def prompt_text(self) -> str:
        text = (
            "Junie will use this folder's MCP servers, skills, commands and Junie "
            "settings. They can run commands on your PC. Only trust a folder whose "
            "files you know."
        )
        if self._record_path is None or too_broad_to_record(self._cwd):
            text += " Trust for this folder lasts for this session only."
        return text

    def _junie_trusts(self, folder: str) -> bool:
        markers = self._junie_dir / "trust"
        try:
            names = sorted(os.listdir(markers))[:_JUNIE_MARKERS_MAX]
        except OSError:
            return False
        for name in names:
            if not name.endswith(".json"):
                continue
            try:
                data = json.loads((markers / name).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict) or not isinstance(data.get("path"), str):
                continue
            path = data["path"]
            if data.get("kind") == _JUNIE_EXACT and _same_folder(path, folder):
                return True
            if data.get("kind") == _JUNIE_RECURSIVE and (
                _same_folder(path, folder) or _inside(folder, path)
            ):
                return True
        return False

    def _recorded(self, *, strict: bool = False) -> list[str]:
        """The recorded folders. ``strict`` raises for a record that exists
        but cannot be read back whole, so a grant never rewrites it."""
        if self._record_path is None:
            return []
        try:
            data = json.loads(_read_record(self._record_path))
        except FileNotFoundError:
            return []
        except (OSError, ValueError):
            if strict:
                raise
            return []
        if strict and not isinstance(data, dict):
            raise ValueError(f"{self._record_path} is not a JSON object")
        folders = data.get("folders") if isinstance(data, dict) else None
        if strict and folders is not None and not isinstance(folders, list):
            raise ValueError(f"{self._record_path}: folders is not a list")
        return [f for f in folders if isinstance(f, str)] if isinstance(folders, list) else []

    def is_trusted(self) -> bool:
        folder = os.path.realpath(self._cwd)
        if any(_same_folder(entry, folder) for entry in self._recorded()):
            return True
        return self._junie_trusts(folder)

    def grant(self) -> bool:
        """Save the answer for this folder alone. Returns False, and writes
        nothing, without a record file or for a folder too broad to record."""
        if self._record_path is None or too_broad_to_record(self._cwd):
            return False
        with _config_lock(self._record_path):
            folder = os.path.realpath(self._cwd)
            folders = self._recorded(strict=True)
            if not any(_same_folder(entry, folder) for entry in folders):
                record = {"folders": [*folders, folder]}
                text = json.dumps(record, indent=2, ensure_ascii=False) + "\n"
                atomic_write(self._record_path, text, mode=0o600)
        return True


# What makes Pi ask its trust question: these entries of a folder's ``.pi``,
# or an ``.agents/skills`` folder in it or above it.
_PI_TRUST_RESOURCES = (
    "settings.json",
    "mcp.json",
    "extensions",
    "skills",
    "prompts",
    "themes",
    "SYSTEM.md",
    "APPEND_SYSTEM.md",
)
# Pi holds this folder-lock while it rewrites its trust file, and takes one
# older than this from a process that died.
_PI_LOCK_STALE_SECONDS = 10.0
_PI_LOCK_WAIT_SECONDS = 2.0


def pi_agent_dir(env: Mapping[str, str] | None = None) -> Path:
    """Where the Pi started with ``env`` keeps its settings and trust file."""
    custom = (env if env is not None else os.environ).get("PI_CODING_AGENT_DIR")
    if custom:
        return Path(os.path.abspath(os.path.expanduser(custom)))
    return Path.home() / ".pi" / "agent"


class PiFolderTrust:
    """Pi's own trust record: ``trust.json`` in its folder maps a real path
    to ``true`` or ``false``, and the closest entry of a folder or its
    parents decides.

    Pi asks only for a folder with resources it would load (see
    :data:`_PI_TRUST_RESOURCES`), and only while its ``defaultProjectTrust``
    setting is ``ask``; without a terminal it skips them instead. So the chat
    asks in exactly that case. A saved "do not trust" is a decision too: Pi
    then starts without the folder's resources, and the chat does not ask
    again.
    """

    prompt_title = "Trust this folder?"
    prompt_text = (
        "Pi will load this folder's settings, extensions, skills and MCP servers "
        "(its .pi folder and .agents/skills). They can run commands on your PC. "
        "Only trust a folder whose files you know. The trust also covers every "
        "folder inside it."
    )

    def __init__(self, cwd: str, agent_dir: Path | None = None) -> None:
        self._cwd = cwd
        self._agent_dir = agent_dir or pi_agent_dir()

    @property
    def _trust_path(self) -> Path:
        return self._agent_dir / "trust.json"

    def _has_resources(self) -> bool:
        folder = Path(os.path.realpath(self._cwd))
        if any(os.path.lexists(folder / ".pi" / name) for name in _PI_TRUST_RESOURCES):
            return True
        # The user's own ``~/.agents/skills`` is theirs, not a project's.
        own = Path(os.path.realpath(os.path.expanduser("~"))) / ".agents" / "skills"
        for candidate in (folder, *folder.parents):
            skills = candidate / ".agents" / "skills"
            if skills != own and os.path.lexists(skills):
                return True
        return False

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(_read_record(self._trust_path, "utf-8-sig"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _saved_decision(self) -> bool | None:
        data = self._load()
        folder = Path(os.path.realpath(self._cwd))
        for candidate in (folder, *folder.parents):
            for key, value in data.items():
                if isinstance(value, bool) and _same_folder(key, str(candidate)):
                    return value
        return None

    def _asks(self) -> bool:
        try:
            settings = json.loads(
                (self._agent_dir / "settings.json").read_text(encoding="utf-8-sig")
            )
        except (OSError, ValueError):
            return True
        mode = settings.get("defaultProjectTrust") if isinstance(settings, dict) else None
        return mode not in ("always", "never")

    def is_trusted(self) -> bool:
        """Whether Pi needs no answer for this folder: nothing in it to
        trust, a saved decision, or a setting that decides for every folder."""
        if not self._has_resources():
            return True
        return self._saved_decision() is not None or not self._asks()

    def grant(self) -> bool:
        """Save the trust as Pi's ``/trust`` does (atomic rewrite under Pi's
        own lock)."""
        with _config_lock(self._trust_path):
            lock = Path(f"{self._trust_path}.lock")
            self._agent_dir.mkdir(parents=True, exist_ok=True)
            held = self._acquire(lock)
            try:
                self._grant_locked()
            finally:
                if held:
                    try:
                        lock.rmdir()
                    except OSError:
                        pass
        return True

    @staticmethod
    def _acquire(lock: Path) -> bool:
        deadline = time.monotonic() + _PI_LOCK_WAIT_SECONDS
        while True:
            try:
                lock.mkdir()
                return True
            except FileExistsError:
                try:
                    stale = time.time() - lock.stat().st_mtime > _PI_LOCK_STALE_SECONDS
                except OSError:
                    # Gone again, or not a folder anyone can take.
                    stale = False
                if stale or time.monotonic() >= deadline:
                    # A lock nobody refreshes, or one held too long to wait
                    # for: the rewrite below is atomic either way.
                    return False
                time.sleep(0.05)

    def _grant_locked(self) -> None:
        path = self._trust_path
        data: dict[str, Any] = {}
        if path.exists():
            # Never rewrite a file this code cannot read back whole.
            loaded = json.loads(_read_record(path, "utf-8-sig"))
            if not isinstance(loaded, dict):
                raise ValueError(f"{path} is not a JSON object")
            data = loaded
        folder = os.path.realpath(self._cwd)
        data = {key: value for key, value in data.items() if not _same_folder(key, folder)}
        data[folder] = True
        mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
        atomic_write(
            path,
            json.dumps(dict(sorted(data.items())), indent=2, ensure_ascii=False) + "\n",
            mode=mode,
            # Pi reads its trust under the same lock, waits about 200 ms for
            # it and then exits; an fsync can take longer than that.
            sync=False,
        )


def _confirmed_main_checkout(cwd: str) -> str | None:
    """The main checkout of the linked worktree around ``cwd``, or None unless
    the main repository lists that worktree itself.

    Any folder can hold a ``.git`` file that names a trusted repository, so the
    link counts only when the entry inside that repository's own ``.git`` names
    this folder back.
    """
    root = _repo_root(Path(os.path.realpath(cwd)))
    gitdir = _linked_gitdir(root) if root is not None else None
    if root is None or gitdir is None:
        return None
    main = _main_worktree_root(root)
    # A repository inside this folder comes from the folder's own author.
    if main is None or main.is_relative_to(root) or gitdir.parent != main / ".git" / "worktrees":
        return None
    try:
        back = (gitdir / "gitdir").read_text(encoding="utf-8").strip()
        # ``root / ".git"`` stays unresolved: a symlink to a real worktree's
        # ``.git`` file must not match.
        if not back or not _same_folder(os.path.realpath(gitdir / back), str(root / ".git")):
            return None
    except (OSError, ValueError):
        return None
    return str(main)


class WorktreeTrust:
    """Trust of a linked git worktree: the answer for its main checkout counts
    for it too, so a new worktree of a trusted repository needs no question."""

    def __init__(self, worktree: WorkspaceTrust, main: WorkspaceTrust, main_folder: str) -> None:
        self._worktree = worktree
        self._main = main
        self._main_folder = main_folder

    @property
    def prompt_title(self) -> str:
        return self._worktree.prompt_title

    @property
    def prompt_text(self) -> str:
        text = self._worktree.prompt_text
        if not too_broad_to_record(self._main_folder):
            text += (
                " This folder is a git worktree. The trust also covers its main "
                f"folder {self._main_folder} and the other worktrees of it."
            )
        return text

    def _main_decision(self) -> bool | None:
        # Pi's ``is_trusted`` is also True for a folder with nothing to trust
        # and for a saved "do not trust": neither is trust to pass on.
        if isinstance(self._main, PiFolderTrust):
            return self._main._saved_decision()
        return True if self._main.is_trusted() else None

    def is_trusted(self) -> bool:
        """Whether no question is needed. Trust taken over from the main
        checkout is recorded for the worktree: Pi reads only its own record,
        and skips the folder's files without one."""
        if self._worktree.is_trusted():
            return True
        decision = self._main_decision()
        if decision:
            try:
                self._worktree.grant()
            except (OSError, ValueError) as exc:
                logger.warning("chat.worktree_trust_record_failed: %s", exc)
        return decision is not None

    def grant(self) -> bool:
        # Pi would record a home folder too, and trust everything in it.
        if not too_broad_to_record(self._main_folder):
            self._main.grant()
        return self._worktree.grant()


def chat_folder_trust(cwd: str, record: Callable[[str], WorkspaceTrust]) -> WorkspaceTrust:
    """The trust gate of a chat in ``cwd``; ``record`` gives the agent's trust
    record of a folder. Codex needs no such step: it looks up the main
    checkout itself."""
    main = _confirmed_main_checkout(cwd)
    if main is None:
        return record(cwd)
    return WorktreeTrust(record(cwd), record(main), main)


def terminal_folder_trust(kind: str, cwd: str, env: Mapping[str, str]) -> WorkspaceTrust | None:
    """The trust record the terminal app of agent ``kind``, started with
    ``env``, reads for ``cwd``; ``None`` when Mobaide cannot write it.

    Junie signs its own records with a key in the keychain, so only Junie can
    write one. It does trust a git worktree whose main checkout it trusts.
    """
    if kind in ("claude", "auto_scan"):
        return ClaudeFolderTrust(cwd, config_path=claude_config_path(env))
    if kind == "codex":
        return CodexFolderTrust(cwd, config_path=codex_config_path(env), exact=True)
    if kind == "antigravity":
        return AntigravityFolderTrust(cwd)
    if kind == "copilot":
        return CopilotFolderTrust(cwd, config_path=copilot_config_path(env))
    if kind == "cursor":
        return CursorFolderTrust(cwd, projects_dir=cursor_projects_dir(env))
    if kind == "pi":
        return PiFolderTrust(cwd, agent_dir=pi_agent_dir(env))
    return None
