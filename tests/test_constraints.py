"""Tests for <10 ms pre-CFD geometry, structural, FSAE regulatory, and meshability gate."""

from __future__ import annotations

import json
import time
from dataclasses import replace
from pathlib import Path

import pytest

from rapidwing.geometry.constraints import validate_wing_geometry
from rapidwing.geometry.wing import build_wing_geometry
from rapidwing.schema import Box3D, ConstraintConfig, StudyConfig, unknown_study_keys

STUDY_PATH = Path(__file__).resolve().parents[1] / "studies" / "rear_wing_3elem.json"
FRONT_STUDY = STUDY_PATH.with_name("front_wing_ground.json")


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


def _with_keepout(study: StudyConfig, box: Box3D):
    return build_wing_geometry(replace(study.build_design(), keepout_boxes=(box,)))


def _keepout_parts(geom, study: StudyConfig) -> set[str]:
    res = validate_wing_geometry(geom, study.constraints)
    return {v.message.split(":")[0] for v in res.violations if v.code == "keepout_box"}


def test_keepout_box_between_stations_is_checked() -> None:
    study = StudyConfig.from_json(STUDY_PATH)
    le_z, le_y = build_wing_geometry(study.build_design()).stations[0].elements[0].le_zy
    # The uniform wing only has stations at the root and the tip; this box touches neither.
    box = Box3D(min=(0.20, le_y - 0.05, le_z - 0.05), max=(0.25, le_y + 0.05, le_z + 0.05))
    assert _keepout_parts(_with_keepout(study, box), study) == {"mainplane"}


def test_keepout_box_is_checked_on_the_lofted_section() -> None:
    study = StudyConfig.from_json(FRONT_STUDY)
    geom = build_wing_geometry(study.build_design())
    a, b = geom.stations[-2], geom.stations[-1]
    mid = 0.5 * (a.elements[0].contour_zy + b.elements[0].contour_zy)
    z, y = mid.mean(axis=0)
    x = 0.5 * (a.x + b.x)
    box = Box3D(min=(x - 0.002, y - 0.001, z - 0.001), max=(x + 0.002, y + 0.001, z + 0.001))
    assert "mainplane" in _keepout_parts(_with_keepout(study, box), study)


def test_keepout_box_covers_endplate_and_footplate() -> None:
    rear = StudyConfig.from_json(STUDY_PATH)
    geom = build_wing_geometry(rear.build_design())
    z0, y0 = geom.endplate_outline_zy.min(axis=0)
    corner = Box3D(min=(geom.endplate_x_inner, y0, z0), max=(geom.endplate_x_outer + 0.1, y0 + 0.03, z0 + 0.03))
    assert _keepout_parts(_with_keepout(rear, corner), rear) == {"endplate"}
    beside = Box3D(min=(geom.endplate_x_outer, y0, z0), max=(geom.endplate_x_outer + 0.1, y0 + 0.3, z0 + 0.3))
    assert _keepout_parts(_with_keepout(rear, beside), rear) == set()  # touching is allowed

    front = StudyConfig.from_json(FRONT_STUDY)
    fgeom = build_wing_geometry(front.build_design())
    fp = fgeom.footplate_box
    assert fp is not None
    inboard = Box3D(min=(fp.min[0] - 0.01, fp.min[1], fp.min[2]), max=(fp.min[0] + 0.005, fp.max[1], fp.max[2]))
    assert "footplate" in _keepout_parts(_with_keepout(front, inboard), front)
    # The shipped study's own tyre box stays clear of the wing.
    assert front.keepout_boxes and _keepout_parts(fgeom, front) == set()


def test_unknown_design_parameters_are_rejected() -> None:
    study = StudyConfig.from_json(STUDY_PATH)
    for name in ("flap2.aoa", "flap9.aoa_deg", "mainplane.slot_gap", "station0.chord_scale"):
        with pytest.raises(ValueError, match=name):
            study.build_design({name: 1.0})
    StudyConfig.from_json(FRONT_STUDY).build_design({"station1.chord_scale": 0.95, "ride_height_m": 0.04})

    for path in sorted(STUDY_PATH.parent.glob("*.json")):
        StudyConfig.from_json(path).check_design_space()
    with pytest.raises(ValueError, match="flap2.aoa"):
        replace(study, design_space={"flap2.aoa": (1.0, 2.0)}).check_design_space()
    with pytest.raises(ValueError, match="above upper bound"):
        replace(study, design_space={"flap2.aoa_deg": (50.0, 40.0)}).check_design_space()


def test_chord_ratio_flap_follows_the_mainplane_chord() -> None:
    raw = json.loads(STUDY_PATH.read_text(encoding="utf-8"))
    raw["elements"][1].pop("chord", None)
    raw["elements"][1]["chord_ratio"] = 0.6
    study = StudyConfig.from_dict(raw)
    main = study.elements[0].chord
    assert study.build_design().elements[1].chord == pytest.approx(0.6 * main)
    assert study.build_design({"mainplane.chord": 1.2 * main}).elements[1].chord == pytest.approx(0.72 * main)
    explicit = study.build_design({"mainplane.chord": 1.2 * main, "flap1.chord": 0.2})
    assert explicit.elements[1].chord == pytest.approx(0.2)


def test_unknown_study_keys_are_reported(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    for path in sorted(STUDY_PATH.parent.glob("*.json")):
        assert unknown_study_keys(json.loads(path.read_text(encoding="utf-8"))) == [], path.name
    study = StudyConfig.from_json(FRONT_STUDY)
    assert unknown_study_keys(study.to_dict()) == []

    raw = json.loads(STUDY_PATH.read_text(encoding="utf-8"))
    raw["_note"] = "comment"
    raw["constraints"]["min_slotgap_m"] = 0.01
    raw["cfd"]["velocty"] = 16.67
    raw["elements"][1]["aoa"] = 30.0
    bad = tmp_path / "typo.json"
    bad.write_text(json.dumps(raw), encoding="utf-8")
    StudyConfig.from_json(bad)
    assert "constraints.min_slotgap_m, cfd.velocty, elements[1].aoa" in caplog.text
    assert "_note" not in caplog.text
