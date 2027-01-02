"""Tests for the CLI-availability probe primitives in ``core.cli_launcher``.

Covers ``probe_cli_available`` (resolve-success → True, ``CliBinaryNotFoundError``
→ False, never spawns a subprocess), ``build_cli_capabilities`` (the shared
``GET /api/version`` builder that drives the Android mode-picker gate and must
report identical availability over both the direct and relay transports —
plus the cache-only ``models`` key), ``warm_cli_model_caches`` (the duck-typed
startup warm task), and the ``shim_safe_argv`` Windows-shim wrapper.
"""
from __future__ import annotations

import os
import stat
import subprocess
from unittest.mock import AsyncMock, MagicMock

import pytest

from mobaide.core import cli_launcher
from mobaide.core.cli_launcher import (
    CliBinaryNotFoundError,
    await_model_cache_warmup,
    build_cli_capabilities,
    cli_help_text,
    cli_version,
    probe_cli_available,
    refresh_stale_model_caches,
    shim_safe_argv,
    warm_cli_model_caches,
)
from tests.conftest import skip_if_not_linux, skip_if_not_windows


class _MissingError(CliBinaryNotFoundError):
    cli_name = "fake"
    _INSTALL_HINT = "fake CLI not found."


def _launcher(resolves_to: str | None, models=None, model_details=None):
    """A minimal ``CliLauncher`` stand-in.

    ``resolves_to=None`` makes ``resolve_binary`` raise ``CliBinaryNotFoundError``
    (the binary-missing case); a string makes it return that path. ``models`` /
    ``model_details`` seed ``cached_models`` / ``cached_model_details``; the
    ``None`` defaults mirror a launcher whose model cache is cold (or that never
    enumerates) — pinned explicitly because a bare ``MagicMock`` attribute would
    read as truthy.
    """
    launcher = MagicMock(name="launcher")
    launcher.cached_models = models
    launcher.cached_model_details = model_details
    if resolves_to is None:
        launcher.resolve_binary.side_effect = _MissingError(["PATH:fake"])
    else:
        launcher.resolve_binary.return_value = resolves_to
    return launcher


class TestProbeCliAvailable:

    def test_false_when_binary_not_found(self):
        assert probe_cli_available(_launcher(None)) is False

    def test_does_not_spawn_a_subprocess(self, monkeypatch):
        """The probe must reach a verdict purely via ``resolve_binary`` — no
        process spawn. Poison the subprocess entrypoints so any spawn fails the
        test loudly instead of silently shelling out on the event loop."""
        import subprocess

        def _boom(*_a, **_kw):
            raise AssertionError("probe_cli_available must not spawn a subprocess")

        monkeypatch.setattr(subprocess, "run", _boom)
        monkeypatch.setattr(subprocess, "Popen", _boom)

        assert probe_cli_available(_launcher("/bin/fake")) is True
        assert probe_cli_available(_launcher(None)) is False

    def test_only_catches_binary_not_found_not_arbitrary_errors(self):
        """A non-``CliBinaryNotFoundError`` from ``resolve_binary`` must
        propagate — the probe narrows its ``except`` to the missing-binary type
        so a genuine bug (e.g. a misconfigured override raising ``ValueError``)
        is never silently reported as 'available: false'."""
        launcher = MagicMock()
        launcher.resolve_binary.side_effect = RuntimeError("unexpected")
        with pytest.raises(RuntimeError):
            probe_cli_available(launcher)


