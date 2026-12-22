"""Regenerate the committed RapidFOAM config snapshots (manual, opt-in).

Each ``<study>_<fidelity>.json`` pins the config RapidWing hands to RapidFOAM for a shipped
study. A difference means trials would be meshed or solved differently and are no longer
comparable with recorded ones, so it is a decision, not something to accept automatically: run
this only after deciding the new output is right, then review ``git diff tests/golden``.

Usage (from the repository root):
    .venv/Scripts/python.exe tests/golden/regenerate.py
"""

from __future__ import annotations

import json
from pathlib import Path

from rapidwing.cfd.rapidfoam_adapter import build_rapidfoam_config
from rapidwing.schema import StudyConfig

GOLDEN = Path(__file__).resolve().parent
STUDIES = GOLDEN.parents[1] / "studies"
# (study, fidelity, reconstruct) as the exploration and verification stages use them.
CASES = [
    (study, fidelity, reconstruct)
    for study in ("rear_wing_3elem", "front_wing_ground")
    for fidelity, reconstruct in (("fast", "none"), ("standard", "latest"))
]


def golden_path(study: str, fidelity: str) -> Path:
    return GOLDEN / f"{study}_{fidelity}.json"


def render(study: str, fidelity: str, reconstruct: str) -> str:
    cfg = StudyConfig.from_json(STUDIES / f"{study}.json")
    out = build_rapidfoam_config(cfg.build_design(), cfg.cfd, fidelity=fidelity, reconstruct=reconstruct)
    return json.dumps(out, indent=2, sort_keys=True) + "\n"


def main() -> None:
    for study, fidelity, reconstruct in CASES:
        path = golden_path(study, fidelity)
        text = render(study, fidelity, reconstruct)
        changed = not path.is_file() or path.read_text(encoding="utf-8") != text
        path.write_text(text, encoding="utf-8", newline="\n")
        print(f"{'changed  ' if changed else 'unchanged'} {path.name}")


if __name__ == "__main__":
    main()
