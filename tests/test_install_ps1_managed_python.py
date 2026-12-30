"""Behavioural tests for how ``deploy/install.ps1`` picks the agent's Python.

A 64-bit Python 3.13+ on PATH wins, unless the agent already runs on its own
Python. Otherwise the installer puts its own CPython under
``<prefix>\\python``. Python 3.12 counts only with
MOBAIDE_AGENT_SKIP_PYTHON_INSTALL: it gets no more Windows security fixes. The
download comes from a local ``file://`` mirror with a fake build whose
SHA-256 replaces the pinned one, so nothing touches the network.
"""
from __future__ import annotations

import hashlib
import os
import sys
import tarfile
from io import BytesIO
from pathlib import Path

import pytest

from test_install_ps1 import _PS, _ps_quote, _run_ps_file, _values


pytestmark = pytest.mark.skipif(
    _PS is None,
    reason="PowerShell (powershell.exe / pwsh) unavailable on this platform",
)

_VERSION = "3.13.18"
_BUILD = "20261124"
_MANAGED = f"cpython-{_VERSION}+{_BUILD}"
_RUNNING = "cpython-3.13.9+20250601"
_TRIPLE = "x86_64-pc-windows-msvc"


def _python_on_path(directory: Path, minor: int) -> Path:
    """A ``python`` on PATH that reports Python 3.<minor>."""
    directory.mkdir(parents=True)
    if sys.platform == "win32":
        stub = directory / "python.cmd"
        stub.write_text(f"@echo 3.{minor}\r\n", encoding="ascii")
    else:
        stub = directory / "python"
        stub.write_text(f"#!/bin/sh\necho 3.{minor}\n", encoding="ascii")
        stub.chmod(0o755)
    return stub