class TestBuildCliCapabilities:
    def test_maps_each_launcher_to_available_flag(self):
        caps = build_cli_capabilities(
            {
                "claude": _launcher("/bin/claude"),
                "codex": _launcher(None),
            }
        )
        assert caps == {
            "claude": {"available": True},
            "codex": {"available": False},
        }


    def test_none_registry_is_tolerated(self):
        """``app_state.cli_launchers`` may be unset on a partially-built state;
        the builder coerces a falsy registry to ``{}`` rather than raising."""
        assert build_cli_capabilities(None) == {}  # type: ignore[arg-type]


    def test_models_key_added_when_cached_models_truthy(self):
        """A launcher with a warm ``cached_models`` additionally carries the
        ``models`` list — as a fresh copy, so a caller mutating the capability
        payload can never corrupt the launcher's cache."""
        cached = ["Gemini 3.1 Pro (Low)", "Gemini 3.1 Flash"]
        launcher = _launcher("/bin/agy", models=cached)

        caps = build_cli_capabilities({"antigravity": launcher})

        assert caps == {
            "antigravity": {
                "available": True,
                "models": ["Gemini 3.1 Pro (Low)", "Gemini 3.1 Flash"],
            }
        }
        assert caps["antigravity"]["models"] is not cached


    def test_models_key_omitted_when_cached_models_empty(self):
        """An empty tuple is falsy: the key must be omitted — never emitted as
        an empty list — so clients fall back to their hardcoded lists on the
        same absent signal for old and new agents alike."""
        caps = build_cli_capabilities({"codex": _launcher("/bin/codex", models=())})
        assert caps == {"codex": {"available": True}}


    def test_model_details_key_added_when_cached_details_truthy(self):
        """A launcher with warm per-model details additionally carries
        ``model_details`` — as fresh dict copies, so a caller mutating the
        capability payload can never corrupt the launcher's cache."""
        detail = {"id": "gpt-5.6-sol", "efforts": ["low", "ultra"]}
        launcher = _launcher(
            "/bin/codex", models=["gpt-5.6-sol"], model_details=(detail,)
        )

        caps = build_cli_capabilities({"codex": launcher})

        assert caps == {
            "codex": {
                "available": True,
                "models": ["gpt-5.6-sol"],
                "model_details": [{"id": "gpt-5.6-sol", "efforts": ["low", "ultra"]}],
            }
        }
        emitted = caps["codex"]["model_details"]
        assert isinstance(emitted, list)
        assert emitted[0] is not detail

    def test_model_details_key_omitted_when_none_or_empty(self):
        """Details follow the same omitted-never-empty contract as ``models`` —
        a cold or empty cache yields no ``model_details`` key at all."""
        caps = build_cli_capabilities(
            {
                "codex": _launcher("/bin/codex", models=["gpt-x"], model_details=None),
                "agy": _launcher("/bin/agy", models=["m"], model_details=()),
            }
        )
        assert caps == {
            "codex": {"available": True, "models": ["gpt-x"]},
            "agy": {"available": True, "models": ["m"]},
        }


    def test_models_pending_marks_only_cold_enumeration_capable_launchers(self):
        """``models_pending=True`` (warm task still running) marks a launcher
        that duck-types ``list_models`` and whose own cache is still cold —
        telling clients the absent ``models``/``model_details`` are a cache
        still warming, not an agent without enumeration. It must never mark a
        launcher that cannot enumerate, NOR one whose own enumeration already
        memoized a result: the warm task probes sequentially, and a finished
        CLI must not read as pending (and stay un-reconciled) merely because a
        sibling's probe is still running."""
        cold = _launcher("/bin/codex")
        cold.list_models = AsyncMock()
        warm = _launcher("/bin/agy", models=["Gemini 3.1 Flash"])
        warm.list_models = AsyncMock()
        claude = _launcher("/bin/claude")
        del claude.list_models  # getattr now raises AttributeError

        caps = build_cli_capabilities(
            {"codex": cold, "antigravity": warm, "claude": claude},
            models_pending=True,
        )

        assert caps == {
            "codex": {"available": True, "models_pending": True},
            "antigravity": {"available": True, "models": ["Gemini 3.1 Flash"]},
            "claude": {"available": True},
        }

    def test_models_pending_omitted_never_false_by_default(self):
        """The marker follows the omitted-never-false convention: a finished
        (or absent) warm task emits no key at all."""
        codex = _launcher("/bin/codex", models=["gpt-5.6-sol"])
        codex.list_models = AsyncMock()

        caps = build_cli_capabilities({"codex": codex})

        assert caps == {"codex": {"available": True, "models": ["gpt-5.6-sol"]}}


class TestWarmCliModelCaches:
    """``warm_cli_model_caches`` populates each launcher's model cache once at
    startup, off the request path. Support is duck-typed via ``list_models``,
    and each probe is isolated so one broken CLI can't stop the others.
    """

    async def test_calls_list_models_on_supporting_launchers(self):
        codex = _launcher("/bin/codex")
        codex.list_models = AsyncMock(return_value=["gpt-5.5"])
        antigravity = _launcher("/bin/agy")
        antigravity.list_models = AsyncMock(return_value=["Gemini 3.1 Flash"])

        await warm_cli_model_caches({"codex": codex, "antigravity": antigravity})

        codex.list_models.assert_awaited_once()
        antigravity.list_models.assert_awaited_once()

    async def test_skips_launchers_without_list_models(self):
        """A launcher that never enumerates (e.g. Claude's) is skipped — the
        warm task widens by duck-typing, not by changing the Protocol."""
        claude = _launcher("/bin/claude")
        del claude.list_models  # getattr now raises AttributeError
        codex = _launcher("/bin/codex")
        codex.list_models = AsyncMock(return_value=["gpt-5.5"])

        await warm_cli_model_caches({"claude": claude, "codex": codex})

        codex.list_models.assert_awaited_once()

    async def test_one_failing_launcher_does_not_stop_others(self):
        """A raising ``list_models`` is caught and logged per launcher; the
        remaining registry entries must still be warmed."""
        broken = _launcher("/bin/broken")
        broken.list_models = AsyncMock(side_effect=RuntimeError("boom"))
        healthy = _launcher("/bin/agy")
        healthy.list_models = AsyncMock(return_value=["Gemini 3.1 Flash"])

        await warm_cli_model_caches({"broken": broken, "healthy": healthy})

        broken.list_models.assert_awaited_once()
        healthy.list_models.assert_awaited_once()


