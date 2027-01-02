"""Behavioural tests for helper functions in ``deploy/install.sh``.

Each test copies one function out of the script, runs it under bash with
stub commands on ``PATH`` and checks what it did. The function text is
embedded in the harness directly (not ``source <(sed ...)``): process
substitution sourcing defines nothing on macOS bash 3.2.

Also the shared bash lookup and function extractor for the other
``test_install_sh*.py`` modules.
"""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from functools import cache
from pathlib import Path

import pytest


def _find_real_bash() -> str | None:
    """On Windows, skip the WSL ``bash.exe`` stub and use Git Bash."""
    if sys.platform != "win32":
        return shutil.which("bash")

    for candidate in (
        r"C:\Program Files\Git\bin\bash.exe",
        r"C:\Program Files\Git\usr\bin\bash.exe",
        r"C:\Program Files (x86)\Git\bin\bash.exe",
        os.environ.get("PROGRAMFILES", "") + r"\Git\bin\bash.exe",
    ):
        if candidate and Path(candidate).is_file():
            return candidate
    return None


_BASH = _find_real_bash()

pytestmark = pytest.mark.skipif(
    _BASH is None,
    reason="bash unavailable on this platform",
)

_POSIX_STUBS = pytest.mark.skipif(
    sys.platform == "win32",
    reason="stub-script PATH shadowing relies on POSIX chmod",
)

_REPO_ROOT = Path(__file__).resolve().parent.parent
_DEPLOY_INSTALL_SH = _REPO_ROOT / "deploy" / "install.sh"


@cache
def _read_install_sh_text() -> str:
    assert _DEPLOY_INSTALL_SH.is_file(), (
        f"missing install script: {_DEPLOY_INSTALL_SH}"
    )
    return _DEPLOY_INSTALL_SH.read_text(encoding="utf-8")


@cache
def _sh_function_body(name: str) -> str:
    """Body of the top-level ``<name>() {`` in ``deploy/install.sh``.

    Brace counter rather than a regex, so ``{...}`` inside heredocs and
    strings does not end the body early.
    """
    text = _read_install_sh_text()
    needle = f"\n{name}() {{\n"
    start = text.find(needle)
    assert start != -1, (
        f"function {name!r} not found in {_DEPLOY_INSTALL_SH}"
    )
    body_start = start + len(needle)
    depth = 1
    i = body_start
    while i < len(text) and depth > 0:
        c = text[i]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return text[body_start:i]
        i += 1
    raise AssertionError(f"unbalanced braces in {name}() body")


def _sh_function(name: str) -> str:
    return f"{name}() {{\n{_sh_function_body(name)}\n}}\n"


_LOG_FUNCS = (
    "info()  { printf '[INFO]  %s\\n' \"$*\"; }\n"
    "warn()  { printf '[WARN]  %s\\n' \"$*\" >&2; }\n"
    "error() { printf '[ERROR] %s\\n' \"$*\" >&2; }\n"
    "fail()  { error \"$*\"; exit 1; }\n"
)


def _stub(directory: Path, name: str, body: str) -> None:
    directory.mkdir(exist_ok=True)
    path = directory / name
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)


def _python3_failing_first_call(directory: Path) -> None:
    """``python3`` stub: the first ``import`` probe fails, later ones pass."""
    count = directory / "py_count"
    _stub(
        directory,
        "python3",
        f"n=$(cat '{count}' 2>/dev/null || echo 0)\n"
        f"echo $((n+1)) > '{count}'\n"
        '[ "$n" = "0" ] && exit 1\n'
        "exit 0",
    )


def _python3_reporting(
    directory: Path, *, version: str, glibc: str, build: str | None = None
) -> None:
    """``python3`` stub for ``probe_python``: it reports the Python
    ``version``, the glibc version ``glibc`` (empty: another C library) and,
    when given, the CPU and pointer size ``build`` (``"armv7l 32"``).
    Every other call goes to the real interpreter, so the version comparison
    of the script itself runs."""
    build_case = f"    *calcsize*) echo '{build}' ;;\n" if build is not None else ""
    _stub(
        directory,
        "python3",
        'case "$2" in\n'
        f"    *version_info*) echo {version} ;;\n"
        f"    *libc_ver*) echo '{glibc}' ;;\n"
        + build_case
        + f'    *) exec {shlex.quote(sys.executable)} "$@" ;;\n'
        "esac",
    )


