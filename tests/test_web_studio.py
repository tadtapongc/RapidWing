"""Tests for RapidWing Web Studio FastAPI endpoints (skipped if optional [web] extra not installed)."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest


def _fastapi_available() -> bool:
    try:
        import fastapi  # noqa: F401
        return True
    except ImportError:
        return False


pytestmark = pytest.mark.skipif(
    not _fastapi_available(), reason="Optional [web] fastapi extra not installed"
)


def test_studio_designer_preview_drs_stl_and_zip() -> None:
    from rapidwing.web.routers.designer import (
        DesignPreviewRequest,
        download_design_zip,
        list_studies,
        preview_design,
        preview_stl_bundle,
    )

    studies = list_studies()
    study_files = {s["file"] for s in studies["studies"]}
    assert "rear_wing_3elem.json" in study_files
    assert "front_wing_ground.json" in study_files
    assert "s1223" in studies["airfoils"]

    # 1. Nominal rear wing preview
    prev = preview_design(DesignPreviewRequest(study_file="rear_wing_3elem.json"))
    assert prev["valid"] is True
    assert len(prev["elements"]) == 3
    assert prev["elements"][1]["slot_arrow"] is not None

    # 2. DRS-open preview
    drs = preview_design(
        DesignPreviewRequest(study_file="rear_wing_3elem.json", attitude="drs_open")
    )
    assert drs["valid"] is True
    assert drs["elements"][2]["aoa_deg"] == pytest.approx(6.0)

    # 3. Front wing braking-dive preview
    fw = preview_design(
        DesignPreviewRequest(study_file="front_wing_ground.json", attitude="braking_dive")
    )
    assert fw["valid"] is True
    assert fw["station_count"] == 3
    assert fw["footplate_box"] is not None

    # 4. In-memory watertight STL bundle for Three.js
    bundle = preview_stl_bundle(DesignPreviewRequest(study_file="rear_wing_3elem.json"))
    assert set(bundle["parts"].keys()) == {"mainplane", "flap1", "flap2", "endplate"}
    for part in bundle["parts"].values():
        assert part["watertight"] is True
        assert part["open_edges"] == 0

    # 5. Manufacturing CAD .zip download
    resp = download_design_zip(DesignPreviewRequest(study_file="rear_wing_3elem.json"))
    assert resp.media_type == "application/zip"
    with zipfile.ZipFile(io.BytesIO(resp.body), "r") as zf:
        names = set(zf.namelist())
        assert "design.json" in names
        assert "stl/mainplane.stl" in names
        assert "stl/endplate.stl" in names


def test_studio_feasibility_check_compare_and_cluster_status() -> None:
    from rapidwing.web.routers.cluster import get_status
    from rapidwing.web.routers.runs import (
        CompareRequest,
        FeasibilityCheckRequest,
        check_design_space_feasibility,
        compare_candidates,
    )

    st = get_status()
    assert st["connected"] is False

    feas = check_design_space_feasibility(
        FeasibilityCheckRequest(study_file="rear_wing_3elem.json", n_samples=32)
    )
    assert feas["n_samples"] == 32
    assert feas["valid_pct"] > 50.0

    cmp = compare_candidates(
        CompareRequest(
            study_file="rear_wing_3elem.json",
            candidates=[
                {"label": "A", "params": {"flap2.aoa_deg": 48.0}, "downforce_N": 180.0, "drag_N": 60.0},
                {"label": "B", "params": {"flap2.aoa_deg": 60.0}, "downforce_N": 205.0, "drag_N": 74.0},
            ],
        )
    )
    assert len(cmp["candidates"]) == 2
    assert cmp["candidates"][0]["lap_time_J"] == pytest.approx(60.0)
    assert len(cmp["candidates"][1]["elements"]) == 3