class _EnumeratingLauncher:
    """Hand-written fake: counts enumerations and turns fresh after one."""

    def __init__(self, stale: bool):
        self.models_stale = stale
        self.enumerations = 0

    async def list_models(self):
        if self.models_stale:
            self.enumerations += 1
            self.models_stale = False
        return []


class TestRefreshStaleModelCaches:
    """``refresh_stale_model_caches`` is the single-flight gate both
    ``/api/version`` transports call: it restarts the model-warm task only once
    the previous run has finished and some launcher's list has outlived the TTL,
    and stores the new task back on the app state so concurrent probes share it.
    """

    async def test_absent_or_running_task_is_returned_without_a_new_run(self):
        import asyncio
        from types import SimpleNamespace

        stale = _EnumeratingLauncher(stale=True)
        assert refresh_stale_model_caches(
            SimpleNamespace(cli_models_warmup=None, cli_launchers={"codex": stale})
        ) is None

        running = asyncio.create_task(asyncio.sleep(60))
        state = SimpleNamespace(cli_models_warmup=running, cli_launchers={"codex": stale})
        try:
            assert refresh_stale_model_caches(state) is running
            assert state.cli_models_warmup is running
        finally:
            running.cancel()
        assert stale.enumerations == 0

    async def test_finished_task_with_fresh_caches_is_reused(self):
        import asyncio
        from types import SimpleNamespace

        done = asyncio.create_task(asyncio.sleep(0))
        await done
        fresh = _EnumeratingLauncher(stale=False)
        state = SimpleNamespace(cli_models_warmup=done, cli_launchers={"codex": fresh})

        assert refresh_stale_model_caches(state) is done
        assert state.cli_models_warmup is done

    async def test_stale_launcher_starts_one_shared_refresh(self):
        import asyncio
        from types import SimpleNamespace

        done = asyncio.create_task(asyncio.sleep(0))
        await done
        stale = _EnumeratingLauncher(stale=True)
        fresh = _EnumeratingLauncher(stale=False)
        state = SimpleNamespace(
            cli_models_warmup=done, cli_launchers={"codex": stale, "antigravity": fresh},
        )

        refresh = refresh_stale_model_caches(state)
        concurrent = refresh_stale_model_caches(state)
        await refresh

        assert refresh is not done
        assert state.cli_models_warmup is refresh
        assert concurrent is refresh
        assert stale.enumerations == 1
        assert stale.models_stale is False
        assert refresh_stale_model_caches(state) is refresh

    async def test_a_refresh_wedged_past_the_wait_is_no_longer_waited_on(
        self, monkeypatch
    ):
        """A refresh stuck on a hung CLI must not cost every later probe the
        bounded wait: past ``_MODEL_WARMUP_WAIT`` it is left running but no
        longer returned, and no second refresh is started alongside it."""
        import asyncio
        from types import SimpleNamespace

        now = [1000.0]
        monkeypatch.setattr(cli_launcher, "time", SimpleNamespace(monotonic=lambda: now[0]))
        release = asyncio.Event()

        class _HungLauncher:
            models_stale = True
            enumerations = 0

            async def list_models(self):
                self.enumerations += 1
                await release.wait()
                self.models_stale = False
                return []

        done = asyncio.create_task(asyncio.sleep(0))
        await done
        hung = _HungLauncher()
        state = SimpleNamespace(cli_models_warmup=done, cli_launchers={"codex": hung})

        refresh = refresh_stale_model_caches(state)
        try:
            now[0] += cli_launcher._MODEL_WARMUP_WAIT - 0.1
            assert refresh_stale_model_caches(state) is refresh

            now[0] += 0.1
            assert refresh_stale_model_caches(state) is None
            assert state.cli_models_warmup is refresh
            assert not refresh.done()
        finally:
            release.set()
            await refresh
        assert hung.enumerations == 1


