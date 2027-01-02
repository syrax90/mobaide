"""The warning of ``deploy/install.ps1`` after a re-install that left no phone
or browser enrolled, and the marker of an agent that was removed from its
account. The PowerShell side of ``test_install_sh_no_enrolled_device.py``.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from test_install_ps1 import (
    _PS,
    _function_body_text,
    _ps_quote,
    _run_ps_file,
    _strip_powershell_comments,
)


pytestmark = pytest.mark.skipif(
    _PS is None,
    reason="PowerShell (powershell.exe / pwsh) unavailable on this platform",
)


class TestWriteNoEnrolledDevice:
    @staticmethod
    def _warn(tmp_path: Path, health: str) -> subprocess.CompletedProcess[str]:
        return _run_ps_file(
            tmp_path,
            ("Write-NoEnrolledDevice",),
            "function Write-Warn { param($Message) \"WARN=$Message\" }\n"
            f"$health = {health}\n"
            "Write-NoEnrolledDevice -Health $health -Command 'mobaide-agent'\n"
            "'INSTALLED'\n",
        )

    @staticmethod
    def _health(**fields: object) -> str:
        return f"'{_ps_quote(json.dumps(fields))}' | ConvertFrom-Json"

    def test_names_the_command_that_enrols_a_device(self, tmp_path) -> None:
        proc = self._warn(
            tmp_path,
            self._health(status="ok", pairing_pending=False, no_device_can_connect=True),
        )

        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "WARN=No device can connect to this computer" in proc.stdout
        assert "WARN=Run: mobaide-agent devices add" in proc.stdout
        assert "WARN=and paste it into the app." in proc.stdout

    @pytest.mark.parametrize(
        "fields",
        [{"no_device_can_connect": False}, {"pairing_pending": False}, None],
        ids=["a-device-can-connect", "older-agent-without-the-field", "no-health-answer"],
    )
    def test_says_nothing_otherwise(self, tmp_path, fields) -> None:
        proc = self._warn(tmp_path, "$null" if fields is None else self._health(**fields))

        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert proc.stdout.split() == ["INSTALLED"]

    def test_main_warns_last_where_the_user_sees_it(self) -> None:
        body = _strip_powershell_comments(_function_body_text("Main"))
        assert -1 < body.find("Write-Completion") < body.find("Write-NoEnrolledDevice"), body


class TestUnlinkedMarker:
    @pytest.mark.parametrize("env_exists", [True, False], ids=["re-install", "first-install"])
    def test_an_install_lets_an_unlinked_agent_pair_again(self, tmp_path, env_exists) -> None:
        prefix = tmp_path / "prefix"
        run_dir = prefix / "run"
        run_dir.mkdir(parents=True)
        (run_dir / "unlinked").write_text("", encoding="utf-8")
        (run_dir / "pending_pairing.json").write_text("{}", encoding="utf-8")
        if env_exists:
            (prefix / "mobaide_agent").mkdir()
            (prefix / "mobaide_agent" / ".env").write_text("PORT=8000\n", encoding="utf-8")
        finders = "\n".join(
            f"function Find-{name}Binary {{ $null }}"
            for name in ("Claude", "Codex", "Agy", "Copilot", "Cursor", "Junie", "Pi")
        )

        # Without a release python, a first install stops at init-env. The
        # marker is gone by then.
        proc = _run_ps_file(
            tmp_path,
            ("Write-AgentEnv",),
            f"$Script:Prefix = '{_ps_quote(str(prefix))}'\n"
            "$Script:ServiceName = 'MobaideAgent'\n"
            "function Write-Info { }\n"
            "function Write-Warn { }\n"
            "function Write-Fail { throw 'init-env' }\n"
            f"{finders}\n"
            "try { Write-AgentEnv -Version '1.2.3' } catch { }\n"
            "'DONE'\n",
        )

        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert [p.name for p in run_dir.iterdir()] == ["pending_pairing.json"]