@pytest.mark.parametrize(
    "minor, skip_python_install, on_own_python, expected",
    [
        pytest.param(12, False, False, "managed", id="python-3.12-on-path"),
        pytest.param(13, False, False, "on-path", id="python-3.13-on-path"),
        pytest.param(12, True, False, "on-path", id="python-3.12-with-skip-python-install"),
        pytest.param(
            13, False, True, "managed",
            marks=pytest.mark.skipif(sys.platform != "win32", reason="Windows paths"),
            id="agent-on-its-own-python",
        ),
    ],
)
def test_resolve_python_moves_an_agent_off_python_3_12_and_keeps_its_own_python(
    tmp_path, minor, skip_python_install, on_own_python, expected
) -> None:
    """A re-run on a computer whose winget or python.org Python is 3.12 moves
    the agent to its own Python, unless MOBAIDE_AGENT_SKIP_PYTHON_INSTALL asks
    for the one on PATH. An agent that already runs on its own Python stays
    there, also when a newer Python is on PATH by now."""
    stub = _python_on_path(tmp_path / "stubs", minor)
    prefix = tmp_path / "MobaideAgent"
    if on_own_python:
        cfg = prefix / "releases" / "0.5.0" / "venv" / "pyvenv.cfg"
        cfg.parent.mkdir(parents=True)
        cfg.write_text(
            f"home = {prefix / 'python' / _MANAGED}\ninclude-system-site-packages = false\n",
            encoding="utf-8",
        )
        (prefix / "current_version").write_text("0.5.0\n", encoding="utf-8")
    search_path = str(stub.parent)
    if sys.platform == "win32":
        search_path += ";" + str(Path(os.environ["SystemRoot"]) / "System32")
    body = (
        f"$env:PATH = '{_ps_quote(search_path)}'\n"
        f"$Script:Prefix = '{_ps_quote(str(prefix))}'\n"
        f"$Script:SkipPythonInstall = ${'true' if skip_python_install else 'false'}\n"
        "function Invoke-PythonScript { param($PythonExe, $Script, $Arguments) 'AMD64 64' }\n"
        "function Install-ManagedPython { 'MANAGED-PYTHON' }\n"
        "\"PY=$(Resolve-Python)\"\n"
    )

    result = _run_ps_file(
        tmp_path,
        (
            "Write-Info", "Write-Fail", "Get-UnsupportedPythonBuild", "Find-Python", "Test-IsManagedPython",
            "Test-AgentOnManagedPython", "Resolve-Python",
        ),
        body,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert _values(result.stdout)["PY"] == (
        "MANAGED-PYTHON" if expected == "managed" else str(stub)
    )


@pytest.mark.parametrize(
    "build, skip_python_install, expected",
    [
        pytest.param("AMD64 64", False, "on-path", id="64-bit"),
        pytest.param("x86 32", False, "managed", id="32-bit"),
        pytest.param("x86 32", True, "on-path", id="32-bit-with-skip-python-install"),
    ],
)
def test_resolve_python_gets_its_own_python_instead_of_a_32_bit_one_on_path(
    tmp_path, build, skip_python_install, expected
) -> None:
    """A Python 3.13 on PATH the agent has no binary packages for (32-bit)
    is passed over for the agent's own Python, as in install.sh. With
    MOBAIDE_AGENT_SKIP_PYTHON_INSTALL it is still the one picked, so
    Assert-SupportedPython stops the install with the cause."""
    stub = _python_on_path(tmp_path / "stubs", 13)
    search_path = str(stub.parent)
    if sys.platform == "win32":
        search_path += ";" + str(Path(os.environ["SystemRoot"]) / "System32")
    body = (
        f"$env:PATH = '{_ps_quote(search_path)}'\n"
        f"$Script:Prefix = '{_ps_quote(str(tmp_path / 'MobaideAgent'))}'\n"
        f"$Script:SkipPythonInstall = ${'true' if skip_python_install else 'false'}\n"
        "function Invoke-PythonScript { param($PythonExe, $Script, $Arguments) "
        f"'{_ps_quote(build)}' }}\n"
        "function Install-ManagedPython { 'MANAGED-PYTHON' }\n"
        "\"PY=$(Resolve-Python)\"\n"
    )

    result = _run_ps_file(
        tmp_path,
        (
            "Write-Info", "Write-Fail", "Get-UnsupportedPythonBuild", "Find-Python",
            "Test-IsManagedPython", "Test-AgentOnManagedPython", "Resolve-Python",
        ),
        body,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert _values(result.stdout)["PY"] == (
        "MANAGED-PYTHON" if expected == "managed" else str(stub)
    )


def _fake_windows_build(marker: bytes = b"fake") -> bytes:
    """A python-build-standalone ``install_only`` archive for Windows: one
    top-level ``python/`` folder with the interpreters."""
    buf = BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name in ("python/python.exe", "python/pythonw.exe"):
            data = marker + b" " + name.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, BytesIO(data))
    return buf.getvalue()


def _serve(mirror: Path, archive: bytes) -> None:
    """Put ``archive`` where the installer, the release tool and the
    updater look for the pinned build in a mirror."""
    path = mirror / _BUILD / f"{_MANAGED}-{_TRIPLE}-install_only_stripped.tar.gz"
    path.parent.mkdir(parents=True)
    path.write_bytes(archive)


def _install_managed_python(
    tmp_path: Path, prefix: Path, mirror: Path, sha256: str, setup: str = ""
):
    body = setup + (
        f"$Script:Prefix = '{_ps_quote(str(prefix))}'\n"
        f"$Script:PythonMirror = '{_ps_quote(mirror.as_uri())}'\n"
        f"$Script:ManagedPythonVersion = '{_VERSION}'\n"
        f"$Script:ManagedPythonBuild = '{_BUILD}'\n"
        f"$Script:ManagedPythonSha256 = @{{ '{_TRIPLE}' = '{sha256}' }}\n"
        f"function Get-ManagedPythonTriple {{ '{_TRIPLE}' }}\n"
        # The fake build's python.exe does not run.
        "function Test-PythonCanBuildVenv { param($PythonExe) "
        "Test-Path -LiteralPath $PythonExe -PathType Leaf }\n"
        "\"PY=$(Install-ManagedPython)\"\n"
    )
    return _run_ps_file(
        tmp_path,
        (
            "Write-Info", "Write-Fail", "Invoke-AgentDownload",
            "Test-ManagedPythonTree", "Install-ManagedPython",
        ),
        body,
    )


_windows_only = pytest.mark.skipif(
    sys.platform != "win32", reason="unpacks with the tar.exe of Windows"
)


@_windows_only
@pytest.mark.parametrize("case", ["verified-download", "complete-tree-reused", "junction-at-python-dir"])
def test_install_managed_python_puts_the_pinned_build_into_the_prefix(tmp_path, case) -> None:
    """The verified build lands in ``<prefix>\\python\\cpython-<version>+<build>``
    with its ``.installed`` marker and no staging folder left. A complete
    tree of the pinned build is reused without a download. A junction at
    ``<prefix>\\python`` is removed, never followed: the folder it points to
    keeps its files and gets no Python."""
    import _winapi

    prefix = tmp_path / "MobaideAgent"
    prefix.mkdir()
    mirror = tmp_path / "mirror"
    build = _fake_windows_build()
    tree = prefix / "python" / _MANAGED
    elsewhere = tmp_path / "elsewhere"
    if case == "complete-tree-reused":
        tree.mkdir(parents=True)
        (tree / "python.exe").write_bytes(b"installed earlier")
        (tree / ".installed").write_text("", encoding="utf-8")
        mirror.mkdir()
    else:
        _serve(mirror, build)
    if case == "junction-at-python-dir":
        elsewhere.mkdir()
        (elsewhere / "keep.txt").write_text("mine", encoding="utf-8")
        _winapi.CreateJunction(str(elsewhere), str(prefix / "python"))

    result = _install_managed_python(tmp_path, prefix, mirror, hashlib.sha256(build).hexdigest())

    assert result.returncode == 0, result.stdout + result.stderr
    assert _values(result.stdout)["PY"] == str(tree / "python.exe")
    assert (tree / ".installed").is_file()
    assert [p.name for p in (prefix / "python").iterdir()] == [_MANAGED]
    assert (tree / "python.exe").read_bytes() == (
        b"installed earlier" if case == "complete-tree-reused" else b"fake python/python.exe"
    )
    if case == "junction-at-python-dir":
        assert not (prefix / "python").is_junction()
        assert [p.name for p in elsewhere.iterdir()] == ["keep.txt"]


@_windows_only
@pytest.mark.parametrize(
    "served, message",
    [(_fake_windows_build(b"tampered"), "wrong SHA-256"), (None, "Could not download Python")],
    ids=["sha256-mismatch", "download-failed"],
)
def test_install_managed_python_stops_without_a_verified_download(
    tmp_path, served: bytes | None, message: str
) -> None:
    """A download that fails or does not match the pinned SHA-256 stops the
    install before anything moves into place: no pinned tree, no staging
    folder, and the Python the agent runs on now is untouched."""
    prefix = tmp_path / "MobaideAgent"
    running = prefix / "python" / _RUNNING
    running.mkdir(parents=True)
    (running / "python.exe").write_bytes(b"running")
    (running / ".installed").write_text("", encoding="utf-8")
    mirror = tmp_path / "mirror"
    mirror.mkdir()
    if served is not None:
        _serve(mirror, served)

    result = _install_managed_python(
        tmp_path, prefix, mirror, hashlib.sha256(_fake_windows_build()).hexdigest()
    )

    assert result.returncode == 1, result.stdout
    assert message in result.stderr
    assert "PY" not in _values(result.stdout)
    assert [p.name for p in (prefix / "python").iterdir()] == [_RUNNING]
    assert (running / "python.exe").read_bytes() == b"running"


@_windows_only
def test_install_managed_python_takes_tar_from_the_system_directory(tmp_path) -> None:
    """The elevated installer has the environment of the user's profile,
    which unelevated programs can change, so the tar.exe that unpacks the
    agent's Python never comes from a %SystemRoot% pointed elsewhere."""
    prefix = tmp_path / "MobaideAgent"
    prefix.mkdir()
    mirror = tmp_path / "mirror"
    build = _fake_windows_build()
    _serve(mirror, build)
    planted = tmp_path / "planted"
    (planted / "System32").mkdir(parents=True)
    sha256 = hashlib.sha256(build).hexdigest()

    result = _install_managed_python(
        tmp_path, prefix, mirror, sha256,
        setup=(
            f"$env:SystemRoot = '{_ps_quote(str(planted))}'\n"
            # Windows PowerShell cannot hash without the real %SystemRoot%, and
            # the SHA-256 check has tests of its own. The stub is global and
            # defined after the module loads, or the module's one is called.
            "Import-Module Microsoft.PowerShell.Utility\n"
            f"function global:Get-FileHash {{ [pscustomobject]@{{ Hash = '{sha256}' }} }}\n"
        ),
    )

    assert result.returncode == 0, result.stdout + result.stderr
    tree = prefix / "python" / _MANAGED
    assert _values(result.stdout)["PY"] == str(tree / "python.exe")
    assert (tree / "python.exe").read_bytes() == b"fake python/python.exe"