class TestAwaitModelCacheWarmup:
    """``await_model_cache_warmup`` is the bounded mid-warmup wait both
    ``/api/version`` transports run: a probe landing right after agent start
    must not advertise a cold cache (indistinguishable from an old agent
    without enumeration), but a wedged warm task must not stall the endpoint
    either.
    """

    async def test_none_and_done_tasks_return_immediately(self):
        import asyncio

        await await_model_cache_warmup(None)
        done = asyncio.create_task(asyncio.sleep(0))
        await done
        await await_model_cache_warmup(done)

    async def test_waits_for_a_pending_task(self):
        import asyncio

        ran = []

        async def _warm():
            await asyncio.sleep(0)
            ran.append(True)

        await await_model_cache_warmup(asyncio.create_task(_warm()), timeout=5)
        assert ran == [True]

    async def test_wedged_task_times_out_without_being_cancelled(self):
        import asyncio

        wedged = asyncio.create_task(asyncio.sleep(60))
        await await_model_cache_warmup(wedged, timeout=0.01)
        # ``shield`` must keep the timeout from killing the warm task itself —
        # a later probe may still profit from it finishing.
        assert not wedged.cancelled()
        wedged.cancel()

    async def test_warm_task_cancellation_does_not_error_the_handler(self):
        import asyncio

        warm = asyncio.create_task(asyncio.sleep(60))
        waiter = asyncio.create_task(await_model_cache_warmup(warm, timeout=5))
        await asyncio.sleep(0)
        warm.cancel()
        # The warm task dying (agent shutdown) degrades to the cold-cache
        # shape; the version handler awaiting it must not error.
        await waiter


class TestShimSafeArgv:
    """``shim_safe_argv`` wraps a Windows ``.cmd``/``.bat`` shim in ``cmd /c``
    (a shim is not directly CreateProcess-able); everything else — including
    ``.cmd``-suffixed paths on POSIX — passes through untouched.
    """

    def test_plain_binary_passes_through(self):
        assert shim_safe_argv("/usr/local/bin/agy", "models") == [
            "/usr/local/bin/agy", "models",
        ]


    @skip_if_not_windows
    def test_cmd_shim_in_a_spaced_folder_gets_a_spaced_argument(self, tmp_path):
        """A shim under ``C:\\Program Files`` with one more quoted argument
        made ``cmd /c`` drop the outer quotes and run ``C:\\Program``."""
        folder = tmp_path / "Program Files (x86)"
        folder.mkdir()
        shim = folder / "npm.cmd"
        shim.write_text("@echo off\r\necho [%~1] [%~2]\r\nexit /b 3\r\n", encoding="ascii")
        spaced = str(tmp_path / "Mobaide Agent" / "acp-adapters")

        proc = subprocess.run(
            shim_safe_argv(str(shim), "install", spaced), capture_output=True, text=True,
        )

        assert proc.stderr == ""
        assert proc.stdout.strip() == f"[install] [{spaced}]"
        assert proc.returncode == 3


    @skip_if_not_linux
    def test_cmd_suffix_not_wrapped_on_posix(self):
        """The wrap is win32-only: a POSIX file that merely ends in ``.cmd``
        must not be routed through a (nonexistent) ``cmd`` builtin."""
        assert shim_safe_argv("/opt/fake.cmd", "models") == ["/opt/fake.cmd", "models"]


def _fake_cli(path, body: str):
    """A POSIX script standing in for ``<cli> --version``."""
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


