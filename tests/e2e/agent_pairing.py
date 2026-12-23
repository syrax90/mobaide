"""An agent prefix and a signed manifest as an install has them, and the pairing
code that the agent shows."""
from __future__ import annotations

import base64
from datetime import datetime, timezone
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from mobaide.agent._env_writer import (
    atomic_write,
    env_path_for_prefix,
    parse_env_file,
    render_template,
    restrict_perms,
)
from mobaide.agent.pairing_qr import clear_pending_pairing
from mobaide.agent.updater import InstallLayout
from mobaide.manifest_signing import canonical_json

_CODE_PREFIXES = ("MOBA1|", "MOBA2|")


def b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def public_key_text(key: Ed25519PrivateKey) -> str:
    return b64(key.public_key().public_bytes_raw())


def signed_manifest(
    release_key: Ed25519PrivateKey,
    pairing_key: Ed25519PrivateKey,
    version: str,
    **release: str,
) -> dict:
    """A manifest as the release scripts sign it.

    An unpaired agent learns the relay pairing key from it, and takes that key
    only from a manifest that is not older than itself. An agent installs only
    a newer version. ``release`` names the files of such a release.
    """
    body = {
        "version": version,
        "tarball_url": "https://e2e.invalid/agent.tar.gz",
        "tarball_sha256": "0" * 64,
        "wheel_url": "https://e2e.invalid/agent.whl",
        "wheel_sha256": "0" * 64,
        "released_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "trust": {"relay_pairing_public_keys": [public_key_text(pairing_key)]},
        **release,
    }
    return {"body": body, "signature_b64": b64(release_key.sign(canonical_json(body)))}


def write_installed_prefix(
    prefix: Path, relay_ws_url: str, release_public_key: str, *, keep_identity: bool = False
) -> None:
    """Lay out a prefix as the installer leaves it: the pinned release key and
    an env file that names the relay. Its agent boots unpaired, except when
    ``keep_identity`` keeps what an earlier pairing wrote into the env file.

    A pairing code from a killed run goes: another relay does not know its nonce.
    """
    layout = InstallLayout(prefix=prefix)
    layout.trust_dir.mkdir(parents=True, exist_ok=True)
    layout.trust_public_key.write_text(
        release_public_key + "\n", encoding="utf-8", newline="\n"
    )
    env_file = env_path_for_prefix(prefix)
    current = env_file.read_text(encoding="utf-8") if keep_identity else ""
    atomic_write(
        env_file, render_template(current, overrides={"RELAY_SERVER_URL": relay_ws_url})
    )
    restrict_perms(env_file)
    clear_pending_pairing(layout)


def paired_agent_id(env_text: str) -> str | None:
    """The agent ID in an agent's env file, or None before a pairing wrote one."""
    values = parse_env_file(env_text)
    return values.get("RELAY_AGENT_ID") if values.get("RELAY_AGENT_TOKEN") else None


def code_in(output: str) -> str | None:
    """The code line that ``show-qr`` or ``devices add`` printed."""
    codes = [line.strip() for line in output.splitlines() if line.startswith(_CODE_PREFIXES)]
    return codes[0] if len(codes) == 1 else None
