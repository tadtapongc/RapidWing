"""Golden snapshots of the RapidFOAM config built for the shipped studies (see ``tests/golden/regenerate.py``)."""

from __future__ import annotations

import json

import pytest

from tests.golden.regenerate import CASES, golden_path, render


@pytest.mark.parametrize(("study", "fidelity", "reconstruct"), CASES)
def test_rapidfoam_config_matches_golden(study: str, fidelity: str, reconstruct: str) -> None:
    expected = json.loads(golden_path(study, fidelity).read_text(encoding="utf-8"))
    assert json.loads(render(study, fidelity, reconstruct)) == expected