@skip_if_not_linux
class TestCliVersion:
    """``cli_version`` gates Code Mode: Claude Code refuses it below a minimum
    version and OpenCode 1 refuses the rule that turns it off."""

    @pytest.mark.parametrize(
        ("output", "version"),
        [
            ("2.1.323 (Claude Code)", (2, 1, 323)),
            ("opencode 1.4", (1, 4, 0)),
            ("v0.70.2-beta.1", (0, 70, 2)),
        ],
        ids=["claude-style", "no-patch", "prefixed"],
    )
    def test_reads_the_first_version_in_the_output(self, tmp_path, output, version):
        cli = _fake_cli(tmp_path / "cli", f'echo "{output}"\n')

        assert cli_version(cli) == version

    @pytest.mark.parametrize(
        "body",
        ['echo "1.2.3"; exit 1\n', 'echo "no version here"\n'],
        ids=["failed-run", "no-version"],
    )
    def test_none_when_the_cli_reports_no_version(self, tmp_path, body):
        assert cli_version(_fake_cli(tmp_path / "cli", body)) is None

    def test_none_for_a_missing_cli(self, tmp_path):
        assert cli_version(str(tmp_path / "gone")) is None

    def test_runs_the_cli_with_the_launch_env(self, tmp_path):
        """An npm install is a Node script: its ``node`` is found only on the
        PATH the launcher builds, not on the agent's own PATH."""
        node_dir = tmp_path / "node-bin"
        node_dir.mkdir()
        _fake_cli(node_dir / "mobaide-fake-node", 'echo "4.5.6"\n')
        cli = tmp_path / "cli"
        cli.write_text("#!/usr/bin/env mobaide-fake-node\n", encoding="utf-8")
        cli.chmod(cli.stat().st_mode | stat.S_IXUSR)
        env = {**os.environ, "PATH": f"{node_dir}{os.pathsep}/usr/bin{os.pathsep}/bin"}

        assert cli_version(str(cli), env) == (4, 5, 6)

    def test_asks_again_only_after_the_cli_file_changes(self, tmp_path):
        """An update replaces the file: a new mtime must not reuse the
        version of the CLI it replaced."""
        runs = tmp_path / "runs"
        cli = _fake_cli(tmp_path / "cli", f'echo run >> "{runs}"\necho "1.0.0"\n')

        assert cli_version(cli) == (1, 0, 0)
        assert cli_version(cli) == (1, 0, 0)
        assert runs.read_text().count("run") == 1

        mtime = os.stat(cli).st_mtime_ns
        os.utime(cli, ns=(mtime + 1_000_000_000, mtime + 1_000_000_000))

        assert cli_version(cli) == (1, 0, 0)
        assert runs.read_text().count("run") == 2

    @pytest.mark.parametrize(
        ("now", "refused_with"),
        [('echo "1.0.124"', None), ('echo "1.0.101"', "1.0.101"), ("exit 1", "1.0.100")],
        ids=["updated", "still-too-old", "second-read-fails"],
    )
    async def test_a_refusal_reads_the_version_again_past_the_cache(
        self, tmp_path, now, refused_with
    ):
        """An npm Copilot updates itself behind a loader file that never
        changes: the cached old version must not refuse the new one until the
        agent restarts."""
        package = tmp_path / "package"
        package.write_text('echo "1.0.100"\n', encoding="utf-8")
        cli = _fake_cli(tmp_path / "cli", f'. "{package}"\n')
        assert cli_version(cli) == (1, 0, 100)
        package.write_text(f"{now}\n", encoding="utf-8")

        # The second launch must not pass on what the first one left in the cache.
        for _launch in range(2):
            check = cli_launcher.require_feature_version(
                cli, dict(os.environ), (1, 0, 124),
                feature="Copilot Fusion", product="GitHub Copilot CLI",
                update_command="copilot update", alternative="set Copilot Fusion to Off",
            )
            if refused_with is None:
                await check
            else:
                with pytest.raises(ValueError, match=f"This PC has {refused_with}:"):
                    await check


@skip_if_not_linux
class TestCliHelpText:
    """The Junie launcher adds ``--config-location`` only when the help of
    the binary it will run lists it."""

    def test_reads_stdout_and_stderr_with_the_launch_env(self, tmp_path):
        cli = _fake_cli(
            tmp_path / "cli",
            'echo "$1 --config-location=<path>"\necho "--brave $MOBAIDE_FAKE_ENV" >&2\n',
        )

        text = cli_help_text(cli, {**os.environ, "MOBAIDE_FAKE_ENV": "from-launch-env"})

        assert text is not None
        assert "--help --config-location=<path>" in text
        assert "--brave from-launch-env" in text

    def test_none_for_a_missing_cli(self, tmp_path):
        assert cli_help_text(str(tmp_path / "gone")) is None


class TestRequireCodeModeVersion:
    """The shared Code Mode gate: a CLI older than the minimum stops the
    launch with what to do; a version that cannot be read does not."""

    @staticmethod
    def _reports(monkeypatch, version):
        asked: list[tuple[str, dict[str, str] | None]] = []

        def _version(cli_bin, env=None):
            asked.append((cli_bin, env))
            return version

        monkeypatch.setattr(cli_launcher, "cli_version", _version)
        return asked

    async def test_an_older_cli_fails_with_the_versions_and_the_update_command(
        self, monkeypatch,
    ):
        self._reports(monkeypatch, (1, 0, 9))

        with pytest.raises(ValueError) as excinfo:
            await cli_launcher.require_code_mode_version(
                "/opt/pi", {"PATH": "/opt"}, (1, 1, 0),
                product="Pi", update_command="pi update",
            )

        assert str(excinfo.value) == (
            "Code Mode needs Pi 1.1.0 or later. This PC has 1.0.9: "
            "run `pi update` there, or turn Code Mode off."
        )

    @pytest.mark.parametrize(
        "version", [(2, 1, 323), (2, 2, 0), None], ids=["minimum", "newer", "unknown"],
    )
    async def test_passes_the_minimum_a_newer_or_an_unknown_version(
        self, monkeypatch, version,
    ):
        self._reports(monkeypatch, version)

        await cli_launcher.require_code_mode_version(
            "/opt/claude", {}, (2, 1, 323),
            product="Claude Code", update_command="claude update",
        )

    async def test_asks_the_given_binary_with_the_launch_env(self, monkeypatch):
        """The launch env carries the PATH an npm install needs for ``node``."""
        asked = self._reports(monkeypatch, (9, 0, 0))
        env = {"PATH": "/opt/node/bin"}

        await cli_launcher.require_code_mode_version(
            "/opt/claude", env, (2, 1, 323),
            product="Claude Code", update_command="claude update",
        )

        assert asked == [("/opt/claude", env)]


