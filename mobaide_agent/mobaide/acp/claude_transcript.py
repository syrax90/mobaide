"""Claude Code's stored sessions on this PC:
``<config dir>/projects/<folder>/<session id>.jsonl``, one JSON entry a line."""
from __future__ import annotations

import glob
import json
import os
from collections.abc import Mapping
from pathlib import Path

# The entry Claude Code writes at each start of a session in Code Mode.
CODE_MODE_ENTRY = "repl-mode"


def claude_projects_dir(env: Mapping[str, str] | None = None) -> Path:
    """Where the Claude Code CLI started with ``env`` stores its sessions."""
    config_dir = (env if env is not None else os.environ).get("CLAUDE_CONFIG_DIR")
    base = Path(config_dir).expanduser() if config_dir else Path.home() / ".claude"
    return base / "projects"


def _transcript(projects: Path, session_id: str) -> Path | None:
    pattern = os.path.join(glob.escape(str(projects)), "*", glob.escape(session_id) + ".jsonl")
    matches = glob.glob(pattern)
    return Path(matches[0]) if matches else None


def _uses_code_mode(transcript: Path) -> bool:
    used = False
    with transcript.open(encoding="utf-8", errors="replace") as lines:
        for line in lines:
            if CODE_MODE_ENTRY not in line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict) and entry.get("type") == CODE_MODE_ENTRY:
                used = entry.get("replMode") is True
    return used


def keep_fork_code_mode(projects: Path, source_id: str, fork_id: str) -> bool:
    """Mark the fork of a Code Mode session as one in Code Mode.

    The Agent SDK's fork copies the messages but not the Code Mode entry, and
    Claude Code runs a session with messages and no such entry with the
    ordinary tools for good. Returns whether the entry was added.
    """
    source = _transcript(projects, source_id)
    fork = _transcript(projects, fork_id)
    if source is None or fork is None or not _uses_code_mode(source):
        return False
    entry = json.dumps({"type": CODE_MODE_ENTRY, "replMode": True, "sessionId": fork_id})
    with fork.open("rb+") as out:
        out.seek(0, os.SEEK_END)
        if out.tell() > 0:
            out.seek(-1, os.SEEK_END)
            if out.read(1) != b"\n":
                out.write(b"\n")
        out.write(entry.encode() + b"\n")
    return True