def _run_function(
    name: str,
    stubs: Path,
    *,
    uid: int | None = None,
    prefix: str = "/opt/mobaide",
    version: str = "3.12",
    only_stubs_on_path: bool = False,
    epilogue: str = "",
    platform: str = "linux",
    args: str = "",
    skip_python_install: bool = False,
) -> subprocess.CompletedProcess[str]:
    assert _BASH is not None
    path = (
        f"PATH={shlex.quote(str(stubs))}\n"
        if only_stubs_on_path
        else f'PATH={shlex.quote(str(stubs))}:"$PATH"\n'
    )
    harness = (
        "set -euo pipefail\n"
        f"PLATFORM={platform}\n"
        f"MOBAIDE_AGENT_PREFIX={shlex.quote(prefix)}\n"
        f"version={version}\n"
        "PYTHON=python3\n"
        f"MOBAIDE_AGENT_SKIP_PYTHON_INSTALL={'1' if skip_python_install else ''}\n"
        + _LOG_FUNCS
        + (f"id() {{ echo {uid}; }}\n" if uid is not None else "")
        + _sh_function("skip_python_install")
        + _sh_function(name)
        + path
        + f"{name} {args}\n"
        + epilogue
    )
    return subprocess.run([_BASH, "-c", harness], capture_output=True, text=True)


def test_install_script_passes_bash_syntax_check() -> None:
    assert _BASH is not None
    proc = subprocess.run(
        [_BASH, "-n", str(_DEPLOY_INSTALL_SH)], capture_output=True, text=True
    )
    assert proc.returncode == 0, proc.stderr


class TestCleanupOnExit:
    """``main()`` installs ``cleanup_on_exit`` as the EXIT trap. A ``set -e``
    abort mid-stage must remove the scratch dirs and put a moved-aside
    release back, and the trap must not trip ``set -u`` when it fires
    before any of its variables exist."""

    def _run(self, assignments: str) -> subprocess.CompletedProcess[str]:
        assert _BASH is not None
        harness = (
            "set -euo pipefail\n"
            + _sh_function("cleanup_on_exit")
            + "trap cleanup_on_exit EXIT\n"
            + "stage() {\n" + assignments + "    false\n}\n"
            + "stage\n"
        )
        return subprocess.run(
            [_BASH, "-c", harness], capture_output=True, text=True
        )

    def test_abort_restores_the_previous_release_and_removes_scratch(
        self, tmp_path: Path
    ) -> None:
        releases = tmp_path / "releases"
        backup = releases / ".old-0.2.0-123"
        backup.mkdir(parents=True)
        (backup / ".installed").write_text("0.2.0")
        half_built = releases / "0.2.0"
        half_built.mkdir()
        (half_built / "partial").write_text("x")
        scratch = tmp_path / "scratch"
        scratch.mkdir()
        bootstrap = tmp_path / "bootstrap"
        bootstrap.mkdir()

        proc = self._run(
            f"    tmpdir={shlex.quote(str(scratch))}\n"
            f"    BOOTSTRAP_DIR={shlex.quote(str(bootstrap))}\n"
            f"    release_dir={shlex.quote(str(half_built))}\n"
            f"    release_backup={shlex.quote(str(backup))}\n"
        )

        assert proc.returncode != 0
        assert "unbound variable" not in proc.stderr
        assert not scratch.exists()
        assert not bootstrap.exists()
        assert not backup.exists()
        assert (half_built / ".installed").read_text() == "0.2.0"
        assert not (half_built / "partial").exists()

    def test_abort_before_any_variable_is_set_is_quiet(self) -> None:
        proc = self._run("    :\n")

        assert proc.returncode == 1
        assert proc.stderr == ""


