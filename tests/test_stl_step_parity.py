"""Optional STL-vs-STEP Hausdorff parity test (< 0.1 mm) when build123d is installed."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from rapidwing.cad.step_exporter import (
    build123d_available,
    compute_stl_step_hausdorff_mm,
    export_wing_step,
)
from rapidwing.cad.stl_builder import build_wing_meshes
from rapidwing.geometry.wing import build_wing_geometry
from rapidwing.schema import StudyConfig

STUDY_PATH = Path(__file__).resolve().parents[1] / "studies" / "rear_wing_3elem.json"


@pytest.mark.skipif(not build123d_available(), reason="Optional build123d extra not installed")
def test_stl_vs_step_hausdorff_parity_under_0_1mm(tmp_path: Path) -> None:
    study = StudyConfig.from_json(STUDY_PATH)
    design = study.build_design({"gurney.height_mm": 0.0})
    geom = build_wing_geometry(design)

    meshes = build_wing_meshes(geom, verify=True)
    all_stl_verts = np.vstack([m.vertices for m in meshes.values()])

    step_path = export_wing_step(geom, tmp_path / "wing.step")
    assert step_path.is_file()

    max_err_mm = compute_stl_step_hausdorff_mm(all_stl_verts, step_path)
    assert max_err_mm < 0.1