class TestProbeWithRealLaunchers:
    """``probe_cli_available`` over the production launchers: the verdict must
    follow the same override → env → PATH resolution a real spawn uses, so an
    'enabled' mode in the UI implies a spawnable CLI.

    The autouse ``_pin_claude_binary`` / ``_pin_codex_binary`` /
    ``_pin_antigravity_binary`` fixtures pin the module-level resolvers to a
    literal name, so a default launcher resolves 'installed' here; the
    missing-binary cases re-patch the resolver to raise.
    """

    def test_claude_launcher_available_with_pinned_resolver(self):
        from mobaide.core.claude_launcher import ClaudeLauncher

        assert probe_cli_available(ClaudeLauncher()) is True


    def test_claude_launcher_unavailable_when_resolver_raises(self, monkeypatch):
        from mobaide.core import claude_launcher
        from mobaide.core.claude_launcher import (
            ClaudeBinaryNotFoundError,
            ClaudeLauncher,
        )

        def _raise(*_a, **_kw):
            raise ClaudeBinaryNotFoundError(["PATH:claude"])

        monkeypatch.setattr(claude_launcher, "_resolve_claude_binary", _raise)
        assert probe_cli_available(ClaudeLauncher()) is False

    def test_claude_launcher_honours_binary_override(self, tmp_path, monkeypatch):
        """The override must be threaded into the resolver so a configured
        ``claude_bin_override`` decides availability the same way it decides the
        spawn binary. The pinned resolver echoes its ``override`` argument so we
        can assert the launcher forwarded it."""
        from mobaide.core import claude_launcher
        from mobaide.core.claude_launcher import ClaudeLauncher

        captured: dict[str, object] = {}

        def _echo(override=None):
            captured["override"] = override
            return override or "claude"

        monkeypatch.setattr(claude_launcher, "_resolve_claude_binary", _echo)

        override_path = str(tmp_path / "custom-claude")
        launcher = ClaudeLauncher(claude_bin_override=override_path)
        assert launcher.resolve_binary() == override_path
        assert captured["override"] == override_path
        assert probe_cli_available(launcher) is True

    @pytest.mark.parametrize(
        ("module_name", "class_name", "resolver_name"),
        [
            ("antigravity_launcher", "AntigravityLauncher", "_resolve_agy_binary"),
            ("claude_launcher", "ClaudeLauncher", "_resolve_claude_binary"),
            ("codex_launcher", "CodexLauncher", "_resolve_codex_binary"),
            ("copilot_launcher", "CopilotLauncher", "_resolve_copilot_binary"),
            ("cursor_launcher", "CursorLauncher", "_resolve_cursor_binary"),
            ("junie_launcher", "JunieLauncher", "_resolve_junie_binary"),
            ("opencode_launcher", "OpenCodeLauncher", "_resolve_opencode_binary"),
            ("pi_launcher", "PiLauncher", "_resolve_pi_binary"),
        ],
    )
    def test_resolution_is_cached_until_the_cli_file_is_gone(
        self, monkeypatch, tmp_path, module_name, class_name, resolver_name
    ):
        """The resolved path is reused while the file exists; once the CLI is
        uninstalled the launcher resolves again, so it is no longer reported
        available from a stale cached path."""
        import importlib

        module = importlib.import_module(f"mobaide.core.{module_name}")
        installed = tmp_path / "cli.exe"
        installed.write_text("", encoding="utf-8")
        calls = {"n": 0}

        def _resolver(override=None):
            calls["n"] += 1
            if not installed.exists():
                raise _MissingError([f"PATH:{module_name}"])
            return str(installed)

        monkeypatch.setattr(module, resolver_name, _resolver)
        launcher = getattr(module, class_name)()

        assert launcher.resolve_binary() == str(installed)
        assert launcher.resolve_binary() == str(installed)
        assert calls["n"] == 1

        installed.unlink()

        assert probe_cli_available(launcher) is False