@_POSIX_STUBS
class TestEnsureEnsurepipAvailable:
    def test_is_a_noop_when_ensurepip_already_imports(self, tmp_path: Path) -> None:
        stubs = tmp_path / "bin"
        marker = tmp_path / "apt_was_called"
        _stub(stubs, "python3", "exit 0")
        _stub(stubs, "apt-get", f"echo called > '{marker}'")

        proc = _run_function("ensure_ensurepip_available", stubs, uid=0)

        assert proc.returncode == 0, proc.stderr
        assert not marker.exists()

    def test_non_root_fails_naming_the_versioned_package_and_prefix(
        self, tmp_path: Path
    ) -> None:
        stubs = tmp_path / "bin"
        _stub(stubs, "python3", "exit 1")

        proc = _run_function(
            "ensure_ensurepip_available",
            stubs,
            uid=1000,
            prefix="/home/alice/.mobaide",
            version="3.13",
            skip_python_install=True,
        )

        assert proc.returncode != 0
        assert "without root" in proc.stderr
        assert "python3.13-venv" in proc.stderr
        assert "/home/alice/.mobaide" in proc.stderr

    def test_apt_refreshes_first_then_tries_the_versioned_package(
        self, tmp_path: Path
    ) -> None:
        stubs = tmp_path / "bin"
        log = tmp_path / "apt.log"
        _python3_failing_first_call(stubs)
        _stub(stubs, "apt-get", f"printf '%s\\n' \"$*\" >> '{log}'")

        proc = _run_function("ensure_ensurepip_available", stubs, uid=0)

        assert proc.returncode == 0, proc.stderr
        calls = log.read_text().splitlines()
        assert calls[0].startswith("update"), calls
        installs = [c for c in calls if c.startswith("install")]
        assert installs and "python3.12-venv" in installs[0], calls

    def test_a_failing_apt_update_does_not_block_the_install(
        self, tmp_path: Path
    ) -> None:
        stubs = tmp_path / "bin"
        _python3_failing_first_call(stubs)
        _stub(
            stubs,
            "apt-get",
            'if [ "$1" = "update" ]; then echo "W: mirror down" >&2; exit 100; fi\n'
            "exit 0",
        )

        proc = _run_function("ensure_ensurepip_available", stubs, uid=0)

        assert proc.returncode == 0, proc.stderr
        assert "Package manager invocation failed" not in proc.stderr

    def test_total_failure_surfaces_the_package_manager_output(
        self, tmp_path: Path
    ) -> None:
        stubs = tmp_path / "bin"
        sentinel = "E: APT_SENTINEL_dpkg_was_locked_by_another_process"
        _stub(stubs, "python3", "exit 1")
        _stub(
            stubs,
            "apt-get",
            'if [ "$1" = "update" ]; then exit 0; fi\n'
            f"echo '{sentinel}' >&2\n"
            "exit 100",
        )

        proc = _run_function(
            "ensure_ensurepip_available", stubs, uid=0, skip_python_install=True
        )

        assert proc.returncode != 0
        assert sentinel in proc.stderr
        assert "Package manager invocation failed" in proc.stderr

    def test_no_package_manager_on_path_fails(self, tmp_path: Path) -> None:
        stubs = tmp_path / "bin"
        _stub(stubs, "python3", "exit 1")

        proc = _run_function(
            "ensure_ensurepip_available",
            stubs,
            uid=0,
            only_stubs_on_path=True,
            skip_python_install=True,
        )

        assert proc.returncode != 0
        assert "No supported package manager found" in proc.stderr

    def test_fails_when_ensurepip_is_still_missing_after_the_install(
        self, tmp_path: Path
    ) -> None:
        stubs = tmp_path / "bin"
        _stub(stubs, "python3", "exit 1")
        _stub(stubs, "apt-get", "exit 0")

        proc = _run_function(
            "ensure_ensurepip_available", stubs, uid=0, skip_python_install=True
        )

        assert proc.returncode != 0
        assert "still fails" in proc.stderr

    @pytest.mark.parametrize(
        "uid, apt_get",
        [(1000, None), (0, None), (0, "exit 100"), (0, "exit 0")],
        ids=["not-root", "no-package-manager", "package-install-fails", "still-missing"],
    )
    def test_reports_failure_without_stopping_so_the_installer_gets_python(
        self, tmp_path: Path, uid: int, apt_get: str | None
    ) -> None:
        """Without MOBAIDE_AGENT_SKIP_PYTHON_INSTALL the installer can fall
        back to its own Python, so a python3 that cannot get ensurepip must
        not stop the install here."""
        stubs = tmp_path / "bin"
        _stub(stubs, "python3", "exit 1")
        if apt_get is not None:
            _stub(stubs, "apt-get", apt_get)

        proc = _run_function(
            "ensure_ensurepip_available",
            stubs,
            uid=uid,
            only_stubs_on_path=apt_get is None,
            args="|| echo RETURNED_1",
        )

        assert proc.returncode == 0, proc.stderr
        assert "RETURNED_1" in proc.stdout
        assert "[ERROR]" not in proc.stderr


