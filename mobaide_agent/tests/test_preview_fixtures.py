"""Python arm of the dev-server preview golden fixtures shared with the iOS,
Android and web clients.

Every case survives ``model_validate`` → ``model_dump(mode="json")`` unchanged
(but for a request field that an older client leaves out), the list golden names every reason the agent gives for previews being off,
and the version golden's preview capabilities are what the agent advertises.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import get_args

import pytest

from mobaide.agent.settings.models import PreviewsSettingsRequest
from mobaide.preview.models import (
    CreatePreviewRequest,
    PreviewGrant,
    PreviewsChangedPayload,
    PreviewsOffReason,
    PreviewsResponse,
)

# Resolved from this file, never the CWD.
_FIXTURE_DIR = (
    Path(__file__).resolve().parents[2] / "tests" / "protocol_fixtures" / "dto" / "agent"
)
_MODELS = {
    "PreviewsResponse": PreviewsResponse,
    "PreviewGrant": PreviewGrant,
    "PreviewsChangedPayload": PreviewsChangedPayload,
    "CreatePreviewRequest": CreatePreviewRequest,
    "PreviewsSettingsRequest": PreviewsSettingsRequest,
}


def _load(name: str) -> dict:
    doc = json.loads((_FIXTURE_DIR / f"{name}.json").read_text(encoding="utf-8"))
    assert doc["type"] == name
    assert doc["cases"], f"{name} has no cases — the golden would assert nothing"
    return doc


def _cases():
    for name, model in _MODELS.items():
        for case in _load(name)["cases"]:
            yield pytest.param(model, case, id=f"{name}:{case['name']}")


def _strip_nulls(value):
    if isinstance(value, dict):
        return {k: _strip_nulls(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_strip_nulls(v) for v in value]
    return value


@pytest.mark.parametrize(("model", "case"), list(_cases()))
def test_wire_round_trips_through_model(model, case):
    decoded = model.model_validate(case["wire"])

    assert decoded.model_dump(
        mode="json", exclude_unset=model is PreviewsSettingsRequest
    ) == case["wire"]


@pytest.mark.parametrize(("model", "case"), list(_cases()))
def test_decoded_canonical_is_wire_without_nulls(model, case):
    expected = _strip_nulls(case["wire"])

    if "decoded_canonical" in case:
        assert case["decoded_canonical"] == expected
    else:
        assert expected == case["wire"], "a wire with nulls needs decoded_canonical"


def test_list_golden_covers_every_reason_clients_must_render():
    reasons = {case["wire"]["reason"] for case in _load("PreviewsResponse")["cases"]}

    assert set(get_args(PreviewsOffReason)) <= reasons


async def test_version_golden_preview_capabilities_are_what_the_agent_advertises(client):
    cases = {case["name"]: case for case in _load("VersionInfoResponse")["cases"]}
    golden = cases["preview_capability"]["wire"]["capabilities"]

    advertised = (await client.get("/api/version")).json()["capabilities"]

    assert {key: advertised.get(key) for key in golden} == golden