@skip_if_not_linux
class TestPosixNpmFallbacks:
    """Node.js from a version manager is found although the service PATH
    does not have it."""

    @pytest.fixture
    def home(self, tmp_path, monkeypatch):
        monkeypatch.setattr(cli_launcher.Path, "home", classmethod(lambda cls: tmp_path))
        return tmp_path

    @staticmethod
    def _make(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\nexit 0\n")
        path.chmod(stat.S_IRWXU)
        return str(path)

    def test_without_version_managers_only_fixed_folders_are_listed(self, home):
        assert cli_launcher.posix_npm_fallbacks("node") == [
            str(home / ".npm-global" / "bin" / "node"),
            str(home / ".local" / "bin" / "node"),
            "/usr/local/bin/node",
            "/opt/homebrew/bin/node",
            str(home / ".local" / "share" / "fnm" / "aliases" / "default" / "bin" / "node"),
            str(home / "Library" / "Application Support" / "fnm" / "aliases" / "default" / "bin" / "node"),
            str(home / ".fnm" / "aliases" / "default" / "bin" / "node"),
        ]

    @pytest.mark.parametrize(
        ("old", "new"),
        [
            (".nvm/versions/node/v9.11.2/bin", ".nvm/versions/node/v22.11.0/bin"),
            (
                ".local/share/fnm/node-versions/v20.18.0/installation/bin",
                ".local/share/fnm/node-versions/v22.11.0/installation/bin",
            ),
            (
                "Library/Application Support/fnm/node-versions/v9.0.0/installation/bin",
                "Library/Application Support/fnm/node-versions/v22.0.0/installation/bin",
            ),
            (".local/share/mise/installs/node/20.18.0/bin", ".local/share/mise/installs/node/22.11.0/bin"),
            (".asdf/installs/nodejs/20.18.0/bin", ".asdf/installs/nodejs/22.11.0/bin"),
        ],
    )
    def test_the_newest_installed_version_is_listed(self, home, old, new):
        self._make(home / old / "node")
        newest = self._make(home / new / "node")

        fallbacks = cli_launcher.posix_npm_fallbacks("node")

        assert newest in fallbacks
        assert str(home / old / "node") not in fallbacks

    def test_a_non_version_folder_does_not_beat_a_real_version(self, home):
        self._make(home / ".local/share/mise/installs/node/latest/bin/node")
        real = self._make(home / ".local/share/mise/installs/node/22.11.0/bin/node")

        assert real in cli_launcher.posix_npm_fallbacks("node")

    def test_nvm_keeps_its_place_before_the_other_managers(self, home):
        nvm = self._make(home / ".nvm/versions/node/v22.0.0/bin/node")
        fallbacks = cli_launcher.posix_npm_fallbacks("node")

        default_fnm = str(home / ".local" / "share" / "fnm" / "aliases" / "default" / "bin" / "node")
        assert fallbacks.index(nvm) < fallbacks.index(default_fnm)

    def test_a_volta_shim_without_node_is_not_listed(self, home):
        self._make(home / ".volta/bin/node")

        assert str(home / ".volta" / "bin" / "node") not in cli_launcher.posix_npm_fallbacks("node")

    def test_volta_with_node_comes_after_the_other_managers(self, home):
        volta = self._make(home / ".volta/bin/node")
        self._make(home / ".volta/tools/image/node/22.11.0/bin/node")
        mise = self._make(home / ".local/share/mise/installs/node/22.0.0/bin/node")

        fallbacks = cli_launcher.posix_npm_fallbacks("node")

        assert fallbacks[-1] == volta
        assert fallbacks.index(mise) < fallbacks.index(volta)

    def test_the_managers_own_folder_variables_are_followed(self, home, tmp_path, monkeypatch):
        custom = tmp_path / "custom"
        monkeypatch.setenv("VOLTA_HOME", str(custom / "volta"))
        monkeypatch.setenv("FNM_DIR", str(custom / "fnm"))
        monkeypatch.setenv("MISE_DATA_DIR", str(custom / "mise"))
        monkeypatch.setenv("ASDF_DATA_DIR", str(custom / "asdf"))
        self._make(custom / "volta/tools/image/node/22.0.0/bin/node")
        mise = self._make(custom / "mise/installs/node/22.0.0/bin/node")
        asdf = self._make(custom / "asdf/installs/nodejs/22.0.0/bin/node")

        fallbacks = cli_launcher.posix_npm_fallbacks("node")

        assert str(custom / "volta" / "bin" / "node") in fallbacks
        assert str(custom / "fnm" / "aliases" / "default" / "bin" / "node") in fallbacks
        assert mise in fallbacks
        assert asdf in fallbacks

    def test_xdg_data_home_moves_the_fnm_and_mise_defaults(self, home, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        mise = self._make(tmp_path / "data/mise/installs/node/22.0.0/bin/node")

        fallbacks = cli_launcher.posix_npm_fallbacks("node")

        assert str(tmp_path / "data" / "fnm" / "aliases" / "default" / "bin" / "node") in fallbacks
        assert mise in fallbacks


class TestCondaEnvBin:
    """A workspace's conda env, given by name or path, on the session's PATH."""

    @pytest.fixture
    def conda(self, tmp_path, monkeypatch):
        """A conda install with the envs ``ml`` and ``other``, next to plain
        folders ``ml`` and ``stats`` that are no envs, on a Linux PC."""
        monkeypatch.delenv("CONDA_PREFIX", raising=False)
        monkeypatch.delenv("CONDA_ROOT", raising=False)
        monkeypatch.setattr(cli_launcher.platform, "system", lambda: "Linux")
        monkeypatch.setattr(cli_launcher.Path, "home", classmethod(lambda cls: tmp_path))
        root = tmp_path / "miniconda3"
        for env in (root, root / "envs" / "ml", root / "envs" / "other"):
            (env / "conda-meta").mkdir(parents=True)
            (env / "bin").mkdir()
        (root / "condabin").mkdir()
        for name in ("ml", "stats"):
            (tmp_path / name / "bin").mkdir(parents=True)
        return root

    @pytest.mark.parametrize("active", [".", "envs/other"], ids=["base", "other-env"])
    def test_a_name_gives_the_env_of_the_active_install(self, conda, monkeypatch, active):
        """With the base env active, the folder next to the install came back."""
        monkeypatch.setenv("CONDA_PREFIX", str(conda / active))

        assert cli_launcher.conda_env_bin("ml") == str(conda / "envs" / "ml" / "bin")

    @pytest.mark.parametrize("base_active", [False, True], ids=["service", "base-active"])
    def test_a_name_outside_the_active_install_comes_from_condas_list(
        self, conda, tmp_path, monkeypatch, base_active,
    ):
        """A service has no ``CONDA_*`` variable, and conda puts the envs of an
        install it cannot write to in the user's home."""
        env = tmp_path / ".conda" / "envs" / "stats"
        (env / "conda-meta").mkdir(parents=True)
        (env / "bin").mkdir()
        deleted = tmp_path / "old" / "envs" / "stats"
        (tmp_path / ".conda" / "environments.txt").write_text(
            "".join(f"{path}\n" for path in (conda, deleted, conda / "envs" / "ml", env)),
            encoding="utf-8",
        )
        if base_active:
            monkeypatch.setenv("CONDA_PREFIX", str(conda))

        assert cli_launcher.conda_env_bin("stats") == str(env / "bin")

    @pytest.mark.parametrize("active", [None, ".", "envs/other"], ids=["service", "base", "env"])
    def test_base_is_the_install_itself(self, conda, tmp_path, monkeypatch, active):
        """``conda env list`` shows the install under this name, not its folder's."""
        if active:
            monkeypatch.setenv("CONDA_PREFIX", str(conda / active))
        else:
            registry = tmp_path / ".conda" / "environments.txt"
            registry.parent.mkdir()
            registry.write_text(f"{conda / 'envs' / 'ml'}\n{conda}\n", encoding="utf-8")

        assert cli_launcher.conda_env_bin("base") == str(conda / "bin")

    def test_windows_puts_the_folder_of_python_exe_on_path(self, conda, monkeypatch):
        monkeypatch.setattr(cli_launcher.platform, "system", lambda: "Windows")
        env = conda / "envs" / "ml"
        (env / "Scripts").mkdir()

        without_library = cli_launcher.conda_env_bin(str(env))
        (env / "Library" / "bin").mkdir(parents=True)
        full = cli_launcher.conda_env_bin(str(env))

        assert without_library == os.pathsep.join([str(env), str(env / "Scripts")])
        assert full == os.pathsep.join(
            [str(env), str(env / "Library" / "bin"), str(env / "Scripts")],
        )

    @pytest.mark.parametrize("by_path", [False, True], ids=["name", "path"])
    def test_an_env_that_is_not_there_gives_nothing_and_one_warning(
        self, conda, monkeypatch, caplog, by_path,
    ):
        """A folder that does not exist must not go on the session's PATH."""
        monkeypatch.setenv("CONDA_PREFIX", str(conda))
        name = str(conda / "envs" / "gone") if by_path else "gone"

        assert cli_launcher.conda_env_bin(name) is None
        [warning] = [r for r in caplog.records if r.levelname == "WARNING"]
        assert "gone" in warning.getMessage()