_PRINT_PROBLEM = "printf 'PYTHON_PROBLEM=<%s>\\n' \"$PYTHON_PROBLEM\"\n"


@_POSIX_STUBS
class TestProbePython:
    """One dependency has binary packages for Python 3.15 on glibc Linux
    only from glibc 2.39, and the agent installs from binary packages only.
    The Python check must refuse such a python3 with the cause (so the
    installer gets its own Python or stops), not fail later inside pip."""

    @pytest.mark.parametrize(
        "version, glibc",
        [("3.15", "2.35"), ("3.16", "2.38")],
        ids=["python-3.15", "later-python"],
    )
    def test_refuses_a_new_python_on_an_older_glibc(
        self, tmp_path: Path, version: str, glibc: str
    ) -> None:
        stubs = tmp_path / "bin"
        _python3_reporting(stubs, version=version, glibc=glibc)

        proc = _run_function(
            "probe_python", stubs, args="python3", epilogue=_PRINT_PROBLEM
        )

        assert proc.returncode == 0, proc.stderr
        assert f"glibc {glibc})>" in proc.stdout
        assert "glibc 2.39" in proc.stdout

    @pytest.mark.parametrize(
        "version, glibc",
        [("3.15", "2.39"), ("3.15", "2.41"), ("3.14", "2.35"), ("3.15", "")],
        ids=["oldest-glibc-with-wheels", "newer-glibc", "older-python", "not-glibc"],
    )
    def test_accepts_every_combination_that_has_binary_packages(
        self, tmp_path: Path, version: str, glibc: str
    ) -> None:
        stubs = tmp_path / "bin"
        _python3_reporting(stubs, version=version, glibc=glibc)

        proc = _run_function(
            "probe_python", stubs, args="python3", epilogue=_PRINT_PROBLEM
        )

        assert proc.returncode == 0, proc.stderr
        assert "PYTHON_PROBLEM=<>" in proc.stdout

    @pytest.mark.parametrize(
        "build, refused",
        [
            ("armv7l 32", True),
            ("aarch64 32", True),
            ("x86_64 32", True),
            ("s390x 64", True),
            ("aarch64 64", False),
            ("arm64 64", False),
            ("x86_64 64", False),
        ],
    )
    def test_refuses_a_python_that_has_no_binary_packages(
        self, tmp_path: Path, build: str, refused: bool
    ) -> None:
        """The dependency lock has binary packages for 64-bit Python on
        x86-64 and ARM64 only. A 64-bit kernel can run a 32-bit Python
        (Raspberry Pi OS), so the Python itself is asked, not ``uname``."""
        stubs = tmp_path / "bin"
        _python3_reporting(stubs, version="3.12", glibc="2.39", build=build)

        proc = _run_function(
            "probe_python", stubs, args="python3", epilogue=_PRINT_PROBLEM
        )

        assert proc.returncode == 0, proc.stderr
        if refused:
            assert "64-bit Python on an x86-64 or ARM64" in proc.stdout
        else:
            assert "PYTHON_PROBLEM=<>" in proc.stdout


