"""Cover the agent's half of the release trial (``mobaide.agent.release_state``).

The launcher's half and the rollback are in ``test_launcher_rollback.py``; the
ends of a run that clear ``pending`` are in ``test_restart.py``.
"""
from __future__ import annotations

import asyncio
import sys

import pytest

from mobaide.agent import release_state
from mobaide.agent.app import create_app
from mobaide.agent.release_state import ReleaseStateFile, prove_release
from mobaide.agent.updater import InstallLayout
from mobaide.launcher import __main__ as launcher


def _on_trial(version: str) -> launcher._ReleaseState:
    return launcher._ReleaseState(version, failed_starts=2, pending=True)


@pytest.mark.parametrize("installed", [True, False], ids=["installed", "source-run"])
@pytest.mark.asyncio
async def test_only_an_installed_agent_proves_its_release(
    tmp_path, agent_config, monkeypatch, installed
):
    """A source run shares the default prefix with a real install, and must not
    vouch for the release there."""
    prefix = tmp_path / "prefix"
    venv = prefix / "releases" / "0.2.0" / "venv" if installed else tmp_path / "dev" / ".venv"
    venv.mkdir(parents=True)
    monkeypatch.setenv("MOBAIDE_AGENT_PREFIX", str(prefix))
    monkeypatch.setattr(sys, "prefix", str(venv))
    monkeypatch.setattr(release_state, "PROVEN_AFTER_SECONDS", 0)
    launcher._write_release_state(prefix, _on_trial("0.2.0"))

    app = create_app(config=agent_config)
    async with app.router.lifespan_context(app):
        if installed:
            async with asyncio.timeout(10):
                while launcher._read_release_state(prefix) == _on_trial("0.2.0"):
                    await asyncio.sleep(0.01)
        else:
            assert "release-proven" not in {task.get_name() for task in asyncio.all_tasks()}

    assert launcher._read_release_state(prefix) == (
        launcher._ReleaseState("0.2.0", proven=True) if installed else _on_trial("0.2.0")
    )


def test_state_of_another_release_is_left_alone(tmp_path):
    """An agent that still runs after an update must not end the trial of the
    release that the launcher started last."""
    launcher._write_release_state(tmp_path, _on_trial("0.3.0"))
    agent = ReleaseStateFile(InstallLayout(tmp_path).release_state_file, "0.2.0")

    agent.clear_pending()
    agent.mark_proven()

    assert launcher._read_release_state(tmp_path) == _on_trial("0.3.0")


@pytest.mark.asyncio
async def test_proving_is_tried_again_after_a_failed_write(tmp_path, monkeypatch):
    monkeypatch.setattr(release_state, "PROVEN_AFTER_SECONDS", 0)
    path = InstallLayout(tmp_path).release_state_file
    attempts: list[bool] = []

    class _FirstWriteFails(ReleaseStateFile):
        def mark_proven(self) -> bool:
            attempts.append(super().mark_proven())
            path.parent.mkdir(exist_ok=True)
            return attempts[-1]

    await asyncio.wait_for(prove_release(_FirstWriteFails(path, "0.2.0")), 10)

    assert attempts == [False, True]
    assert launcher._read_release_state(tmp_path) == launcher._ReleaseState("0.2.0", proven=True)


def test_clear_pending_reports_a_failed_write_without_a_log_line(
    tmp_path, monkeypatch, caplog
):
    """The stop signal handler calls it, maybe while the same thread holds the
    lock of the log queue: a log line there could hang the shutdown."""
    launcher._write_release_state(tmp_path, _on_trial("0.2.0"))
    agent = ReleaseStateFile(InstallLayout(tmp_path).release_state_file, "0.2.0")

    def full_disk(src, dst):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(release_state.os, "replace", full_disk)

    assert agent.clear_pending() is False
    assert caplog.records == []
