"""The commands at the computer for the secure channel.

``mobaide-agent devices`` lists, adds and removes the devices that may talk to
this agent, ``mobaide-agent key`` shows or replaces the agent key,
``mobaide-agent mode`` shows or changes strict mode, and ``mobaide-agent
previews`` shows or changes whether previews are allowed, which in strict mode
is an exception to end-to-end encryption. A person at the computer is the root
of trust: these commands change the files that the running agent reads, and no
message from the relay can do the same.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

from .store import (
    ADDED_BY_APPROVAL,
    SETTINGS_FILE,
    DeviceList,
    DeviceRecord,
    SecureSettings,
    SecureStoreError,
    key_fingerprint,
    load_agent_key,
    load_or_create_agent_key,
    new_pairing_secret,
    replace_agent_key,
    secure_channel_dir,
)

if TYPE_CHECKING:
    from mobaide.agent.settings.store import PreviewPermission

_PREFIX_HELP = "Override install prefix (default: install_paths.default_prefix())."


def _add_action_prefix(parser: argparse.ArgumentParser) -> None:
    # With a default, argparse would write it over a --prefix given before the
    # action ("devices --prefix X remove 1"), and the command would then change
    # the files of the default install.
    parser.add_argument("--prefix", default=argparse.SUPPRESS, help=_PREFIX_HELP)
_POLL_SECONDS = 1.0

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_NOT_PAIRED = 3
EXIT_STORE = 4
EXIT_NOT_FOUND = 5
EXIT_EXPIRED = 6


def add_parsers(sub) -> None:
    devices = sub.add_parser(
        "devices",
        help=(
            "List the phones and browsers that may use this computer through "
            "the secure channel; add or remove one."
        ),
    )
    devices.add_argument("--prefix", help=_PREFIX_HELP)
    devices_sub = devices.add_subparsers(dest="devices_command")
    listing = devices_sub.add_parser("list", help="Show the enrolled devices (default).")
    _add_action_prefix(listing)
    add = devices_sub.add_parser(
        "add",
        help=(
            "Show a QR code and a link. A signed-in Mobaide app that scans it "
            "is enrolled for the secure channel. On Windows, run it as administrator."
        ),
    )
    _add_action_prefix(add)
    add.add_argument(
        "--no-wait",
        action="store_true",
        help="Show the code and exit; do not wait for the device.",
    )
    remove = devices_sub.add_parser(
        "remove",
        help="Remove a device. It can no longer open a secure channel to this computer.",
    )
    remove.add_argument(
        "device",
        help="The number from 'mobaide-agent devices', or the start of the device key.",
    )
    _add_action_prefix(remove)
    remove.add_argument("--yes", action="store_true", help="Do not ask for confirmation.")
    browsers = devices_sub.add_parser(
        "browsers",
        help=(
            "Show whether browsers may use this computer through the secure "
            "channel; allow or refuse them."
        ),
    )
    browsers.add_argument(
        "choice", nargs="?", choices=("allow", "refuse"),
        help="Leave out to show the current setting.",
    )
    _add_action_prefix(browsers)

    mode = sub.add_parser(
        "mode",
        help=(
            "Show or change the mode: 'strict' (the default) accepts only "
            "encrypted connections from enrolled devices; 'compatible' also "
            "accepts connections that are not encrypted."
        ),
    )
    mode.add_argument(
        "choice", nargs="?", choices=("strict", "compatible"),
        help="Leave out to show the current mode.",
    )
    mode.add_argument("--prefix", help=_PREFIX_HELP)
    mode.add_argument(
        "--yes", action="store_true",
        help="Do not ask for confirmation, and take the default answers.",
    )
    mode.add_argument(
        "--keep-browsers", action="store_true",
        help=(
            "With 'strict': keep allowing browsers. Without it, turning strict "
            "mode on also refuses browsers, unless you answer no."
        ),
    )

    previews = sub.add_parser(
        "previews",
        help=(
            "Show whether your devices may open previews of dev servers that "
            "run on this computer; allow or refuse them."
        ),
    )
    previews.add_argument(
        "choice", nargs="?", choices=("allow", "refuse"),
        help="Leave out to show the current setting.",
    )
    previews.add_argument("--prefix", help=_PREFIX_HELP)
    previews.add_argument(
        "--yes", action="store_true",
        help="Do not ask for confirmation when this computer is in strict mode.",
    )

    key = sub.add_parser(
        "key",
        help="Show the fingerprint of this computer's secure channel key, or replace the key.",
    )
    key.add_argument("--prefix", help=_PREFIX_HELP)
    key_sub = key.add_subparsers(dest="key_command")
    show = key_sub.add_parser("show", help="Print the key fingerprint (default).")
    _add_action_prefix(show)
    replace = key_sub.add_parser(
        "replace",
        help=(
            "Make a new key and remove every enrolled device. Each device "
            "must then pair with this computer again."
        ),
    )
    _add_action_prefix(replace)
    replace.add_argument("--yes", action="store_true", help="Do not ask for confirmation.")
    replace.add_argument(
        "--no-restart",
        action="store_true",
        help="Do not restart the agent service after the key change.",
    )


def _state_dir(args: argparse.Namespace) -> Path:
    """The state folder that the running agent uses."""
    prefix = getattr(args, "prefix", None)
    if prefix:
        return Path(prefix)
    from mobaide.agent.install_paths import state_prefix

    return state_prefix()


def directory_for(args: argparse.Namespace) -> Path:
    """The secure channel folder that the running agent uses."""
    return secure_channel_dir(_state_dir(args))


def run(args: argparse.Namespace, *, restart_service=None) -> int:
    try:
        if args.command == "devices":
            action = getattr(args, "devices_command", None) or "list"
            if action == "add":
                return _devices_add(args)
            if action == "remove":
                return _devices_remove(args)
            if action == "browsers":
                return _devices_browsers(args)
            return _devices_list(args)
        if args.command == "mode":
            return _mode(args)
        if args.command == "previews":
            return _previews(args)
        action = getattr(args, "key_command", None) or "show"
        if action == "replace":
            return _key_replace(args, restart_service)
        return _key_show(args)
    except SecureStoreError as exc:
        sys.stderr.write(f"mobaide-agent {args.command}: {exc}\n")
        return EXIT_STORE
    except KeyboardInterrupt:
        _out("")
        return EXIT_USAGE


def _add_command() -> str:
    """`devices add` as the texts name it. On Windows the agent's files are
    under Program Files, so the command needs administrator rights."""
    command = "'mobaide-agent devices add'"
    return f"{command} (as administrator)" if sys.platform == "win32" else command


def _out(text: str = "") -> None:
    sys.stdout.write(text + "\n")


def _sorted_devices(directory: Path) -> list[DeviceRecord]:
    return sorted(DeviceList(directory).all(), key=lambda r: (r.added_at, r.device_key))


def _describe(record: DeviceRecord, names: dict[str, str] | None = None) -> str:
    seen = record.last_seen_at or "never"
    how = ""
    if record.added_by == ADDED_BY_APPROVAL:
        approver = (names or {}).get(record.approved_by or "", "a removed device")
        how = f"  approved by {approver}"
    return (
        f"{record.name} ({record.platform})  key {record.device_key[:12]}…  "
        f"added {record.added_at}{how}  last seen {seen}"
    )


def _no_device_text(args: argparse.Namespace, strict_mode: bool) -> str | None:
    """Why no device can use the secure channel of this computer now, and what
    to do about it. None when a device can."""
    if _is_unpaired(args):
        return (
            "This computer is not paired with a Mobaide account, so no device "
            "can connect to it.\n"
            "Run 'mobaide-agent show-qr' and scan the code with the Mobaide app."
        )
    if not _device_list_is_empty(directory_for(args)):
        return None
    if strict_mode:
        meaning = (
            "No device can connect to this computer: no device is enrolled, and "
            "strict mode accepts only enrolled devices."
        )
    else:
        meaning = "No device is enrolled for the secure channel."
    return (
        f"{meaning}\n"
        f"Run {_add_command()} and scan the code with the Mobaide app."
    )


def _device_list_is_empty(directory: Path) -> bool:
    try:
        return not DeviceList(directory).all()
    except SecureStoreError:
        return False


def _devices_list(args: argparse.Namespace) -> int:
    records = _sorted_devices(directory_for(args))
    settings = SecureSettings(directory_for(args))
    no_device = _no_device_text(args, settings.strict_mode)
    if not records:
        _out(f"[mobaide-agent] {no_device}")
        return EXIT_OK
    names = {r.device_key: r.name for r in records}
    _out("[mobaide-agent] Devices enrolled for the secure channel:")
    for number, record in enumerate(records, start=1):
        _out(f"  {number}. {_describe(record, names)}")
    if no_device:
        _out(no_device)
    if settings.refuse_browsers:
        _out("Browsers are refused. Run 'mobaide-agent devices browsers allow' to allow them.")
    return EXIT_OK


def _report_damaged_settings(kept: str) -> None:
    _out(
        f"[mobaide-agent] {SETTINGS_FILE} was damaged. It is kept as "
        f"{SETTINGS_FILE}.bak, and the safe settings apply: {kept}"
    )


def _devices_browsers(args: argparse.Namespace) -> int:
    settings = SecureSettings(directory_for(args))
    if args.choice is not None and settings.set_refuse_browsers(args.choice == "refuse"):
        _report_damaged_settings(
            "strict mode is on. Run 'mobaide-agent mode compatible' to also "
            "accept connections that are not encrypted."
        )
    if settings.refuse_browsers:
        _out(
            "[mobaide-agent] Browsers are refused: no browser can open a secure "
            "connection to this computer or be enrolled. The running agent "
            "closes the connections of browsers within a few seconds."
        )
    else:
        _out(
            "[mobaide-agent] Browsers are allowed. A browser runs the web client "
            "that the Mobaide server sends, so a person who controls that server "
            "could use an enrolled browser to reach this computer. Run "
            "'mobaide-agent devices browsers refuse' to refuse them."
        )
    return EXIT_OK


def _mode(args: argparse.Namespace) -> int:
    directory = directory_for(args)
    settings = SecureSettings(directory)
    recovered = False
    if args.choice == "strict" and not settings.strict_mode:
        if not DeviceList(directory).all() and not _confirm(
            "No device is enrolled, so no device can reach this computer in "
            f"strict mode until one enrols with {_add_command()}. "
            "Turn strict mode on?",
            args.yes,
        ):
            return EXIT_USAGE
        if (
            not getattr(args, "keep_browsers", False)
            and not settings.refuse_browsers
            and _confirm_default_yes(_refuse_browsers_question(directory), args.yes)
        ):
            settings.set_refuse_browsers(True)
        recovered = settings.set_strict_mode(True)
    elif args.choice == "compatible" and settings.strict_mode:
        recovered = settings.set_strict_mode(False)
    if recovered:
        _report_damaged_settings(
            "browsers are refused. To allow browsers again, run 'mobaide-agent "
            "devices browsers allow', or use the device list on an enrolled phone."
        )
    if settings.strict_mode:
        _out(
            "[mobaide-agent] Strict mode: this computer accepts only encrypted "
            "connections from enrolled devices. The Mobaide server cannot send "
            "it requests. Devices that are not enrolled, and apps from before "
            "the secure channel, cannot reach it."
        )
        if no_device := _no_device_text(args, strict_mode=True):
            _out(no_device)
        _out("Run 'mobaide-agent mode compatible' to also accept connections that are not encrypted.")
        if settings.refuse_browsers:
            _out("Browsers are refused. Run 'mobaide-agent devices browsers allow' to allow them.")
        else:
            _out(
                "Browsers are allowed. A browser runs the web client that the "
                "Mobaide server sends, so strict mode does not protect a browser "
                "connection. Run 'mobaide-agent devices browsers refuse' to refuse them."
            )
        if _preview_permission(args).allowed(strict=True):
            _out(
                f"Previews are allowed. {_PREVIEW_EXPOSURE} "
                "Run 'mobaide-agent previews refuse' to turn them off."
            )
    else:
        _out(
            "[mobaide-agent] Compatible mode: this computer also accepts "
            "connections that are not encrypted. The Mobaide server can read "
            "them and can send this computer its own requests."
        )
        if _is_unpaired(args):
            _out(_no_device_text(args, strict_mode=False))
        _out("Run 'mobaide-agent mode strict' to accept only encrypted connections.")
    if args.choice is not None:
        _out("[mobaide-agent] The running agent applies the change within a few seconds.")
    return EXIT_OK


_PREVIEW_EXPOSURE = (
    "Preview pages are not end-to-end encrypted. While a preview is open, the "
    "Mobaide server can read its pages and send requests to its port. Your "
    "sessions stay end-to-end encrypted."
)


def _preview_permission(args: argparse.Namespace) -> PreviewPermission:
    from mobaide.agent.settings.store import SETTINGS_FILE_NAME, PreviewPermission

    return PreviewPermission(_state_dir(args) / SETTINGS_FILE_NAME)


def _previews(args: argparse.Namespace) -> int:
    permission = _preview_permission(args)
    strict = SecureSettings(directory_for(args)).strict_mode
    if args.choice is not None:
        allow = args.choice == "allow"
        if (
            allow
            and strict
            and not permission.allowed(strict)
            and not _confirm(
                f"This computer is in strict mode. {_PREVIEW_EXPOSURE} Allow previews?",
                args.yes,
            )
        ):
            return EXIT_USAGE
        try:
            permission.store(allow, strict=strict)
        except PermissionError:
            raise
        except OSError as exc:
            sys.stderr.write(
                f"mobaide-agent previews: cannot write the setting: {exc.strerror or exc}\n"
            )
            return EXIT_STORE
    if not permission.allowed(strict):
        _out(
            "[mobaide-agent] Previews are off: this computer is in strict mode, and "
            "preview pages are not end-to-end encrypted."
            if strict
            else "[mobaide-agent] Previews are off."
        )
        _out("Run 'mobaide-agent previews allow' to allow them.")
    else:
        _out(
            "[mobaide-agent] Previews are allowed: your devices can open a dev "
            "server that runs on this computer, one port at a time."
        )
        _out(_PREVIEW_EXPOSURE if strict else "Preview pages are not end-to-end encrypted.")
        _out("Run 'mobaide-agent previews refuse' to turn them off and close every open preview.")
    if args.choice is not None:
        _out("[mobaide-agent] The running agent applies the change within a few seconds.")
    return EXIT_OK


def _find_device(records: list[DeviceRecord], wanted: str) -> DeviceRecord | None:
    wanted = wanted.strip().lower().rstrip("…")
    if wanted.isdigit() and len(wanted) < 4:
        index = int(wanted) - 1
        return records[index] if 0 <= index < len(records) else None
    if len(wanted) < 8:
        return None
    matches = [r for r in records if r.device_key.startswith(wanted)]
    return matches[0] if len(matches) == 1 else None


def _refuse_browsers_question(directory: Path) -> str:
    browsers = sum(1 for r in DeviceList(directory).all() if r.platform == "web")
    lose = (
        f" The {browsers} enrolled {'browser loses' if browsers == 1 else 'browsers lose'} access."
        if browsers
        else ""
    )
    return (
        "Also refuse browsers? A browser runs the web client that the Mobaide "
        f"server sends, so strict mode does not protect a browser connection.{lose}"
    )


def _confirm_default_yes(question: str, assume_yes: bool) -> bool:
    """Yes unless the user says no. Outside a terminal the default applies."""
    if assume_yes or not sys.stdin.isatty():
        return True
    try:
        answer = input(f"{question} [Y/n] ")
    except EOFError:
        return True
    return answer.strip().lower() not in ("n", "no")


def _confirm(question: str, assume_yes: bool) -> bool:
    if assume_yes:
        return True
    if not sys.stdin.isatty():
        sys.stderr.write("Not a terminal: pass --yes to confirm.\n")
        return False
    try:
        answer = input(f"{question} [y/N] ")
    except EOFError:
        return False
    return answer.strip().lower() in ("y", "yes")


def _devices_remove(args: argparse.Namespace) -> int:
    directory = directory_for(args)
    record = _find_device(_sorted_devices(directory), args.device)
    if record is None:
        sys.stderr.write(
            f"mobaide-agent devices remove: no device matches {args.device!r}. "
            "Run 'mobaide-agent devices' for the numbers.\n"
        )
        return EXIT_NOT_FOUND
    if not _confirm(f"Remove {record.name} ({record.platform})?", args.yes):
        return EXIT_USAGE
    DeviceList(directory).remove(record.device_key)
    _out(
        f"[mobaide-agent] Removed {record.name}. The running agent closes its "
        "connections within a few seconds."
    )
    if SecureSettings(directory).strict_mode:
        if no_device := _no_device_text(args, strict_mode=True):
            _out(no_device)
    else:
        _out(
            "This computer still accepts connections that are not encrypted. To "
            "block the device fully, also remove it from your Mobaide account, "
            "or run 'mobaide-agent mode strict'."
        )
    return EXIT_OK


def _relay_settings(args: argparse.Namespace) -> tuple[Path, dict[str, str]] | None:
    from mobaide.agent._env_writer import env_path_for_prefix, parse_env_file
    from mobaide.agent.install_paths import default_prefix

    prefix = Path(args.prefix) if getattr(args, "prefix", None) else default_prefix()
    env_file = env_path_for_prefix(prefix)
    if not env_file.exists():
        return None
    return prefix, parse_env_file(env_file)


def _has_credentials(env_kv: dict[str, str]) -> bool:
    return all(
        env_kv.get(name, "").strip() for name in ("RELAY_AGENT_ID", "RELAY_AGENT_TOKEN")
    )


def _is_unpaired(args: argparse.Namespace) -> bool:
    """The agent has an env file, and it holds no relay credentials."""
    try:
        settings = _relay_settings(args)
    except OSError:
        return False
    return settings is not None and not _has_credentials(settings[1])


def _https_base(relay_server_url: str) -> str:
    """The relay URL as a device writes it: http(s), no trailing slash."""
    url = relay_server_url.strip().rstrip("/")
    if url.startswith("wss://"):
        return "https://" + url[len("wss://"):]
    if url.startswith("ws://"):
        return "http://" + url[len("ws://"):]
    return url


def _devices_add(args: argparse.Namespace) -> int:
    from mobaide.agent.pairing_qr import (
        ENROLMENT_QR_TTL_SECONDS,
        encode_qr_payload_v2,
        read_pinned_trust_key_fp,
        render_qr_to_terminal,
        write_pairing_hints,
    )
    from mobaide.agent.updater import InstallLayout

    settings = _relay_settings(args)
    if settings is None or not _has_credentials(settings[1]):
        sys.stderr.write(
            "mobaide-agent devices add: this computer is not paired yet. "
            "Run 'mobaide-agent show-qr' and pair it first.\n"
        )
        return EXIT_NOT_PAIRED
    prefix, env_kv = settings
    agent_id = env_kv["RELAY_AGENT_ID"].strip()
    trust_key_fp = read_pinned_trust_key_fp(InstallLayout(prefix=prefix)) or ""
    if not trust_key_fp:
        sys.stderr.write(
            "mobaide-agent devices add: the trust key is not pinned on this "
            "computer. Run the Mobaide installer again.\n"
        )
        return EXIT_STORE

    directory = directory_for(args)
    agent_key = load_or_create_agent_key(directory)
    # A device that pairs again keeps its key; its record gets a new time.
    known = {r.device_key: r.added_at for r in DeviceList(directory).all()}
    expires_at = int(time.time()) + ENROLMENT_QR_TTL_SECONDS
    secret = new_pairing_secret(directory, expires_at_unix=expires_at)
    payload = encode_qr_payload_v2(
        relay_url=_https_base(env_kv.get("RELAY_SERVER_URL", "")),
        nonce="",
        trust_key_fp=trust_key_fp,
        exp_unix=expires_at,
        agent_key=agent_key.public_key,
        pairing_secret=secret,
        agent_id=agent_id,
    )
    _out(
        "[mobaide-agent] Secure this computer — scan with the Mobaide app, "
        "signed in to the account that owns this computer:"
    )
    render_qr_to_terminal(payload)
    write_pairing_hints(payload, browsers_refused=SecureSettings(directory).refuse_browsers)
    _out(
        "[mobaide-agent] The code works once and for "
        f"{ENROLMENT_QR_TTL_SECONDS // 60} minutes. Do not share it: it lets "
        "its holder use this computer."
    )
    if args.no_wait:
        return EXIT_OK

    _out("[mobaide-agent] Waiting for the device...")
    devices = DeviceList(directory)
    while time.time() < expires_at:
        added = [r for r in devices.all() if known.get(r.device_key) != r.added_at]
        if added:
            for record in added:
                _out(
                    f"[mobaide-agent] Enrolled {record.name} ({record.platform}). "
                    "Its connection to this computer is now encrypted end to end."
                )
            return EXIT_OK
        time.sleep(_POLL_SECONDS)
    sys.stderr.write(
        "mobaide-agent devices add: no device used the code before it expired. "
        "Run the command again.\n"
    )
    return EXIT_EXPIRED


def _key_show(args: argparse.Namespace) -> int:
    key = load_agent_key(directory_for(args))
    if key is None:
        _out(
            "[mobaide-agent] This computer has no secure channel key yet. "
            "The agent makes it at its next start."
        )
        return EXIT_OK
    _out("[mobaide-agent] Secure channel key fingerprint of this computer:")
    _out(f"  {key_fingerprint(key.public_key)}")
    _out("Compare it with the fingerprint that the Mobaide app shows for this computer.")
    return EXIT_OK


def _key_replace(args: argparse.Namespace, restart_service) -> int:
    directory = directory_for(args)
    try:
        devices = f"{len(DeviceList(directory).all())} enrolled device(s)"
    except SecureStoreError:
        # The new key comes with an empty list, so this command also repairs a
        # damaged one.
        devices = "every enrolled device"
    question = (
        f"Replace the secure channel key and remove {devices}? "
        "Each device must pair with this computer again."
    )
    if not _confirm(question, args.yes):
        return EXIT_USAGE
    key = replace_agent_key(directory)
    _out("[mobaide-agent] New secure channel key fingerprint:")
    _out(f"  {key_fingerprint(key.public_key)}")
    _out(
        "Each app now shows \"This computer's key changed\". Run "
        f"{_add_command()} and scan the code on each device."
    )
    if args.no_restart or restart_service is None:
        _out("[mobaide-agent] The running agent uses the new key within a few seconds.")
        return EXIT_OK
    prefix = Path(args.prefix) if getattr(args, "prefix", None) else None
    return restart_service(prefix)
