"""Behavioural tests for how ``deploy/install.sh`` picks the agent's Python.

A suitable ``python3`` on PATH wins. Otherwise the installer puts its own
CPython under ``<prefix>/python``, unless MOBAIDE_AGENT_SKIP_PYTHON_INSTALL
is set. The download comes from a local mirror dir with a fake build whose
``bin/python3`` is a shell script, and the pinned SHA-256 is swapped for the
hash of that fake, so nothing touches the network.
"""
from __future__ import annotations

import hashlib
import os
import plistlib
import re
import shlex
import subprocess
import sys
import tarfile
from io import BytesIO
from pathlib import Path

import pytest

from test_install_script_trap import (
    _BASH,
    _DEPLOY_INSTALL_SH,
    _LOG_FUNCS,
    _python3_reporting,
    _read_install_sh_text,
    _sh_function,
    _stub,
)


pytestmark = [
    pytest.mark.skipif(_BASH is None, reason="bash unavailable on this platform"),
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX stub interpreter"),
]

_PIN_LINES_RE = re.compile(r"^MANAGED_PYTHON_(?:VERSION|BUILD)=\"[^\"]+\"$", re.M)
_TRIPLE = "x86_64-unknown-linux-gnu"


def _pin_lines() -> str:
    lines = _PIN_LINES_RE.findall(_read_install_sh_text())
    assert len(lines) == 2, lines
    return "\n".join(lines) + "\n"


def _pin(name: str) -> str:
    match = re.search(rf'^MANAGED_PYTHON_{name}="([^"]+)"$', _pin_lines(), re.M)
    assert match is not None, name
    return match.group(1)


def _managed_name() -> str:
    return f"cpython-{_pin('VERSION')}+{_pin('BUILD')}"


def _run(harness: str) -> subprocess.CompletedProcess[str]:
    assert _BASH is not None
    return subprocess.run(
        [_BASH, "-c", "set -euo pipefail\n" + harness],
        capture_output=True,
        text=True,
    )