@_POSIX_STUBS
class TestCheckMacosVersion:
    """The dependency lock has binary packages from macOS 11 on, and the
    agent installs from binary packages only. The installer must stop on an
    older macOS with the cause, not later inside pip."""

    @pytest.mark.parametrize("macos", ["10.13.6", "10.15.7"])
    def test_refuses_macos_older_than_11(self, tmp_path: Path, macos: str) -> None:
        stubs = tmp_path / "bin"
        _stub(stubs, "sw_vers", f"echo {macos}")

        proc = _run_function("check_macos_version", stubs, platform="darwin")

        assert proc.returncode != 0
        assert f"macOS {macos}" in proc.stderr
        assert "needs macOS 11 or newer" in proc.stderr

    @pytest.mark.parametrize(
        "macos, platform",
        [("11.0.1", "darwin"), ("26.5.2", "darwin"), ("10.15.7", "linux")],
        ids=["oldest-supported", "current", "not-macos"],
    )
    def test_accepts_macos_11_and_newer_and_other_systems(
        self, tmp_path: Path, macos: str, platform: str
    ) -> None:
        stubs = tmp_path / "bin"
        _stub(stubs, "sw_vers", f"echo {macos}")

        proc = _run_function("check_macos_version", stubs, platform=platform)

        assert proc.returncode == 0, proc.stderr
        assert proc.stderr == ""


@_POSIX_STUBS
class TestRunAsUserIsKnownBeforeTheDownloads:
    """The installer stopped a root login only after the full download, and
    the commands it printed set the user for ``curl``, not for the script, so
    they failed again. Here ``curl`` serves the installer itself: the printed
    command must carry the user into it, past the point of the first stop."""

    @pytest.mark.parametrize("uid", [0, 1000], ids=["root-login", "no-root-and-no-sudo"])
    def test_stops_first_and_prints_a_command_that_works_as_root(
        self, tmp_path: Path, uid: int
    ) -> None:
        assert _BASH is not None
        script = tmp_path / "install.sh"
        script.write_text(
            "set -euo pipefail\n"
            "PLATFORM=linux\n"
            "MOBAIDE_AGENT_PREFIX=/opt/mobaide\n"
            "MOBAIDE_AGENT_INSTALL_URL=https://get.example.com/install.sh\n"
            ': "${MOBAIDE_RUN_AS_USER:=}"\n'
            + _LOG_FUNCS
            + "".join(
                f"{name}() {{ :; }}\n"
                for name in ("cleanup_on_exit", "detect_platform", "check_macos_version",
                             "check_command")
            )
            + "resolve_python() { echo \"DOWNLOADS_FOR=$RUN_USER\"; exit 0; }\n"
            + _sh_function("require_root_when_writing_system_dir")
            + _sh_function("resolve_run_as_user")
            + _sh_function("resolve_run_as_user_macos")
            + _sh_function("main")
            + "main\n",
            encoding="utf-8",
        )
        stubs = tmp_path / "bin"
        _stub(
            stubs,
            "id",
            'case "$*" in\n'
            '    -u) echo "$STUB_UID" ;;\n'
            "    -un) echo alice ;;\n"
            "    '-gn alice') echo staff ;;\n"
            "    alice) ;;\n"
            "    *) exit 1 ;;\n"
            "esac",
        )
        _stub(stubs, "getent", "echo alice:x:1000:1000::/home/alice:/bin/bash")
        _stub(stubs, "curl", f"exec cat {shlex.quote(str(script))}")
        for tool in ("bash", "cat", "cut"):
            real = shutil.which(tool)
            assert real is not None
            (stubs / tool).symlink_to(real)

        def run(command: str, as_uid: int) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [_BASH, "-c", command],
                capture_output=True,
                text=True,
                env={"PATH": str(stubs), "STUB_UID": str(as_uid)},
            )

        stopped = run("curl -fsSL https://get.example.com/install.sh | bash", uid)

        assert stopped.returncode != 0
        assert "DOWNLOADS_FOR=" not in stopped.stdout
        printed = [
            line for line in stopped.stderr.splitlines() if "| MOBAIDE_RUN_AS_USER=" in line
        ]
        assert len(printed) == 1, stopped.stderr

        followed = run(printed[0], 0)

        assert followed.returncode == 0, followed.stderr
        assert "DOWNLOADS_FOR=alice" in followed.stdout.splitlines()


