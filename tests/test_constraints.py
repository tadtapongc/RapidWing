"""Tests for <10 ms pre-CFD geometry, structural, FSAE regulatory, and meshability gate."""

from __future__ import annotations

import time
from pathlib import Path

from rapidwing.geometry.constraints import validate_wing_geometry
from rapidwing.geometry.wing import build_wing_geometry
from rapidwing.schema import Box3D, ConstraintConfig, StudyConfig

STUDY_PATH = Path(__file__).resolve().parents[1] / "studies" / "rear_wing_3elem.json"


def test_default_rear_wing_study_is_valid_and_fast() -> None:
    study = StudyConfig.from_json(STUDY_PATH)
    design = study.build_design()

    t0 = time.perf_counter()
    geom = build_wing_geometry(design)
    res = validate_wing_geometry(geom, study.constraints)
    elapsed_ms = (time.perf_counter() - t0) * 1e3

    assert res.valid, res.summary
    assert res.metrics["min_slot_gap_mm"] >= 8.0
    assert res.metrics["min_element_clearance_mm"] >= 6.0
    assert elapsed_ms < 50.0  # comfortably fast even on first cold call


def test_rejects_narrow_slot_gap_and_subcell_te() -> None:
    study = StudyConfig.from_json(STUDY_PATH)
    design = study.build_design({"flap2.slot_gap": 0.005})
    geom = build_wing_geometry(design)

    strict_cfg = ConstraintConfig(
        min_slot_gap_m=0.008,
        finest_edge_cell_m=0.0014,  # requires TE >= 2.1 mm (> 1.5 mm)
    )
    res = validate_wing_geometry(geom, strict_cfg)
    codes = {v.code for v in res.violations}
    assert not res.valid
    assert "slot_gap" in codes
    assert "te_thickness" in codes


def test_rejects_non_monotone_aoa() -> None:
    study = StudyConfig.from_json(STUDY_PATH)
    design = study.build_design({"flap1.aoa_deg": 40.0, "flap2.aoa_deg": 41.0})
    geom = build_wing_geometry(design)
    res = validate_wing_geometry(geom, study.constraints)
    assert not res.valid
    assert any(v.code == "monotone_aoa" for v in res.violations)


def test_rejects_keepout_box_intrusion() -> None:
    study = StudyConfig.from_json(STUDY_PATH)
    base_design = study.build_design()
    base_geom = build_wing_geometry(base_design)
    # Place a tire keep-out box directly over mainplane LE
    le_z, le_y = base_geom.stations[0].elements[0].le_zy
    keepout = Box3D(min=(0.0, le_y - 0.05, le_z - 0.05), max=(0.50, le_y + 0.05, le_z + 0.05))
    bad_design = type(base_design)(**{**base_design.__dict__, "keepout_boxes": (keepout,)})
    res = validate_wing_geometry(build_wing_geometry(bad_design), study.constraints)
    assert not res.valid
    assert any(v.code == "keepout_box" for v in res.violations)