class TestResolvePython:
    def _resolve(
        self,
        stubs: Path,
        *,
        skip: str = "",
        ensurepip_rc: int = 0,
        only_stubs_on_path: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        path = (
            f"PATH={shlex.quote(str(stubs))}\n"
            if only_stubs_on_path
            else f'PATH={shlex.quote(str(stubs))}:"$PATH"\n'
        )
        return _run(
            "PLATFORM=linux\n"
            f"MOBAIDE_AGENT_SKIP_PYTHON_INSTALL={shlex.quote(skip)}\n"
            + _LOG_FUNCS
            + f"ensure_ensurepip_available() {{ return {ensurepip_rc}; }}\n"
            + "install_managed_python() {\n"
            + "    echo MANAGED_PYTHON_INSTALLED\n"
            + "    PYTHON=/prefix/python/managed/bin/python3\n"
            + "}\n"
            + _sh_function("skip_python_install")
            + _sh_function("probe_python")
            + _sh_function("resolve_python")
            + path
            + "resolve_python\n"
            + "printf 'PYTHON=<%s>\\n' \"$PYTHON\"\n"
        )

    def test_a_suitable_python3_on_path_is_used_by_absolute_path(
        self, tmp_path: Path
    ) -> None:
        stubs = tmp_path / "bin"
        _python3_reporting(stubs, version="3.12", glibc="2.39")

        proc = self._resolve(stubs)

        assert proc.returncode == 0, proc.stderr
        assert "MANAGED_PYTHON_INSTALLED" not in proc.stdout
        assert f"PYTHON=<{stubs / 'python3'}>" in proc.stdout

    @pytest.mark.parametrize(
        "case",
        ["too-old", "missing", "no-ensurepip"],
    )
    def test_gets_its_own_python_when_python3_cannot_run_the_agent(
        self, tmp_path: Path, case: str
    ) -> None:
        stubs = tmp_path / "bin"
        stubs.mkdir()
        if case != "missing":
            _python3_reporting(
                stubs, version="3.11" if case == "too-old" else "3.13", glibc="2.39"
            )

        proc = self._resolve(
            stubs,
            ensurepip_rc=1 if case == "no-ensurepip" else 0,
            only_stubs_on_path=case == "missing",
        )

        assert proc.returncode == 0, proc.stderr
        assert "MANAGED_PYTHON_INSTALLED" in proc.stdout
        assert "PYTHON=</prefix/python/managed/bin/python3>" in proc.stdout

    @pytest.mark.parametrize(
        "skip, falls_back",
        [("", True), ("0", False), ("false", False), ("1", False)],
    )
    def test_skip_variable_turns_the_fallback_into_a_stop_with_the_reason(
        self, tmp_path: Path, skip: str, falls_back: bool
    ) -> None:
        """Any non-empty value skips, "0" and "false" too, as install.ps1
        reads the same variable with ``[bool]``."""
        stubs = tmp_path / "bin"
        _python3_reporting(stubs, version="3.11", glibc="2.39")

        proc = self._resolve(stubs, skip=skip)

        if falls_back:
            assert proc.returncode == 0, proc.stderr
            assert "MANAGED_PYTHON_INSTALLED" in proc.stdout
        else:
            assert proc.returncode != 0
            assert "MANAGED_PYTHON_INSTALLED" not in proc.stdout
            assert "Python 3.11" in proc.stderr
            assert "MOBAIDE_AGENT_SKIP_PYTHON_INSTALL" in proc.stderr


def _fake_build(python3_body: str = "exit 0") -> bytes:
    """A python-build-standalone ``install_only`` tarball: one top-level
    ``python/`` dir. Its ``bin/python3`` is a shell script."""
    buf = BytesIO()
    payload = f"#!/bin/sh\n{python3_body}\n".encode()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        info = tarfile.TarInfo("python/bin/python3")
        info.size = len(payload)
        info.mode = 0o755
        tar.addfile(info, BytesIO(payload))
    return buf.getvalue()


class TestInstallManagedPython:
    def _install(
        self,
        tmp_path: Path,
        *,
        build: bytes | None,
        pinned_sha256: str | None = None,
        uid: int | None = None,
    ) -> tuple[subprocess.CompletedProcess[str], Path]:
        """``build=None``: the mirror has no file, so any download fails.
        ``uid``: what a stub ``id -u`` reports (None: the real ``id``)."""
        prefix = tmp_path / "prefix"
        path = ""
        if uid is not None:
            stubs = tmp_path / "stubs"
            _stub(stubs, "id", f"echo {uid}")
            path = f'PATH={shlex.quote(str(stubs))}:"$PATH"\n'

        mirror = tmp_path / "mirror"
        if build is not None:
            asset = (
                mirror
                / _pin("BUILD")
                / f"{_managed_name()}-{_TRIPLE}-install_only_stripped.tar.gz"
            )
            asset.parent.mkdir(parents=True)
            asset.write_bytes(build)
            if pinned_sha256 is None:
                pinned_sha256 = hashlib.sha256(build).hexdigest()
        proc = _run(
            "PLATFORM=linux\n"
            f"MOBAIDE_AGENT_PREFIX={shlex.quote(str(prefix))}\n"
            f"MOBAIDE_AGENT_PYTHON_MIRROR={shlex.quote(str(mirror))}\n"
            + _pin_lines()
            + _LOG_FUNCS
            + f"managed_python_triple() {{ printf '%s' {_TRIPLE}; }}\n"
            + f"managed_python_sha256() {{ echo {pinned_sha256 or '0' * 64}; }}\n"
            + _sh_function("file_sha256")
            + _sh_function("download_asset")
            + _sh_function("cleanup_on_exit")
            + _sh_function("install_managed_python")
            + path
            + "trap cleanup_on_exit EXIT\n"
            + "install_managed_python\n"
            + "printf 'PYTHON=<%s>\\n' \"$PYTHON\"\n"
        )
        return proc, prefix

    def test_installs_the_pinned_build_under_the_prefix(self, tmp_path: Path) -> None:
        proc, prefix = self._install(tmp_path, build=_fake_build())

        assert proc.returncode == 0, proc.stderr
        installed = prefix / "python" / _managed_name()
        assert (installed / ".installed").is_file()
        assert f"PYTHON=<{installed / 'bin' / 'python3'}>" in proc.stdout
        assert [p.name for p in (prefix / "python").iterdir()] == [_managed_name()]

    @pytest.mark.parametrize(
        "build, pinned_sha256, message",
        [
            (_fake_build(), "f" * 64, "wrong SHA-256"),
            (_fake_build("exit 1"), None, "does not run on this computer"),
        ],
        ids=["hash-mismatch", "does-not-run"],
    )
    def test_a_bad_download_leaves_nothing_under_the_prefix(
        self, tmp_path: Path, build: bytes, pinned_sha256: str | None, message: str
    ) -> None:
        proc, prefix = self._install(
            tmp_path, build=build, pinned_sha256=pinned_sha256
        )

        assert proc.returncode != 0
        assert message in proc.stderr
        assert list((prefix / "python").iterdir()) == []

    def test_reuses_a_complete_install_without_downloading(self, tmp_path: Path) -> None:
        installed = tmp_path / "prefix" / "python" / _managed_name()
        installed.mkdir(parents=True)
        _stub(installed / "bin", "python3", "exit 0")
        (installed / ".installed").touch()

        proc, _ = self._install(tmp_path, build=None, uid=1000)

        assert proc.returncode == 0, proc.stderr
        assert f"PYTHON=<{installed / 'bin' / 'python3'}>" in proc.stdout

    def test_root_never_runs_or_keeps_an_existing_install(
        self, tmp_path: Path
    ) -> None:
        """The agent's user owns the prefix after an install. A root re-run
        must not execute that copy, even to probe it, and must replace it
        with the checked download."""
        installed = tmp_path / "prefix" / "python" / _managed_name()
        installed.mkdir(parents=True)
        ran = tmp_path / "tampered-python-ran"
        _stub(installed / "bin", "python3", f"touch {shlex.quote(str(ran))}; exit 0")
        (installed / ".installed").touch()
        (installed / "planted").touch()

        proc, _ = self._install(tmp_path, build=_fake_build(), uid=0)

        assert proc.returncode == 0, proc.stderr
        assert not ran.exists()
        assert not (installed / "planted").exists()
        assert (installed / ".installed").is_file()

    def test_a_symlinked_python_dir_is_dropped_not_followed(
        self, tmp_path: Path
    ) -> None:
        """``<prefix>/python`` pointing elsewhere: the installer must not
        reuse, replace or delete anything behind the link."""
        prefix = tmp_path / "prefix"
        prefix.mkdir()
        elsewhere = tmp_path / "elsewhere"
        target = elsewhere / _managed_name()
        target.mkdir(parents=True)
        _stub(target / "bin", "python3", "exit 0")
        (target / ".installed").touch()
        (target / "victim").touch()
        (prefix / "python").symlink_to(elsewhere, target_is_directory=True)

        proc, _ = self._install(tmp_path, build=_fake_build(), uid=1000)

        assert proc.returncode == 0, proc.stderr
        assert (target / "victim").is_file()
        assert not (prefix / "python").is_symlink()
        installed = prefix / "python" / _managed_name()
        assert (installed / ".installed").is_file()
        assert f"PYTHON=<{installed / 'bin' / 'python3'}>" in proc.stdout

    def test_replaces_an_install_that_never_completed(self, tmp_path: Path) -> None:
        installed = tmp_path / "prefix" / "python" / _managed_name()
        installed.mkdir(parents=True)
        _stub(installed / "bin", "python3", "exit 0")
        (installed / "half-written").touch()

        proc, _ = self._install(tmp_path, build=_fake_build())

        assert proc.returncode == 0, proc.stderr
        assert (installed / ".installed").is_file()
        assert not (installed / "half-written").exists()


class TestManagedPythonTriple:
    @pytest.mark.parametrize(
        "platform, machine, arm64, expected",
        [
            ("darwin", "x86_64", "1", "aarch64-apple-darwin"),
            ("darwin", "x86_64", "0", "x86_64-apple-darwin"),
            ("darwin", "arm64", "", "aarch64-apple-darwin"),
            ("linux", "aarch64", "", "aarch64-unknown-linux-gnu"),
            ("linux", "armv7l", "", None),
        ],
        ids=["rosetta-shell", "intel-mac", "apple-silicon", "linux-glibc", "no-build"],
    )
    def test_picks_the_build_for_the_hardware(
        self,
        tmp_path: Path,
        platform: str,
        machine: str,
        arm64: str,
        expected: str | None,
    ) -> None:
        """A shell under Rosetta reports x86_64 on Apple silicon; the
        installer must still get the native build."""
        stubs = tmp_path / "bin"
        _stub(stubs, "uname", f"echo {machine}")
        _stub(stubs, "sysctl", f"echo {arm64}")
        _stub(stubs, "getconf", "echo 'glibc 2.39'")

        proc = _run(
            f"PLATFORM={platform}\n"
            + _sh_function("managed_python_triple")
            + f'PATH={shlex.quote(str(stubs))}:"$PATH"\n'
            + "managed_python_triple || echo NO_BUILD\n"
        )

        assert proc.returncode == 0, proc.stderr
        assert proc.stdout == (expected if expected is not None else "NO_BUILD\n")


class TestPruneManagedPythons:
    def test_removes_only_pythons_no_release_or_staging_venv_uses(
        self, tmp_path: Path
    ) -> None:
        """A venv names its interpreter in pyvenv.cfg. The updater builds
        new releases in ``releases/.staging-*``, so a Python used only there
        must stay too. ``cpython-3.13.1`` is a name prefix of a used one and
        must still go."""
        prefix = tmp_path / "prefix"
        root = prefix / "python"
        names = {
            "used": "cpython-3.13.18+20261124",
            "staging": "cpython-3.14.2+20261201",
            "current": "cpython-3.14.3+20261210",
            "unused": "cpython-3.13.1",
        }
        for name in names.values():
            (root / name / "bin").mkdir(parents=True)
        for release, name in (("1.0.0", names["used"]), (".staging-42", names["staging"])):
            cfg = prefix / "releases" / release / "venv" / "pyvenv.cfg"
            cfg.parent.mkdir(parents=True)
            cfg.write_text(f"home = {root / name / 'bin'}\nversion = 3.13\n")
        system_cfg = prefix / "releases" / "0.9.0" / "venv" / "pyvenv.cfg"
        system_cfg.parent.mkdir(parents=True)
        system_cfg.write_text("home = /usr/bin\n")

        proc = _run(
            f"MOBAIDE_AGENT_PREFIX={shlex.quote(str(prefix))}\n"
            f"PYTHON={shlex.quote(str(root / names['current'] / 'bin' / 'python3'))}\n"
            + _LOG_FUNCS
            + _sh_function("prune_managed_pythons")
            + "prune_managed_pythons\n"
        )

        assert proc.returncode == 0, proc.stderr
        assert sorted(p.name for p in root.iterdir()) == sorted(
            [names["used"], names["staging"], names["current"]]
        )

    def test_leaves_a_symlinked_python_dir_alone(self, tmp_path: Path) -> None:
        """Root runs the prune; a link the agent's user put at
        ``<prefix>/python`` must not make it delete dirs elsewhere."""
        prefix = tmp_path / "prefix"
        prefix.mkdir()
        elsewhere = tmp_path / "elsewhere"
        (elsewhere / "cpython-3.13.1" / "bin").mkdir(parents=True)
        (prefix / "python").symlink_to(elsewhere, target_is_directory=True)

        proc = _run(
            f"MOBAIDE_AGENT_PREFIX={shlex.quote(str(prefix))}\n"
            "PYTHON=/usr/bin/python3\n"
            + _LOG_FUNCS
            + _sh_function("prune_managed_pythons")
            + "prune_managed_pythons\n"
        )

        assert proc.returncode == 0, proc.stderr
        assert (elsewhere / "cpython-3.13.1").is_dir()


_MIRROR_LINES_RE = re.compile(
    r'^(?:MANAGED_PYTHON_DEFAULT_MIRROR=.*|: "\$\{MOBAIDE_AGENT_PYTHON_MIRROR:=.*)$', re.M
)
_UNIT_PATH = '"/etc/systemd/system/mobaide-agent.service"'


class TestServicePythonMirror:
    """A non-default MOBAIDE_AGENT_PYTHON_MIRROR goes into the systemd unit and
    launchd plist. The default goes nowhere, and a value the files cannot
    hold as written is dropped with a warning."""

    def _service_files(
        self, tmp_path: Path, mirror: str | None
    ) -> tuple[subprocess.CompletedProcess[str], str, dict[str, str]]:
        """Write both service files with the mirror set to ``mirror``
        (None: unset). Return the unit text and the plist's
        ``EnvironmentVariables``. Service managers are stubs."""
        mirror_lines = _MIRROR_LINES_RE.findall(_read_install_sh_text())
        assert len(mirror_lines) == 2, mirror_lines
        unit = tmp_path / "mobaide-agent.service"
        home = tmp_path / "home"
        systemd = _sh_function("install_systemd_unit")
        assert systemd.count(_UNIT_PATH) == 1
        proc = _run(
            f"MOBAIDE_AGENT_PREFIX={shlex.quote(str(tmp_path / 'prefix'))}\n"
            f"RUN_HOME={shlex.quote(str(home))}\n"
            "RUN_USER=alice\nRUN_GROUP=staff\nRUN_UID=501\n"
            + (
                "unset MOBAIDE_AGENT_PYTHON_MIRROR\n"
                if mirror is None
                else f"MOBAIDE_AGENT_PYTHON_MIRROR={shlex.quote(mirror)}\n"
            )
            + "\n".join(mirror_lines) + "\n"
            + _LOG_FUNCS
            + "write_launcher_script() { :; }\n"
            + "install_systemd_uninstall_helper() { :; }\n"
            + "systemctl() { :; }\n"
            + "chown() { :; }\n"
            + "id() { echo 501; }\n"
            + "launchctl_user() { :; }\n"
            + "await_label_unloaded() { :; }\n"
            + _sh_function("agent_python_mirror")
            + systemd.replace(_UNIT_PATH, shlex.quote(str(unit)))
            + _sh_function("install_launchd_plist")
            + "install_systemd_unit\n"
            + "install_launchd_plist\n"
        )
        assert proc.returncode == 0, proc.stderr
        plist = home / "Library" / "LaunchAgents" / "com.mobaide.agent.plist"
        return (
            proc,
            unit.read_text(encoding="utf-8"),
            plistlib.loads(plist.read_bytes())["EnvironmentVariables"],
        )

    @pytest.mark.parametrize(
        "mirror, in_service",
        [
            (None, None),
            ("https://mirror.example.test/pbs", "https://mirror.example.test/pbs"),
            ("https://mirror.example.test/pbs\nExecStartPre=/bin/sh -c id", None),
            ("https://mirror-user:s3cret-token@mirror.example.test/pbs", None),
        ],
        ids=["default", "own-mirror", "unsafe-value", "credentials-in-url"],
    )
    def test_only_a_safe_non_default_mirror_reaches_the_service(
        self, tmp_path: Path, mirror: str | None, in_service: str | None
    ) -> None:
        proc, unit, plist_env = self._service_files(tmp_path, mirror)

        unit_mirrors = [
            line.removeprefix("Environment=MOBAIDE_AGENT_PYTHON_MIRROR=")
            for line in unit.splitlines()
            if line.startswith("Environment=MOBAIDE_AGENT_PYTHON_MIRROR=")
        ]
        assert unit_mirrors == ([in_service] if in_service else [])
        assert "ExecStartPre" not in unit
        assert plist_env.get("MOBAIDE_AGENT_PYTHON_MIRROR") == in_service
        dropped = mirror is not None and in_service is None
        assert ("MOBAIDE_AGENT_PYTHON_MIRROR" in proc.stderr) == dropped


def test_an_exported_python_staging_is_not_deleted_on_exit(tmp_path: Path) -> None:
    """cleanup_on_exit removes $PYTHON_STAGING. The script must not take it
    from the environment. The real script runs and stops early on an
    unknown OS, so the EXIT trap fires."""
    stubs = tmp_path / "bin"
    _stub(stubs, "uname", "echo Plan9")
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep").touch()
    env = dict(os.environ)
    env["PATH"] = f"{stubs}{os.pathsep}{env.get('PATH', '')}"
    env["PYTHON_STAGING"] = str(victim)
    assert _BASH is not None

    proc = subprocess.run(
        [_BASH, str(_DEPLOY_INSTALL_SH)], capture_output=True, text=True, env=env
    )

    assert proc.returncode != 0
    assert "Unsupported OS" in proc.stderr
    assert (victim / "keep").is_file()
