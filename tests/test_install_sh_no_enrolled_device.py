"""``deploy/install.sh`` on a computer that cannot serve a device yet: the
warning after a re-install that left no phone or browser enrolled, and the
marker of an agent that was removed from its account.
"""
from __future__ import annotations

import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from test_install_script_trap import (
    _BASH,
    _LOG_FUNCS,
    _sh_function,
    _sh_function_body,
    _stub,
)


pytestmark = pytest.mark.skipif(_BASH is None, reason="bash not available")

_CLI = "/opt/mobaide/bin/mobaide-agent"


def _bash(script: str) -> subprocess.CompletedProcess[str]:
    assert _BASH is not None
    return subprocess.run(
        [_BASH, "-c", "set -euo pipefail\n" + _LOG_FUNCS + script],
        capture_output=True, text=True, encoding="utf-8",
    )


class TestWarnNoEnrolledDevice:
    @staticmethod
    def _warn(health_json: str) -> subprocess.CompletedProcess[str]:
        return _bash(
            f"PYTHON={shlex.quote(sys.executable)}\n"
            f"CLI_CMD={_CLI}\n"
            + _sh_function("warn_no_enrolled_device")
            + f"warn_no_enrolled_device {shlex.quote(health_json)}\n"
            + "echo INSTALLED\n"
        )

    def test_names_the_command_that_enrols_a_device(self) -> None:
        proc = self._warn(json.dumps(
            {"status": "ok", "pairing_pending": False, "no_device_can_connect": True}
        ))

        assert proc.returncode == 0, proc.stderr
        assert "No device can connect to this computer" in proc.stderr
        assert f"Run: {_CLI} devices add" in proc.stderr
        # For a phone whose camera cannot see this screen.
        assert "copy the link\n[WARN]  and paste it into the app." in proc.stderr

    @pytest.mark.parametrize(
        "health_json",
        [
            json.dumps({"status": "ok", "no_device_can_connect": False}),
            json.dumps({"status": "ok", "pairing_pending": False}),
            "<html>502</html>",
            "",
        ],
        ids=["a-device-can-connect", "older-agent-without-the-field", "not-json", "empty"],
    )
    def test_says_nothing_otherwise_and_the_install_goes_on(self, health_json) -> None:
        proc = self._warn(health_json)

        assert (proc.returncode, proc.stderr) == (0, "")
        assert proc.stdout == "INSTALLED\n"

    def test_main_warns_last_where_the_user_sees_it(self) -> None:
        body = _sh_function_body("main")
        completed_at = body.find("print_completion")
        assert -1 < completed_at < body.find('warn_no_enrolled_device "$health_json"'), body


class TestCompletionBanner:
    @pytest.mark.parametrize(
        ("platform", "log"),
        [
            ("linux", "journalctl -u mobaide-agent -f"),
            # The agent logs to stdout, so agent.err.log lacks its warnings.
            ("darwin", "tail -f {prefix}/agent.out.log"),
        ],
    )
    def test_names_the_log_that_holds_the_messages_of_the_agent(
        self, tmp_path, platform, log
    ) -> None:
        prefix = tmp_path.as_posix()
        (tmp_path / "current_version").write_text("1.2.3", encoding="utf-8")

        proc = _bash(
            f"MOBAIDE_AGENT_PREFIX={shlex.quote(prefix)}\nPLATFORM={platform}\n"
            f"CLI_CMD={_CLI}\n" + _sh_function("print_completion") + "print_completion\n"
        )

        assert proc.returncode == 0, proc.stderr
        assert f"  Logs:    {log.format(prefix=prefix)}\n" in proc.stdout
        assert f"{_CLI} devices add" in proc.stdout


def _write_agent_env(prefix: Path) -> subprocess.CompletedProcess[str]:
    _stub_python(prefix)
    return _bash(
        f"MOBAIDE_AGENT_PREFIX={shlex.quote(prefix.as_posix())}\n"
        + _sh_function("write_agent_env")
        + "write_agent_env\n"
    )


def _stub_python(prefix: Path) -> None:
    (prefix / "current_version").write_text("1.2.3", encoding="utf-8")
    bin_dir = prefix / "releases" / "1.2.3" / "venv" / "bin"
    bin_dir.parent.mkdir(parents=True)
    _stub(bin_dir, "python", "exit 0")


class TestUnlinkedMarker:
    def test_an_install_lets_an_unlinked_agent_pair_again(self, tmp_path) -> None:
        run_dir = tmp_path / "run"
        run_dir.mkdir()
        (run_dir / "unlinked").write_text("", encoding="utf-8")
        (run_dir / "pending_pairing.json").write_text("{}", encoding="utf-8")

        proc = _write_agent_env(tmp_path)

        assert proc.returncode == 0, proc.stderr
        assert [p.name for p in run_dir.iterdir()] == ["pending_pairing.json"]

    def test_a_first_install_has_no_marker_to_remove(self, tmp_path) -> None:
        proc = _write_agent_env(tmp_path)

        assert proc.returncode == 0, proc.stderr
