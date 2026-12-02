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


# ---------------------------------------------------------------------------
# End-cap quality: near-collinear cap triangles made OpenFOAM surfaceCheck report
# flap1 as self-intersecting, so RapidFOAM rejected these converged cluster trials.
# ---------------------------------------------------------------------------

import numpy as np  # noqa: E402

from rapidwing.cad.stl_builder import (  # noqa: E402
    MIN_TRIANGLE_QUALITY,
    TriMesh,
    _zipper_triangulate,
    check_mesh_watertight,
    ear_clip_triangulate,
    triangle_quality,
    triangulate_cap,
)
from rapidwing.geometry.section import ensure_ccw, polygon_signed_area  # noqa: E402

# rw26_3elem_opt trials 12, 44, 47: flap1 min surfaceCheck quality 1.9e-17 / 6.2e-16 / 2.5e-16
CLUSTER_UNUSABLE_TRIALS = {
    "trial12": {
        "mainplane.aoa_deg": 5.71736971475184,
        "flap1.aoa_deg": 23.35128065943718,
        "flap1.slot_gap": 0.0146097513474524,
        "flap1.slot_overlap": 0.022152320174500348,
        "flap2.aoa_deg": 63.76098100468516,
        "flap2.slot_gap": 0.017363858613185585,
        "flap2.slot_overlap": 0.015062586129643025,
        "gurney.height_mm": 1.6577498205006123,
    },
    "trial44": {
        "mainplane.aoa_deg": 11.655185870492286,
        "flap1.aoa_deg": 24.605416075232103,
        "flap1.slot_gap": 0.022784615218505392,
        "flap1.slot_overlap": 0.013716976370061394,
        "flap2.aoa_deg": 61.78518460483164,
        "flap2.slot_gap": 0.0161279300015085,
        "flap2.slot_overlap": 0.018978347137220176,
        "gurney.height_mm": 11.969210480513814,
    },
    "trial47": {
        "mainplane.aoa_deg": 5.169900310025312,
        "flap1.aoa_deg": 32.888971549278146,
        "flap1.slot_gap": 0.02017906137290814,
        "flap1.slot_overlap": 0.003947345252761861,
        "flap2.aoa_deg": 58.30636394699268,
        "flap2.slot_gap": 0.012649611083988533,
        "flap2.slot_overlap": 0.008078151958750855,
        "gurney.height_mm": 4.478996905191321,
    },
}


def _read_ascii_stl_triangles(path: Path) -> np.ndarray:
    verts = [
        [float(v) for v in line.split()[1:4]]
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip().startswith("vertex")
    ]
    return np.asarray(verts, dtype=float).reshape(-1, 3, 3)


@pytest.mark.parametrize("trial", sorted(CLUSTER_UNUSABLE_TRIALS))
def test_cluster_rejected_designs_now_export_cfd_ready_stls(tmp_path: Path, trial: str) -> None:
    study = StudyConfig.from_json(STUDY_PATH)
    geom = build_wing_geometry(study.build_design(CLUSTER_UNUSABLE_TRIALS[trial]))
    stl_paths, reports = export_wing_stls(geom, tmp_path / "stl", verify=True)
    for name, path in stl_paths.items():
        assert reports[name].cfd_ready, reports[name]
        # Check the file as OpenFOAM reads it (after ASCII %.8e rounding), not just in memory.
        q = triangle_quality(_read_ascii_stl_triangles(path))
        assert q.min() >= MIN_TRIANGLE_QUALITY, f"{name}: min quality {q.min():.2e}"


@pytest.mark.parametrize("element_idx, gurney_mm", [(0, 0.0), (1, 0.0), (2, 0.0), (2, 8.0)])
def test_airfoil_caps_use_valid_zipper_strip(element_idx: int, gurney_mm: float) -> None:
    study = StudyConfig.from_json(STUDY_PATH)
    geom = build_wing_geometry(study.build_design({"gurney.height_mm": gurney_mm}))
    poly = ensure_ccw(geom.stations[0].elements[element_idx].contour_zy)

    tris = _zipper_triangulate(poly)
    assert tris is not None  # no fallback to sliver-prone ear clipping, Gurney tab included
    assert len(tris) == len(poly) - 2
    signed = [
        (poly[b, 0] - poly[a, 0]) * (poly[c, 1] - poly[a, 1])
        - (poly[b, 1] - poly[a, 1]) * (poly[c, 0] - poly[a, 0])
        for a, b, c in tris
    ]
    assert min(signed) > 0.0
    assert 0.5 * sum(signed) == pytest.approx(polygon_signed_area(poly), rel=1e-9)
    assert triangle_quality(poly[tris]).min() > 1e-4
    # Ear clipping on the same thin contour is what produced the slivers
    assert triangle_quality(poly[ear_clip_triangulate(poly)]).min() < 1e-6


def test_triangulate_cap_falls_back_for_non_strip_polygons() -> None:
    # A comb (three teeth) cannot be zipped between two monotone chains
    comb = ensure_ccw(
        np.array(
            [[0, 0], [5, 0], [5, 3], [4, 3], [4, 1], [3, 1], [3, 3], [2, 3], [2, 1], [1, 1], [1, 3], [0, 3]],
            dtype=float,
        )
    )
    assert _zipper_triangulate(comb) is None
    tris = triangulate_cap(comb)
    assert len(tris) == len(comb) - 2
    area = sum(
        0.5 * abs(
            (comb[b, 0] - comb[a, 0]) * (comb[c, 1] - comb[a, 1])
            - (comb[b, 1] - comb[a, 1]) * (comb[c, 0] - comb[a, 0])
        )
        for a, b, c in tris
    )
    assert area == pytest.approx(polygon_signed_area(comb))


def test_quality_gate_rejects_sliver_caps_that_watertightness_misses() -> None:
    study = StudyConfig.from_json(STUDY_PATH)
    geom = build_wing_geometry(study.build_design(CLUSTER_UNUSABLE_TRIALS["trial47"]))
    contour = ensure_ccw(geom.stations[0].elements[1].contour_zy)
    n = len(contour)
    xs = (0.0, 0.48)
    verts = np.vstack([np.column_stack([np.full(n, x), contour[:, 1], contour[:, 0]]) for x in xs])
    i = np.arange(n)
    j = (i + 1) % n
    walls = np.vstack([np.column_stack([i, n + i, n + j]), np.column_stack([i, n + j, j])])
    old_cap = ear_clip_triangulate(contour)  # the pre-fix cap triangulation
    tris = np.vstack([walls, old_cap, old_cap[:, [0, 2, 1]] + n])
    rep = check_mesh_watertight(TriMesh(name="flap1", vertices=verts, triangles=tris))
    assert rep.watertight  # topologically fine, which is why the old check let it through
    assert not rep.cfd_ready
    assert rep.min_triangle_quality < MIN_TRIANGLE_QUALITY
