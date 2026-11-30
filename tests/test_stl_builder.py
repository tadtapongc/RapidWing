"""Tests for pure-NumPy watertight per-part and planar-trimmed combined STL generation."""

from __future__ import annotations

from pathlib import Path

import pytest

from rapidwing.cad.stl_builder import export_combined_stl, export_wing_stls
from rapidwing.geometry.wing import build_wing_geometry
from rapidwing.schema import StudyConfig

STUDY_PATH = Path(__file__).resolve().parents[1] / "studies" / "rear_wing_3elem.json"


@pytest.mark.parametrize("gurney_mm", [0.0, 8.0])
def test_per_part_stls_are_strictly_watertight(tmp_path: Path, gurney_mm: float) -> None:
    study = StudyConfig.from_json(STUDY_PATH)
    design = study.build_design({"gurney.height_mm": gurney_mm})
    geom = build_wing_geometry(design)

    stl_paths, reports = export_wing_stls(geom, tmp_path / "stl", verify=True)
    assert set(stl_paths.keys()) == {"mainplane", "flap1", "flap2", "endplate"}

    for part_name, path in stl_paths.items():
        assert path.is_file()
        text = path.read_text(encoding="utf-8")
        assert text.startswith(f"solid {part_name}\n")
        assert text.strip().endswith(f"endsolid {part_name}")

        rep = reports[part_name]
        assert rep.watertight
        assert rep.open_edges == 0
        assert rep.non_manifold_edges == 0
        assert rep.degenerate_triangles == 0
        assert rep.signed_volume > 0.0

    # Verify exact bounding box accuracy against rules_box and half_span
    ep_rep = reports["endplate"]
    assert ep_rep.bbox_min[0] == pytest.approx(design.half_span - design.endplate.thickness_m, abs=1e-6)
    assert ep_rep.bbox_max[0] == pytest.approx(design.half_span, abs=1e-6)
    assert ep_rep.bbox_min[1] >= design.rules_box.min[1] - 1e-6
    assert ep_rep.bbox_max[1] <= design.rules_box.max[1] + 1e-6

    mp_rep = reports["mainplane"]
    assert mp_rep.bbox_min[0] == pytest.approx(0.0, abs=1e-6)
    assert mp_rep.bbox_max[0] == pytest.approx(
        design.half_span - design.endplate.thickness_m + design.endplate.embed_m, abs=1e-6
    )


def test_combined_planar_trimmed_stl_is_watertight_zero_overlap(tmp_path: Path) -> None:
    study = StudyConfig.from_json(STUDY_PATH)
    design = study.build_design({"gurney.height_mm": 0.0})
    geom = build_wing_geometry(design)

    out_path, rep = export_combined_stl(geom, tmp_path / "combined.stl", verify=True)
    assert out_path.is_file()
    assert rep.watertight
    assert rep.open_edges == 0
    assert rep.non_manifold_edges == 0
    assert rep.degenerate_triangles == 0
    assert rep.signed_volume > 0.0

    content = out_path.read_text(encoding="utf-8")
    for part in ("mainplane", "flap1", "flap2", "endplate"):
        assert f"solid {part}\n" in content
        assert f"endsolid {part}\n" in content
