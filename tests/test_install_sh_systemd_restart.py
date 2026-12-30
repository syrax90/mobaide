"""``install_systemd_unit`` must restart an agent that systemd gave up on.

After StartLimitBurst crashes inside StartLimitIntervalSec, systemd refuses
every start of the unit, a manual ``systemctl restart`` too, until its failed
state is reset. The installer runs under ``set -euo pipefail``, so a re-run
meant to repair such an agent stopped there. ``systemctl`` is a shell
function that behaves this way and logs its calls.
"""
from __future__ import annotations

import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from test_install_script_trap import _BASH, _LOG_FUNCS, _sh_function


pytestmark = [
    pytest.mark.skipif(_BASH is None, reason="bash unavailable on this platform"),
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths in the unit"),
]

_UNIT_PATH = '"/etc/systemd/system/mobaide-agent.service"'


def _install_unit(
    tmp_path: Path, *, start_limit_hit: bool, reset_failed_rc: int
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Run ``install_systemd_unit`` against a fake ``systemctl``. With
    ``start_limit_hit``, ``restart`` fails until a ``reset-failed`` that
    succeeded. Return the result and the ``systemctl`` calls."""
    calls = tmp_path / "systemctl.calls"
    reset = tmp_path / "reset-done"
    body = _sh_function("install_systemd_unit")
    assert body.count(_UNIT_PATH) == 1
    systemctl = (
        "systemctl() {\n"
        f'    echo "$*" >> {shlex.quote(str(calls))}\n'
        '    case "$1" in\n'
        "    reset-failed)\n"
        f"        [ {reset_failed_rc} -eq 0 ] && touch {shlex.quote(str(reset))} && return 0\n"
        '        echo "Failed to reset failed state of unit $2." >&2\n'
        f"        return {reset_failed_rc} ;;\n"
        "    restart)\n"
        f"        if {'true' if start_limit_hit else 'false'} "
        f"&& [ ! -e {shlex.quote(str(reset))} ]; then\n"
        '            echo "Job for $2.service failed: start-limit-hit" >&2\n'
        "            return 1\n"
        "        fi ;;\n"
        "    esac\n"
        "}\n"
    )
    harness = (
        "set -euo pipefail\n"
        f"MOBAIDE_AGENT_PREFIX={shlex.quote(str(tmp_path / 'prefix'))}\n"
        f"RUN_HOME={shlex.quote(str(tmp_path / 'home'))}\n"
        "RUN_USER=alice\nRUN_GROUP=staff\n"
        + _LOG_FUNCS
        + "write_launcher_script() { :; }\n"
        + "agent_python_mirror() { :; }\n"
        + "install_systemd_uninstall_helper() { :; }\n"
        + "chown() { :; }\n"
        + systemctl
        + body.replace(_UNIT_PATH, shlex.quote(str(tmp_path / "mobaide-agent.service")))
        + "install_systemd_unit\n"
        + "echo INSTALLER-CONTINUED\n"
    )
    assert _BASH is not None
    proc = subprocess.run([_BASH, "-c", harness], capture_output=True, text=True)
    logged = calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []
    return proc, logged


@pytest.mark.parametrize(
    "start_limit_hit, reset_failed_rc",
    [(True, 0), (False, 1)],
    ids=["unit-in-start-limit-hit", "reset-failed-refused"],
)
def test_rerun_restarts_the_agent_and_goes_on(
    tmp_path: Path, start_limit_hit: bool, reset_failed_rc: int
) -> None:
    proc, calls = _install_unit(
        tmp_path, start_limit_hit=start_limit_hit, reset_failed_rc=reset_failed_rc
    )

    assert proc.returncode == 0, proc.stderr
    assert "INSTALLER-CONTINUED" in proc.stdout
    assert "Failed to reset failed state" not in proc.stderr
    assert "reset-failed mobaide-agent" in calls
    assert calls.index("reset-failed mobaide-agent") < calls.index(
        "restart mobaide-agent"
    )