@_POSIX_STUBS
class TestResolveVerifierPython:
    """``BOOTSTRAP_DIR`` feeds the EXIT trap's ``rm -rf``: the fast path must
    leave it empty and never create a temp dir."""

    def _stubs(self, tmp_path: Path, python_rc: int) -> tuple[Path, Path]:
        stubs = tmp_path / "bin"
        marker = tmp_path / "mktemp_was_called"
        _stub(stubs, "python3", f"exit {python_rc}")
        _stub(stubs, "mktemp", f"echo \"$*\" > '{marker}'\nexit 1")
        return stubs, marker

    def test_fast_path_uses_python3_and_creates_nothing(self, tmp_path: Path) -> None:
        stubs, marker = self._stubs(tmp_path, python_rc=0)

        proc = _run_function(
            "resolve_verifier_python",
            stubs,
            epilogue=(
                "printf 'VERIFIER_PYTHON=<%s>\\n' \"$VERIFIER_PYTHON\"\n"
                "printf 'BOOTSTRAP_DIR=<%s>\\n' \"$BOOTSTRAP_DIR\"\n"
            ),
        )

        assert proc.returncode == 0, proc.stderr
        assert not marker.exists()
        assert "VERIFIER_PYTHON=<python3>" in proc.stdout
        assert "BOOTSTRAP_DIR=<>" in proc.stdout

    def test_slow_path_creates_a_temp_dir(self, tmp_path: Path) -> None:
        stubs, marker = self._stubs(tmp_path, python_rc=1)

        proc = _run_function("resolve_verifier_python", stubs)

        assert proc.returncode != 0
        assert marker.exists()
        assert "-d" in marker.read_text()

    def test_slow_path_installs_only_the_pinned_requirements_by_hash(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """This library checks the manifest signature, so another copy of it
        could pass a forged manifest. The slow path installs the list that
        the script pins, by hash and from binary packages only."""
        assert _BASH is not None
        monkeypatch.setenv("TMPDIR", str(tmp_path))
        stubs = tmp_path / "bin"
        pip_args = tmp_path / "pip_args"
        installed_from = tmp_path / "installed_from"
        _stub(
            stubs,
            "python3",
            '[ "$1" = "-c" ] && exit 1\n'
            '[ "$1" = "-m" ] && [ "$2" = "venv" ] || exit 2\n'
            'mkdir -p "$3/bin"\n'
            "cat > \"$3/bin/pip\" <<'PIP'\n"
            "#!/bin/sh\n"
            f"printf '%s\\n' \"$@\" > '{pip_args}'\n"
            'for last in "$@"; do :; done\n'
            f"cp \"$last\" '{installed_from}'\n"
            "PIP\n"
            'chmod +x "$3/bin/pip"',
        )
        harness = (
            "set -euo pipefail\n"
            "version=3.12\n"
            "PYTHON=python3\n"
            + _LOG_FUNCS
            + _sh_function("write_verifier_requirements")
            + _sh_function("resolve_verifier_python")
            + f'PATH={shlex.quote(str(stubs))}:"$PATH"\n'
            + "resolve_verifier_python\n"
            + "printf 'VERIFIER_PYTHON=<%s>\\n' \"$VERIFIER_PYTHON\"\n"
            + 'rm -rf "$BOOTSTRAP_DIR"\n'
        )

        proc = subprocess.run([_BASH, "-c", harness], capture_output=True, text=True)

        assert proc.returncode == 0, proc.stderr
        args = pip_args.read_text().splitlines()
        assert args[0] == "install"
        assert "--isolated" in args
        assert args[args.index("--index-url") + 1] == "https://pypi.org/simple"
        assert "--require-hashes" in args
        assert args[args.index("--only-binary") + 1] == ":all:"
        assert args[-2] == "-r"
        body = _sh_function_body("write_verifier_requirements")
        opener = "<<'VERIFIER_REQUIREMENTS'\n"
        pinned = body[body.index(opener) + len(opener) : body.index("\nVERIFIER_REQUIREMENTS\n") + 1]
        assert installed_from.read_text() == pinned
        assert "VERIFIER_PYTHON=<python3>" not in proc.stdout
        assert any(
            line.startswith("VERIFIER_PYTHON=<") and line.endswith("/bin/python>")
            for line in proc.stdout.splitlines()
        )
