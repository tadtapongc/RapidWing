"""Optional STL-vs-STEP Hausdorff parity test (< 0.1 mm) when build123d is installed."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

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


def test_step_coordinates_are_written_in_millimetres(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STEP files declare mm. Runs without build123d: a stand-in records what the exporter draws."""
    points: list[tuple[float, float, float]] = []
    lengths: list[float] = []

    def _extrude(_face, amount, dir):
        lengths.append(amount)
        return MagicMock()

    fake = MagicMock()
    fake.Spline.side_effect = lambda pts: points.extend(pts)
    fake.Line.side_effect = lambda *pts: points.extend(pts)
    fake.extrude.side_effect = _extrude
    monkeypatch.setitem(sys.modules, "build123d", fake)

    geom = build_wing_geometry(StudyConfig.from_json(STUDY_PATH).build_design())
    export_wing_step(geom, tmp_path / "wing.step")

    contours = np.vstack([el.contour_zy for el in geom.stations[0].elements] + [geom.endplate_outline_zy])
    drawn = np.array(points)
    assert np.ptp(drawn[:, 2]) == pytest.approx(1e3 * np.ptp(contours[:, 0]))
    assert np.ptp(drawn[:, 1]) == pytest.approx(1e3 * np.ptp(contours[:, 1]))
    assert lengths[-1] == pytest.approx(1e3 * (geom.endplate_x_outer - geom.endplate_x_inner))
    assert max(lengths) == pytest.approx(1e3 * geom.endplate_x_inner, rel=0.01)
