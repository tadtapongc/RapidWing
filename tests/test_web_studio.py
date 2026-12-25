"""Tests for RapidWing Web Studio FastAPI endpoints (skipped if optional [web] extra not installed)."""

from __future__ import annotations

import io
import json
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
    assert cmp["candidates"][0]["lap_time_J"] == pytest.approx(150.0)  # 180 - 0.5 * 60
    assert len(cmp["candidates"][1]["elements"]) == 3


def test_studio_json_editor_validate_save_delete() -> None:
    import json

    from fastapi import HTTPException

    from rapidwing.web.routers.designer import (
        StudyJsonRequest,
        StudySaveRequest,
        delete_study_json,
        list_studies,
        save_study_json,
        validate_study_json,
    )
    from rapidwing.web.state import STUDIES_DIR

    base_path = STUDIES_DIR / "rear_wing_3elem.json"
    raw_valid = base_path.read_text(encoding="utf-8")

    # 1. Valid study JSON passes both schema & midpoint geometry checks
    vres = validate_study_json(StudyJsonRequest(raw_json=raw_valid))
    assert vres["schema_valid"] is True
    assert vres["geometry_valid"] is True
    assert vres["n_elements"] == 3
    assert vres["n_design_vars"] >= 1

    # 2. Malformed JSON syntax raises HTTP 400
    with pytest.raises(HTTPException) as exc_syn:
        validate_study_json(StudyJsonRequest(raw_json="{ invalid json"))
    assert exc_syn.value.status_code == 400
    assert "syntax error" in exc_syn.value.detail.lower()

    # 3. Invalid StudyConfig schema raises HTTP 400
    with pytest.raises(HTTPException) as exc_sch:
        validate_study_json(StudyJsonRequest(raw_json='{"study_name": "broken"}'))
    assert exc_sch.value.status_code == 400

    # 4. Save custom study, verify it appears in list_studies, then delete it
    tmp_name = "_pytest_custom_study.json"
    tmp_path = STUDIES_DIR / tmp_name
    try:
        cfg = json.loads(raw_valid)
        cfg["study_name"] = "pytest_custom_rear"
        sres = save_study_json(
            StudySaveRequest(filename=tmp_name, raw_json=json.dumps(cfg))
        )
        assert sres["ok"] is True
        assert sres["file"] == tmp_name
        assert tmp_path.is_file()

        files = {s["file"] for s in list_studies()["studies"]}
        assert tmp_name in files

        dres = delete_study_json(tmp_name)
        assert dres["ok"] is True
        assert not tmp_path.exists()
    finally:
        if tmp_path.exists():
            tmp_path.unlink()

    # 5. Built-in presets cannot be deleted
    with pytest.raises(HTTPException) as exc_prot:
        delete_study_json("rear_wing_3elem.json")
    assert exc_prot.value.status_code == 400
    assert "cannot be deleted" in exc_prot.value.detail.lower()


def test_studio_live_wing_builder_add_delete_elements_and_airfoil_upload() -> None:
    import json

    from rapidwing.web.routers.designer import (
        AirfoilUploadRequest,
        DesignPreviewRequest,
        preview_design,
        preview_stl_bundle,
        upload_airfoil_dat,
    )
    from rapidwing.web.state import AIRFOILS_DIR, STUDIES_DIR

    cfg = json.loads((STUDIES_DIR / "rear_wing_3elem.json").read_text(encoding="utf-8"))

    # 1. Dynamically add a 4th element in-memory (no disk write needed)
    cfg4 = json.loads(json.dumps(cfg))
    cfg4["elements"].append(
        {
            "name": "flap3",
            "airfoil": "e423",
            "chord": 0.11,
            "aoa_deg": 66.0,
            "slot_gap": 0.012,
            "slot_overlap": 0.006,
            "te_thickness_mm": 1.5,
            "min_spar_thickness_mm": 8.0,
        }
    )
    prev4 = preview_design(
        DesignPreviewRequest(
            study_config=cfg4,
            params={"flap3.aoa_deg": 66.0, "flap3.slot_gap": 0.012, "flap3.slot_overlap": 0.006},
        )
    )
    assert len(prev4["elements"]) == 4
    assert prev4["elements"][3]["name"] == "flap3"
    assert prev4["elements"][3]["overlap_seg"] is not None

    # 2. Dynamically remove elements down to 2 elements + disable endplate -> valid 3D STL
    cfg2 = json.loads(json.dumps(cfg))
    cfg2["elements"] = cfg2["elements"][:2]
    cfg2["endplate"]["enabled"] = False
    bundle2 = preview_stl_bundle(DesignPreviewRequest(study_config=cfg2))
    assert set(bundle2["parts"].keys()) == {"mainplane", "flap1"}
    assert all(p["watertight"] for p in bundle2["parts"].values())

    # 3. Upload custom .dat airfoil and clean up
    sample_dat = (AIRFOILS_DIR / "s1223.dat").read_text(encoding="utf-8")
    tmp_af_name = "pytest_custom_af"
    tmp_af_path = AIRFOILS_DIR / f"{tmp_af_name}.dat"
    try:
        up = upload_airfoil_dat(AirfoilUploadRequest(name=f"{tmp_af_name}.dat", content=sample_dat))
        assert up["ok"] is True
        assert tmp_af_name in up["airfoils"]
        assert up["max_thickness_pct"] > 5.0
    finally:
        if tmp_af_path.exists():
            tmp_af_path.unlink()


def test_studio_archive_bookmarks_and_local_run_delete() -> None:
    import json

    from fastapi import HTTPException

    from rapidwing.web.routers.runs import (
        BookmarkCreateRequest,
        create_bookmark,
        delete_bookmark,
        delete_local_run,
        get_runs_archive,
        list_bookmarks,
    )
    from rapidwing.web.state import RUNS_DIR

    # 1. Create a temporary synthetic cached sweep run under runs/ and verify Archive sees it
    tmp_run = RUNS_DIR / "_pytest_archive_sweep"
    tmp_run.mkdir(parents=True, exist_ok=True)
    try:
        (tmp_run / "sweep_cached_results.json").write_text(
            json.dumps(
                {
                    "name": "_pytest_archive_sweep",
                    "kind": "sweep",
                    "trials": [
                        {
                            "trial_id": 1,
                            "name": "pt00",
                            "stage": "explore",
                            "state": "COMPLETE",
                            "feasible": True,
                            "downforce_N": 192.5,
                            "drag_N": 64.0,
                            "params": {"flap2.aoa_deg": 56.0},
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        arch = get_runs_archive()
        assert arch["summary"]["total_runs"] >= 1
        found = next((r for r in arch["runs"] if r["name"] == "_pytest_archive_sweep"), None)
        assert found is not None
        assert found["best_downforce_N"] == pytest.approx(192.5)
        assert found["winner"] is not None

        # Delete local run cleanly
        dres = delete_local_run("_pytest_archive_sweep")
        assert dres["ok"] is True
        assert not tmp_run.exists()
    finally:
        if tmp_run.exists():
            import shutil
            shutil.rmtree(tmp_run)

    # Path traversal rejected
    with pytest.raises(HTTPException):
        delete_local_run("..secret")

    # 2. Persistent wing bookmarks create / list / delete
    bm_res = create_bookmark(
        BookmarkCreateRequest(
            label="_pytest_baseline",
            study_file="rear_wing_3elem.json",
            params={"flap2.aoa_deg": 54.0},
            downforce_N=188.0,
            drag_N=61.5,
        )
    )
    bm_id = bm_res["bookmark"]["id"]
    try:
        listed = list_bookmarks()["bookmarks"]
        assert any(b["id"] == bm_id for b in listed)
    finally:
        del_res = delete_bookmark(bm_id)
        assert del_res["ok"] is True


def test_studio_trial_telemetry_forces_residuals_and_log() -> None:
    import shutil

    from rapidwing.web.routers.runs import get_trial_log, get_trial_telemetry
    from rapidwing.web.state import RUNS_DIR

    tmp_case = RUNS_DIR / "_pytest_trial_tel" / "case"
    fdir = tmp_case / "postProcessing" / "forces" / "0"
    rdir = tmp_case / "postProcessing" / "residuals" / "0"
    fdir.mkdir(parents=True, exist_ok=True)
    rdir.mkdir(parents=True, exist_ok=True)
    try:
        # Write OpenFOAM v2606 10-column force.dat (flow -z, up +y -> drag=-z, df=-y)
        force_lines = [
            "# Force",
            "# Time total_x total_y total_z pressure_x pressure_y pressure_z viscous_x viscous_y viscous_z",
        ]
        for it in range(1, 21):
            force_lines.append(f"{it} 0.0 {-80.0 - it*0.5:.2f} {-30.0:.2f} 0.0 {-80.0:.2f} {-28.0:.2f} 0.0 0.0 -2.0")
        (fdir / "force.dat").write_text("\n".join(force_lines) + "\n", encoding="utf-8")

        res_lines = [
            "# Solver information",
            "# Time Ux_initial Uy_initial p_initial",
        ]
        for it in range(1, 21):
            res_lines.append(f"{it} {0.1 / it:.6f} {0.08 / it:.6f} {0.2 / it:.6f}")
        (rdir / "solverInfo.dat").write_text("\n".join(res_lines) + "\n", encoding="utf-8")

        (tmp_case / "log.simpleFoam").write_text("Time = 1\nTime = 20\nEnd\n", encoding="utf-8")
        (tmp_case / "case_config.json").write_text(
            '{"domain_faces": {"x_min": {"name": "symmetry", "type": "symmetry"}}}', encoding="utf-8"
        )

        tel = get_trial_telemetry(case_dir=str(tmp_case), source="local")
        assert tel["ok"] is True
        assert len(tel["forces"]["iterations"]) == 20
        assert len(tel["forces"]["downforce_N"]) == 20
        # Half model: the plotted force is the full wing's, like the recorded trial result.
        assert tel["forces"]["downforce_N"][-1] == pytest.approx(2 * 90.0)
        assert "Ux" in tel["residuals"]["series"]
        assert "log.simpleFoam" in tel["available_logs"]

        log_res = get_trial_log(case_dir=str(tmp_case), log_name="log.simpleFoam", source="local")
        assert "Time = 20" in log_res["content"]
    finally:
        root = RUNS_DIR / "_pytest_trial_tel"
        if root.exists():
            shutil.rmtree(root)


def test_studio_trial_telemetry_convergence_detail() -> None:
    """The inspector gets the monitor verdict, ±% variation, progress and both noise gates."""
    import json
    import shutil

    from rapidwing.web.routers.runs import get_trial_telemetry
    from rapidwing.web.state import RUNS_DIR

    root = RUNS_DIR / "_pytest_trial_conv"
    tmp_case = root / "case"
    fdir = tmp_case / "postProcessing" / "forces" / "0"
    fdir.mkdir(parents=True, exist_ok=True)
    try:
        lines = [
            "# Force",
            "# Time total_x total_y total_z pressure_x pressure_y pressure_z viscous_x viscous_y viscous_z",
        ]
        for it in range(1, 301):
            wobble = 0.4 * (1 if it % 2 else -1)
            lines.append(f"{it} 0.0 {-100.0 + wobble:.3f} {-40.0:.3f} 0.0 -100.0 -38.0 0.0 0.0 -2.0")
        (fdir / "force.dat").write_text("\n".join(lines) + "\n", encoding="utf-8")
        (tmp_case / "case_config.json").write_text(
            json.dumps({"solver": {"end_time": 1000}, "monitor": {"window": 200, "threshold": 0.5}}),
            encoding="utf-8",
        )
        (tmp_case / "monitor_status.json").write_text(
            json.dumps({"status": "converged", "iteration": 300, "downforce_pct": 0.4, "drag_pct": 0.0}),
            encoding="utf-8",
        )

        conv = get_trial_telemetry(case_dir=str(tmp_case), source="local")["convergence"]
        assert conv["status"] == "converged"
        assert conv["monitor"]["iteration"] == 300
        assert conv["iterations"] == 300
        assert conv["end_time"] == 1000.0
        assert conv["window"] == 200 and conv["threshold_pct"] == 0.5
        assert conv["downforce_variation_pct"] is not None and 0.0 < conv["downforce_variation_pct"] < 1.0
        assert conv["drag_variation_pct"] is not None
        for key in ("downforce_drift_pct", "drag_drift_pct", "downforce_std_pct", "drag_std_pct"):
            assert conv[key] is not None, key
        json.dumps(conv)  # must serialise for the remote path too
    finally:
        if root.exists():
            shutil.rmtree(root)


def test_studio_cfd_plan_preview_and_grid_study(tmp_path) -> None:
    import json

    from rapidwing.cad.stl_builder import export_wing_stls
    from rapidwing.cfd.rapidfoam_adapter import generate_grid_study_cases
    from rapidwing.geometry.wing import build_wing_geometry
    from rapidwing.schema import StudyConfig
    from rapidwing.web.routers.cfd import PlanPreviewRequest, cfd_plan_preview
    from rapidwing.web.state import STUDIES_DIR

    raw = json.loads((STUDIES_DIR / "rear_wing_3elem.json").read_text(encoding="utf-8"))
    raw["cfd"]["mesh_regions"] = {
        "flap2": {"surface_level": [4, 6], "edge_level": 6, "n_layers": 5},
    }
    raw["cfd"]["mesh_params"].update({
        "near_wake_level": 3,
        "far_wake_level": 2,
        "feature_cells": 4.0,
        "grading": "auto",
        "grading_ratio": 2.5,
    })
    raw["cfd"]["layers"]["y_plus_fit"] = True
    raw["cfd"]["solver"] = {"end_time": 1200, "purge_write": 1}
    raw["cfd"]["parallel"] = {"method": "hierarchical"}
    raw["cfd"]["field_outputs"] = {"field_min_max": False}

    plan = cfd_plan_preview(PlanPreviewRequest(study_config=raw))
    assert plan["valid"] is True
    assert plan["solver"]["end_time"] == 1200
    assert plan["solver"]["purge_write"] == 1
    assert plan["rapidfoam_config"]["parallel"]["method"] == "hierarchical"
    assert plan["rapidfoam_config"]["field_outputs"]["field_min_max"] is False
    near_wake = next(r for r in plan["mesh_params"]["refinement_regions"] if r["name"] == "nearWakeBox")
    far_wake = next(r for r in plan["mesh_params"]["refinement_regions"] if r["name"] == "farWakeBox")
    assert near_wake["level"] == 3
    assert far_wake["level"] == 2
    assert plan["mesh_params"]["base_cell_size"] == pytest.approx(0.0375)
    assert len(plan["mesh_params"]["refinement_regions"]) >= 2
    flap2 = next(p for p in plan["per_surface"] if p["name"] == "flap2")
    assert flap2["overridden"] is True
    assert flap2["surface_level"] == [4, 6]
    assert flap2["n_layers"] == 5

    # Generate 2-level Richardson grid study in tmp_path
    study = StudyConfig.from_dict(raw)
    design = study.build_design()
    geom = build_wing_geometry(design)
    stl_paths, _ = export_wing_stls(geom, tmp_path / "stl", verify=True)
    cases = generate_grid_study_cases(
        design,
        study.cfd,
        stl_paths,
        tmp_path / "grid",
        base_name="rw_test_grid",
        base_preset="fast",
        levels=(16, 24),
    )
    assert len(cases) == 2
    for c in cases:
        assert (tmp_path / "grid" / c["case_name"] / "system" / "blockMeshDict").is_file()


def test_grid_study_refines_every_cell_size_by_the_same_ratio(tmp_path) -> None:
    """Each mesh used to choose its own surface levels, and the finest passed the cell cap unrefined."""
    from rapidwing.cad.stl_builder import export_wing_stls
    from rapidwing.cfd.rapidfoam_adapter import generate_case, generate_grid_study_cases
    from rapidwing.geometry.wing import build_wing_geometry
    from rapidwing.schema import StudyConfig
    from rapidwing.web.state import STUDIES_DIR

    raw = json.loads((STUDIES_DIR / "rear_wing_3elem.json").read_text(encoding="utf-8"))
    raw["cfd"]["mesh_regions"] = {"flap2": {"n_layers": 5}}
    study = StudyConfig.from_dict(raw)
    design = study.build_design()
    stl_paths, _ = export_wing_stls(build_wing_geometry(design), tmp_path / "stl", verify=False)

    def _grid(name, cfd):
        cases = generate_grid_study_cases(design, cfd, stl_paths, tmp_path / name, base_name="g")
        return [json.loads((Path(c["case_dir"]) / "case_config.json").read_text(encoding="utf-8")) for c in cases]

    rungs = _grid("grid", study.cfd)
    normal_dir = generate_case(design, study.cfd, stl_paths, tmp_path / "normal", fidelity="fast")
    normal = json.loads((normal_dir / "case_config.json").read_text(encoding="utf-8"))

    def _levels(cfg):
        return {
            name: (part["surface_level"], part["edge_level"])
            for name, part in cfg["mesh_params"]["surface_levels"].items()
        }

    # The coarsest mesh is a normal fast run, and the others keep its levels.
    assert rungs[0]["mesh_params"]["base_cell_size"] == normal["mesh_params"]["base_cell_size"]
    assert [_levels(r) for r in rungs] == [_levels(normal)] * 3
    assert all(r["mesh_params"]["layer_overrides"] == {"flap2": 5} for r in rungs)

    def _headroom(cfg):
        blocks = cfg["mesh_params"]["block_cells"]
        return cfg["mesh_params"]["maxGlobalCells"] / (blocks[0] * blocks[1] * blocks[2])

    assert rungs[0]["mesh_params"]["maxGlobalCells"] == normal["mesh_params"]["maxGlobalCells"]
    assert [_headroom(r) for r in rungs] == pytest.approx([_headroom(normal)] * 3, rel=0.05)
    assert [r["slurm"]["mem_per_cpu"] for r in rungs] == ["2G", "4G", "8G"]
    assert [r["slurm"]["time"] for r in rungs] == [normal["slurm"]["time"], "1-01:00:00", "2-07:00:00"]

    # A time limit set in the study is kept.
    raw["cfd"]["slurm"]["time"] = "12:00:00"
    assert {r["slurm"]["time"] for r in _grid("timed", StudyConfig.from_dict(raw).cfd)} == {"12:00:00"}


def test_cluster_root_stays_posix_on_windows(tmp_path, monkeypatch) -> None:
    """A backslash cluster root made every remote ``cd`` fail, hiding all HPC studies."""
    import json

    from rapidwing.web import state as state_mod
    from rapidwing.web.state import normalize_remote_path

    posix = "/work/home/u/Rapidamente/cfd/RapidWing"
    assert normalize_remote_path(posix.replace("/", chr(92))) == posix
    assert normalize_remote_path(f" {posix}/ ") == posix
    assert normalize_remote_path("") == ""

    # An already-saved bad config is repaired on load.
    cfg_file = tmp_path / ".rapidwing_cluster.json"
    cfg_file.write_text(json.dumps({"host": "h", "remote_rapidwing_root": posix.replace("/", "\\")}))
    monkeypatch.setattr(state_mod, "CLUSTER_CONFIG_FILE", cfg_file)
    assert state_mod.studio_state.load_saved_cluster_config()["remote_rapidwing_root"] == posix

    # The RapidFOAM fallback derives the sibling path in POSIX form.
    import rapidfoam.web.state as rf_state

    cfg_file.unlink()
    monkeypatch.setattr(
        rf_state, "get_saved_cluster_config",
        lambda: {"host": "h", "remote_repo_path": "/work/home/u/Rapidamente/cfd/RapidFOAM"},
    )
    assert state_mod.studio_state.load_saved_cluster_config()["remote_rapidwing_root"] == posix


class _FakeSSH:
    """Records what the connect route passes to the SSH client."""

    host = "h"
    port = 22
    username = "u"
    is_connected = True

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def connect(self, **kwargs):
        self.calls.append(kwargs)
        return {"ok": True}

    def run_command(self, cmd, timeout=None):
        return 0, "", ""

    def ensure_connected(self):
        return False


def _isolate_cluster_config(tmp_path, monkeypatch, rapidfoam_cfg=None):
    import rapidfoam.web.state as rf_state

    from rapidwing.web import state as state_mod

    cfg_file = tmp_path / ".rapidwing_cluster.json"
    monkeypatch.setattr(state_mod, "CLUSTER_CONFIG_FILE", cfg_file)
    monkeypatch.setattr(rf_state, "get_saved_cluster_config", lambda: dict(rapidfoam_cfg or {}))
    return state_mod.studio_state, cfg_file


def test_saved_cluster_password_round_trip(tmp_path, monkeypatch) -> None:
    from rapidwing.web.credentials import dpapi_available

    st, cfg_file = _isolate_cluster_config(tmp_path, monkeypatch)
    secret = "unit-test-value-42"
    st.save_cluster_config(
        host="h", port=22, username="u", remote_rapidwing_root="/r", password=secret, save_password=True
    )
    if dpapi_available():
        assert secret not in cfg_file.read_text(encoding="utf-8")  # encrypted at rest on Windows
    assert st.saved_cluster_password("h", "u") == secret
    assert st.saved_cluster_password("h", "someone-else") is None

    public = st.load_saved_cluster_config()
    assert public["has_saved_password"] is True and public["save_password"] is True
    assert "password" not in public and "password_dpapi" not in public

    # Unticking "remember" and connecting again forgets it.
    st.save_cluster_config(
        host="h", port=22, username="u", remote_rapidwing_root="/r", password=secret, save_password=False
    )
    assert st.saved_cluster_password("h", "u") is None
    assert st.load_saved_cluster_config()["has_saved_password"] is False


def test_connect_uses_saved_password_and_never_returns_it(tmp_path, monkeypatch) -> None:
    from rapidwing.web.routers import cluster as cluster_router

    st, _ = _isolate_cluster_config(tmp_path, monkeypatch)
    fake = _FakeSSH()
    monkeypatch.setattr(st, "get_ssh_client", lambda: fake)
    req = cluster_router.ClusterConnectRequest
    cluster_router.connect_cluster(req(host="h", username="u", password="typed-once", remote_rapidwing_root="/r"))
    assert fake.calls[-1]["password"] == "typed-once"

    # Next time the field is blank: the saved password is used.
    cluster_router.connect_cluster(req(host="h", username="u", password=None, remote_rapidwing_root="/r"))
    assert fake.calls[-1]["password"] == "typed-once"
    assert "typed-once" not in str(cluster_router.get_saved_config())


def test_rapidfoam_saved_password_is_reused_but_not_exposed(tmp_path, monkeypatch) -> None:
    st, _ = _isolate_cluster_config(
        tmp_path, monkeypatch,
        rapidfoam_cfg={"host": "h", "username": "u", "password": "rf-test-value", "remote_repo_path": "/x/RapidFOAM"},
    )
    public = st.load_saved_cluster_config()
    assert public["has_saved_password"] is True
    assert "rf-test-value" not in str(public)
    assert st.saved_cluster_password("h", "u") == "rf-test-value"


class _RecordingSSH(_FakeSSH):
    """Records remote commands; answers the sampler check like a cluster with the image set up."""

    def __init__(self, reply: str = "") -> None:
        super().__init__()
        self.commands: list[str] = []
        self.texts: dict[str, str] = {}
        self.files: dict[str, bytes] = {}
        self.reply = reply

    def ensure_remote_dir(self, path):
        pass

    def upload_text(self, text, path):
        self.texts[path] = text

    def upload_file(self, local, remote):
        self.files[remote] = Path(local).read_bytes()

    def run_command(self, cmd, timeout=None):
        self.commands.append(cmd)
        if cmd.startswith("test -d "):
            return 1, "", ""  # this version of the code is not on the cluster yet
        return 0, self.reply or "12345\n", ""


def _connected_cluster(monkeypatch, ssh):
    from rapidwing.web import remote_code
    from rapidwing.web import state as state_mod

    monkeypatch.setattr(remote_code, "_synced", {})
    st = state_mod.studio_state
    monkeypatch.setattr(type(st), "ssh_connected", property(lambda self: True))
    monkeypatch.setattr(st, "get_ssh_client", lambda: ssh)
    monkeypatch.setattr(st, "remote_rapidwing_root", "/work/home/u/RapidWing")
    return st


def test_detached_launch_keeps_the_chosen_sampler(monkeypatch) -> None:
    # Regression: the Studio used to replace qlognehvi with optuna for HPC launches.
    from rapidwing.web.routers.runs import StartOptimizeRequest, start_optimize

    assert StartOptimizeRequest().sampler == "auto"
    ssh = _RecordingSSH()
    _connected_cluster(monkeypatch, ssh)
    start_optimize(StartOptimizeRequest(sampler="qlognehvi", out_name="t_sampler", verify=False, multipoint=False))
    launch = ssh.commands[-1]
    assert "'--sampler', 'qlognehvi'" in launch
    assert "optuna" not in launch


def test_sampler_check_reports_what_the_cluster_will_use(monkeypatch) -> None:
    import json

    from rapidwing.web.routers.runs import check_sampler

    reply = {"requested": "auto", "proposer": "qlognehvi@container", "label": "BoTorch qLogNEHVI (image)",
             "best": True, "botorch_native": False, "optuna": True, "container": "/work/c/rw-env", "hint": None}
    ssh = _RecordingSSH(reply="some module noise\n" + json.dumps(reply) + "\n")
    _connected_cluster(monkeypatch, ssh)
    out = check_sampler(mode="remote_detached", sampler="auto")
    assert out["where"] == "the cluster" and out["best"] is True
    assert "describe_sampler('auto'" in ssh.commands[-1]

    local = check_sampler(mode="local_run", sampler="scipy")
    assert local["where"] == "this computer" and local["proposer"] == "scipy_hvi"

    with pytest.raises(Exception, match="Unknown sampler"):
        check_sampler(mode="local_run", sampler="nsga2")


def test_remote_sweep_script_is_valid_python_and_asks_the_queue(monkeypatch) -> None:
    # The sweep view runs this script on the cluster; a syntax slip there only shows up remotely.
    import ast

    from rapidwing.web.routers.runs import _load_remote_run

    ssh = _RecordingSSH(reply="[]\n")
    _connected_cluster(monkeypatch, ssh)
    _load_remote_run("pos_test_trial6", "sweep")
    script = ssh.commands[-1].split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]
    ast.parse(script)
    assert "active_slurm_jobs()" in script and "sweep_trial_state(" in script


def test_single_case_and_grid_study_are_generated_on_the_cluster(tmp_path, monkeypatch) -> None:
    from types import SimpleNamespace

    from rapidwing.cfd import launch
    from rapidwing.web.routers import cfd

    monkeypatch.setattr(cfd, "RUNS_DIR", tmp_path / "local")
    ssh = _RecordingSSH(reply='RapidFOAM output\n[{"job_id": "4711", "case_dir": "/x/case"}]\n')
    _connected_cluster(monkeypatch, ssh)
    root = "/work/home/u/RapidWing/runs"
    wing = {"params": {"flap2.aoa_deg": 50.0}, "airfoil_overrides": {"flap1": "s1223"}, "attitude": "drs_open"}

    single = cfd.cfd_run_single(cfd.SingleCaseRunRequest(out_name="one", submit_hpc=True, **wing))
    assert single["job_id"] == "4711"
    assert "/.code/" in ssh.commands[-1]
    assert ssh.commands[-1].endswith(f"python -m rapidwing.cfd.launch {root}/one/launch.json")
    cfd.cfd_grid_study(cfd.GridStudyRequest(
        out_name="g", base_preset="fast", levels=[16, 24], submit_hpc=True, attitude="nominal"
    ))
    assert not (tmp_path / "local").exists()  # nothing is generated here

    # The cluster's half, on the specs the Studio sent: same wing, cases built and submitted there.
    def _run(name):
        spec = json.loads(ssh.texts[f"{root}/{name}/launch.json"])
        submitted = []
        runner = SimpleNamespace(submit=lambda d: submitted.append(d) or SimpleNamespace(job_id=str(len(submitted))))
        spec["out_dir"] = str(tmp_path / name)
        cases = launch.launch(spec, runner)
        assert [c["case_dir"] for c in cases] == submitted
        assert all((Path(d) / "run.sh").is_file() for d in submitted)
        return spec, cases

    spec, cases = _run("one")
    assert len(cases) == 1 and spec["design"]["attitude"] == "drs_open"
    assert [c["job_id"] for c in _run("g")[1]] == ["1", "2"]
    with pytest.raises(RuntimeError, match="different wing"):
        launch.launch({**spec, "design_hash": "0"})


def test_studio_reports_bad_parameters_and_impossible_geometry_as_400() -> None:
    from fastapi import HTTPException

    from rapidwing.web.routers.cfd import PlanPreviewRequest, cfd_plan_preview
    from rapidwing.web.routers.designer import DesignPreviewRequest, download_design_zip, preview_design

    typo = {"flap2.aoa": 50.0}
    assert "flap2.aoa" in preview_design(DesignPreviewRequest(params=typo))["error"]
    for params in (typo, {"flap1.slot_gap": -0.01}):
        for call in (
            lambda p: download_design_zip(DesignPreviewRequest(params=p)),
            lambda p: cfd_plan_preview(PlanPreviewRequest(params=p)),
        ):
            with pytest.raises(HTTPException) as err:
                call(params)
            assert err.value.status_code == 400


def test_airfoil_override_reaches_a_multi_station_wing() -> None:
    from rapidwing.web.routers.designer import DesignPreviewRequest, preview_design

    req = {"study_file": "front_wing_ground.json"}
    base = preview_design(DesignPreviewRequest(**req))["elements"][0]["contour_zy"]
    changed = preview_design(DesignPreviewRequest(**req, airfoil_overrides={"mainplane": "e423"}))
    assert changed["elements"][0]["contour_zy"] != base


def test_second_optimizer_on_the_same_run_folder_is_refused(monkeypatch) -> None:
    from fastapi import HTTPException

    from rapidwing.web import state as state_mod
    from rapidwing.web.routers.runs import RUNS_DIR, StartOptimizeRequest, start_optimize

    st = state_mod.studio_state
    monkeypatch.setattr(st, "jobs", {})
    st.register_job(kind="optimize", study_name="s", out_dir=str(RUNS_DIR / "busy"))
    with pytest.raises(HTTPException) as err:
        start_optimize(StartOptimizeRequest(mode="local_run", out_name="busy"))
    assert err.value.status_code == 409


def _http(method: str, path: str, **headers: str) -> tuple[int, dict[str, str], bytes]:
    """Send one request through the assembled ASGI app (no HTTP client package needed)."""
    import asyncio

    from rapidwing.web.app import create_app

    sent: list[dict] = []

    incoming = [{"type": "http.request", "body": b"", "more_body": False}]

    async def _receive() -> dict:
        if not incoming:
            await asyncio.Event().wait()  # the client stays connected until the reply is complete
        return incoming.pop(0)

    async def _send(message: dict) -> None:
        sent.append(message)

    raw = {"host": "127.0.0.1:8001", **{k.replace("_", "-"): v for k, v in headers.items()}}
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "scheme": "http",
        "path": path, "raw_path": path.encode(), "query_string": b"", "root_path": "",
        "headers": [(k.encode(), v.encode()) for k, v in raw.items()],
        "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 8001),
    }
    asyncio.run(create_app()(scope, _receive, _send))
    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return start["status"], {k.decode().lower(): v.decode() for k, v in start["headers"]}, body


def test_studio_refuses_requests_from_other_websites() -> None:
    target = ("DELETE", "/api/runs/local/_pytest_no_such_run")
    assert _http(*target, host="evil.example:8001")[0] == 403  # DNS rebinding
    assert _http("GET", "/api/runs/jobs", host="evil.example")[0] == 403
    assert _http(*target, origin="https://evil.example")[0] == 403
    assert _http(*target, sec_fetch_site="cross-site")[0] == 403

    # The Studio's own page gets through to the router (which knows no such run).
    assert _http(*target, origin="http://127.0.0.1:8001", sec_fetch_site="same-origin")[0] == 404
    status, headers, _ = _http("GET", "/api/runs/jobs", host="localhost:8001")
    assert (status, headers["x-content-type-options"], headers["referrer-policy"]) == (200, "nosniff", "no-referrer")


def test_viewer_libraries_are_served_locally() -> None:
    _, headers, html = _http("GET", "/")
    assert headers["cache-control"] == "no-cache"
    assert b'<script src="http' not in html
    for name in ("three.min.js", "OrbitControls.js", "STLLoader.js", "chart.umd.min.js"):
        assert f'src="vendor/{name}"'.encode() in html
        status, _, body = _http("GET", f"/vendor/{name}")
        assert status == 200 and len(body) > 1000, name


def test_remote_paths_stay_inside_the_rapidwing_folder(monkeypatch) -> None:
    from fastapi import HTTPException

    from rapidwing.web.routers.cluster import tail_remote_log
    from rapidwing.web.routers.runs import PullRemoteRunRequest, get_run_detail, pull_remote_run_to_local

    ssh = _RecordingSSH(reply="line\n")
    _connected_cluster(monkeypatch, ssh)
    for call in (
        lambda: tail_remote_log("runs/../../secret"),
        lambda: tail_remote_log("/work/home/u/RapidWing/../other/log"),
        lambda: get_run_detail("../other", source="remote"),
        lambda: pull_remote_run_to_local(PullRemoteRunRequest(name="../other")),
    ):
        with pytest.raises(HTTPException) as err:
            call()
        assert err.value.status_code == 400
    assert ssh.commands == []
    assert tail_remote_log("runs/a/optimizer.log")["path"] == "/work/home/u/RapidWing/runs/a/optimizer.log"


def test_studio_frontend_static_contract() -> None:
    """No build step checks the front end, so catch the breaks that only show up in a browser."""
    import re
    from pathlib import Path

    import rapidwing.web.app as web_app

    static = Path(web_app.__file__).parent / "static"
    html = (static / "index.html").read_text(encoding="utf-8")
    scripts = re.findall(r'<script src="([^"]+)"', html)
    own = [src.split("?")[0].rsplit("/", 1)[-1] for src in scripts if "vendor/" not in src]
    # Shared helpers first, the entry point last, and nothing fetched from the internet.
    assert own[0] == "ui.js" and own[-1] == "app.js"
    assert not re.findall(r'(?:src|href)="(?:https?:)?//[^"]+\.(?:js|css)', html)
    assert {p.name for p in (static / "js").glob("*.js")} == set(own)

    js = {p.name: p.read_text(encoding="utf-8") for p in (static / "js").glob("*.js")}
    everything = html + "".join(js.values())
    known_ids = set(re.findall(r'\bid="([\w-]+)"', everything)) | set(re.findall(r"\.id = '([\w-]+)'", everything))
    for name, text in js.items():
        missing = set(re.findall(r"getElementById\('([\w-]+)'\)", text)) - known_ids
        assert not missing, f"{name} looks up ids that no page or template defines: {sorted(missing)}"
        native = re.findall(r"window\.(?:confirm|prompt|alert)\(|(?<![\w.])(?:confirm|prompt|alert)\(", text)
        assert not native, f"{name} uses a native browser dialog; use showConfirmDialog/showPromptDialog"


class _MemberSSH(_RecordingSSH):
    """A shared account: 11 runs in ana's folder, 12 in bo's, 13 in the RapidWing install."""

    queue = "11|/team/ana/RapidWing/runs/a/case\n12|/team/bo/cases/x\n13|/team/software/RapidWing/runs/old/case\n"

    def connect(self, **kwargs):
        self.calls.append(kwargs)
        return {"remote_base_path": kwargs.get("remote_base_path"), "existing_members": ["ana", "bo"]}

    def run_command(self, cmd, timeout=None):
        self.commands.append(cmd)
        if cmd.startswith("squeue"):
            return 0, self.queue, ""
        return 0, "Submitted batch job 12345\n", ""

    def get_slurm_queue(self):
        return [{"job_id": i, "name": "case"} for i in ("11", "12", "13", "14")]


def _connect_member(tmp_path, monkeypatch, member="Ana", **extra):
    from rapidwing.web.routers import cluster

    st, cfg_file = _isolate_cluster_config(tmp_path, monkeypatch)
    ssh = _MemberSSH()
    _connected_cluster(monkeypatch, ssh)
    for name, value in (("remote_base_path", ""), ("member_name", ""), ("existing_members", [])):
        monkeypatch.setattr(st, name, value)  # restored after the test
    cluster.connect_cluster(cluster.ClusterConnectRequest(
        host="h", username="team", password="pw", remote_rapidwing_root="/team/software/RapidWing",
        remote_base_path="/team/", member_name=member, **extra,
    ))
    return st, ssh, cfg_file


def _run_threads_inline(monkeypatch) -> None:
    from types import SimpleNamespace

    from rapidwing.web.routers import runs

    monkeypatch.setattr(
        runs, "threading", SimpleNamespace(Thread=lambda target, daemon: SimpleNamespace(start=target))
    )


def test_cluster_sweep_is_generated_on_the_cluster(tmp_path, monkeypatch) -> None:
    from rapidwing.web.routers import runs

    ssh = _MemberSSH()
    _connected_cluster(monkeypatch, ssh)
    monkeypatch.setattr(runs, "RUNS_DIR", tmp_path)
    _run_threads_inline(monkeypatch)
    answers = {"sweep.exit": "0\n", "sweep_manifest.json": '[{"job_id": "1"}, {"valid": false}]'}
    run = ssh.run_command

    def _answer(cmd, timeout=None):
        for name, text in answers.items():
            if cmd.startswith("cat ") and cmd.endswith(name):
                return 0, text, ""
        return run(cmd, timeout)

    monkeypatch.setattr(ssh, "run_command", _answer)
    req = runs.StartSweepRequest(
        study_file="rear_wing_3elem.json", param="flap2.aoa_deg", values=[-5.0, 54.0], out_name="s",
        base_params={"flap1.aoa_deg": 30.0}, target="remote_hpc",
    )
    job = runs.start_sweep(req)["job"]
    assert job["status"] == "completed" and "Submitted 1 of 2" in job["message"]
    launch = ssh.commands[-1]
    assert "/.code/" in launch and "'--run', 'slurm'" in launch
    assert "'--values=-5.0,54.0'" in launch and "'--set=flap1.aoa_deg=30.0'" in launch
    assert "/work/home/u/RapidWing/runs/s/study_launched.json" in ssh.texts
    assert not list(tmp_path.iterdir())  # nothing is generated here

    answers["sweep.exit"] = "1\n"
    assert runs.start_sweep(req)["job"]["status"] == "failed"


def test_cluster_python_runs_this_computers_code(tmp_path, monkeypatch) -> None:
    import os
    import subprocess
    import sys
    import tarfile

    from rapidwing.optimize.store import detect_repo_shas
    from rapidwing.web import remote_code

    ssh = _RecordingSSH()
    _connected_cluster(monkeypatch, ssh)
    code = remote_code.ensure_remote_code(ssh, "/team/ana/RapidWing")
    assert code.startswith("/team/ana/RapidWing/.code/") and len(ssh.files) == 1
    n_commands = len(ssh.commands)
    assert remote_code.ensure_remote_code(ssh, "/team/ana/RapidWing") == code
    assert len(ssh.commands) == n_commands  # one upload per version
    assert ssh.commands[-1].endswith(f"ln -sfn {code.rsplit('/', 1)[-1]} /team/ana/RapidWing/.code/current")

    # The copy works on its own: right modules, airfoils and commits, with neither git nor web packages.
    with tarfile.open(fileobj=io.BytesIO(next(iter(ssh.files.values())))) as tar:
        tar.extractall(tmp_path, filter="data")
    assert not (tmp_path / "RapidWing/src/rapidwing/web").exists()
    assert not (tmp_path / "RapidFOAM/src/rapidfoam/web/app.py").exists()
    script = (
        "import json, rapidwing, rapidfoam\n"
        "import rapidwing.cli, rapidwing.optimize.container_worker, rapidfoam.postproc.residuals\n"
        "from rapidwing.geometry.airfoil import list_airfoils\n"
        "from pathlib import Path; from rapidwing.cfd.cluster_resources import node_speeds; node_speeds(Path('.'))\n"
        "from rapidwing.optimize.store import detect_repo_shas\n"
        "print(json.dumps([rapidwing.__file__, rapidfoam.__file__, detect_repo_shas(), len(list_airfoils())]))\n"
    )
    path = os.pathsep.join(str(tmp_path / p) for p in ("RapidWing/src", "RapidFOAM/src"))
    env = {**os.environ, "PYTHONPATH": path}
    proc = subprocess.run([sys.executable, "-c", script], env=env, cwd=tmp_path, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    rw_file, rf_file, shas, n_airfoils = json.loads(proc.stdout.splitlines()[-1])
    assert Path(rw_file).is_relative_to(tmp_path) and Path(rf_file).is_relative_to(tmp_path)
    assert tuple(shas) == detect_repo_shas() and n_airfoils > 0


def test_each_member_gets_their_own_cluster_folder(tmp_path, monkeypatch) -> None:
    from types import SimpleNamespace

    from rapidwing.web.routers import cluster
    from rapidwing.web.routers.runs import StartOptimizeRequest, StartSweepRequest, start_optimize, start_sweep

    st, ssh, _ = _connect_member(tmp_path, monkeypatch)
    assert st.remote_workspace == "/team/ana/RapidWing"
    assert "mkdir -p /team/ana/RapidWing/runs" in ssh.commands[-1]

    # Runs and code go to the member's folder; only the Python environment is shared.
    start_optimize(StartOptimizeRequest(out_name="t", verify=False, multipoint=False))
    assert "/team/ana/RapidWing/runs/t" in ssh.commands[-1] and "/team/software/RapidWing" in ssh.commands[-1]
    assert "env['PYTHONPATH'] = '/team/ana/RapidWing/.code/" in ssh.commands[-1]
    monkeypatch.setattr("rapidwing.web.routers.runs.threading.Thread", lambda **kw: SimpleNamespace(start=lambda: None))
    start_sweep(StartSweepRequest(
        study_file="rear_wing_3elem.json", param="flap2.aoa_deg", values=[50.0], out_name="s", target="remote_hpc",
    ))
    assert "'--out', '/team/ana/RapidWing/runs/s'" in ssh.commands[-1]
    cluster.tail_remote_log("/team/ana/RapidWing/runs/t/optimizer.log")
    with pytest.raises(Exception, match="outside"):
        cluster.tail_remote_log("/team/ana/RapidWing/../../bo/secret")

    cluster.switch_member(cluster.SwitchMemberRequest(member_name="bo"))
    assert st.remote_workspace == "/team/bo/RapidWing"
    assert st.load_saved_cluster_config()["member_name"] == "bo"
    assert st.saved_cluster_password("h", "team") == "pw"  # switching keeps the saved login
    # Blank goes back to the shared folder, where runs from before members existed are.
    cluster.switch_member(cluster.SwitchMemberRequest(member_name=""))
    assert st.remote_workspace == "/team/software/RapidWing"
    for bad in ("software", "../"):
        with pytest.raises(Exception, match="member name"):
            cluster.switch_member(cluster.SwitchMemberRequest(member_name=bad))


def test_members_cannot_cancel_each_others_jobs(tmp_path, monkeypatch) -> None:
    from fastapi import HTTPException

    from rapidwing.web.routers import cluster

    _, ssh, _ = _connect_member(tmp_path, monkeypatch)
    jobs = {j["job_id"]: (j["member"], j["mine"]) for j in cluster.get_slurm_queue()["jobs"]}
    assert jobs == {"11": ("ana", True), "12": ("bo", False), "13": ("", False), "14": (None, False)}

    cluster.cancel_slurm_job(cluster.CancelJobRequest(job_id="11"))
    assert ssh.commands[-1] == "scancel 11"
    for job_id, status in (("12", 403), ("13", 403), ("14", 404)):
        with pytest.raises(HTTPException) as err:
            cluster.cancel_slurm_job(cluster.CancelJobRequest(job_id=job_id))
        assert err.value.status_code == status
    assert sum(c.startswith("scancel") for c in ssh.commands) == 1


_OVERVIEW = """@@RUNNING
11 cu_hpc cpu=32,mem=64G,node=1,billing=32
@@PENDING
JobId=12 QOS=cu_hpc Reason=Priority Partition=cpu NumCPUs=16 TRES=cpu=16,mem=32G,node=1
@@QOS
cu_hpc|cpu=192,mem=512G|14-00:00:00
@@PART
big
busy
@@NODES
NodeName=big CPUAlloc=8 CPUTot=88 RealMemory=300000 AllocMem=1000 State=MIXED
NodeName=busy CPUAlloc=88 CPUTot=88 RealMemory=300000 AllocMem=290000 State=ALLOCATED
"""


def test_cluster_resources_for_the_open_study(tmp_path, monkeypatch) -> None:
    from fastapi import HTTPException

    from rapidwing.web.routers import cluster

    st, ssh, _ = _connect_member(tmp_path, monkeypatch)
    monkeypatch.setattr(ssh, "username", "team", raising=False)
    monkeypatch.setattr(ssh, "run_command", lambda cmd, timeout=None: (0, _OVERVIEW, ""))
    study = json.loads(Path("studies/rear_wing_3elem.json").read_text(encoding="utf-8"))
    study["cfd"].update(n_procs=16)
    study["cfd"].setdefault("slurm", {}).update(qos="cu_hpc", partition="cpu", mem_per_cpu="2G")
    data = cluster.get_cluster_resources(cluster.DesignPreviewRequest(study_config=study))
    # The request is what a generated case's run.sh asks for, so it follows the study.
    assert (data["request"]["cores"], data["request"]["mem_mb"]) == (16, 32768.0)
    assert data["study_name"] == study["study_name"] and data["request"]["fits_on"] == ["big"]
    assert data["jobs"]["11"]["cpus"] == 32 and "ahead" in data["jobs"]["12"]["reason"]
    assert data["usage"]["max_cpus"] == 192

    study["cfd"]["slurm"]["qos"] = "x; rm -rf ~"  # never reaches the remote shell
    with pytest.raises(HTTPException, match="qos"):
        cluster.get_cluster_resources(cluster.DesignPreviewRequest(study_config=study))
    monkeypatch.setattr(type(st), "ssh_connected", property(lambda self: False))
    assert cluster.get_cluster_resources(cluster.DesignPreviewRequest()) == {"connected": False}


def test_node_speeds_cover_every_run_layout(tmp_path) -> None:
    from rapidwing.cfd.cluster_resources import node_speeds

    def _case(path, host, sec_per_iter):
        path.mkdir(parents=True)
        (path / "log.checkMesh").write_text("    cells:            1000000\n", encoding="utf-8")
        steps = "".join(f"Time = {i}\n\nExecutionTime = {i * sec_per_iter} s\n" for i in range(1, 101))
        (path / "log.simpleFoam").write_text(f'Host   : "{host}"\nnProcs : 10\n{steps}', encoding="utf-8")

    _case(tmp_path / "single/case", "fast", 1.0)
    _case(tmp_path / "grid/grid_20", "fast", 1.0)
    _case(tmp_path / "sweep/p1/case", "fast", 1.0)
    for i in range(3):
        _case(tmp_path / f"study/trials/t{i}/case", "slow", 2.0)
    _case(tmp_path / "other/case", "rare", 1.0)
    speeds = node_speeds(tmp_path)
    assert {k: (v["runs"], v["relative"]) for k, v in speeds.items()} == {"fast": (3, 1.0), "slow": (3, 2.0)}
    assert node_speeds(tmp_path / "missing") == {}


def test_node_speeds_come_from_the_members_cluster_runs(tmp_path, monkeypatch) -> None:
    from rapidwing.web.routers import cluster

    st, ssh, _ = _connect_member(tmp_path, monkeypatch)
    run = ssh.run_command

    def _answer(cmd, timeout=None):
        reply = run(cmd, timeout)
        return (0, '{"big": {"runs": 3}}\n', "") if "node_speeds" in cmd else reply

    monkeypatch.setattr(ssh, "run_command", _answer)
    assert cluster.get_node_speeds() == {"connected": True, "speeds": {"big": {"runs": 3}}}
    assert "Path('/team/ana/RapidWing/runs')" in ssh.commands[-1]
    monkeypatch.setattr(type(st), "ssh_connected", property(lambda self: False))
    assert cluster.get_node_speeds() == {"connected": False, "speeds": {}}


def test_auto_connect_only_when_ticked(tmp_path, monkeypatch) -> None:
    from rapidwing.web.routers import cluster

    st, ssh, _ = _connect_member(tmp_path, monkeypatch, auto_connect=False)
    monkeypatch.setattr(type(st), "ssh_connected", property(lambda self: False))
    assert cluster.auto_connect_cluster() == {"connected": False, "attempted": False}
    assert len(ssh.calls) == 1

    st, ssh, _ = _connect_member(tmp_path, monkeypatch, auto_connect=True)
    monkeypatch.setattr(type(st), "ssh_connected", property(lambda self: False))
    assert cluster.auto_connect_cluster()["connected"] is True
    assert ssh.calls[-1]["password"] == "pw" and ssh.calls[-1]["member_name"] == "ana"

    def _offline(**kwargs):
        raise OSError("no route")

    monkeypatch.setattr(ssh, "connect", _offline)
    assert cluster.auto_connect_cluster() == {"connected": False, "attempted": True, "reason": "no route"}


def test_auto_connect_needs_a_finished_login(tmp_path, monkeypatch) -> None:
    from rapidwing.web.routers import cluster

    st, ssh, _ = _connect_member(tmp_path, monkeypatch)
    cfg = st.load_saved_cluster_config()
    assert cfg["ready"] is True and "password" not in cfg
    assert cluster.connect_cluster(cluster.ClusterConnectRequest(**cfg))["member_name"] == "ana"
    assert ssh.calls[-1]["password"] == "pw"

    # A login saved before names existed must show the dialog, so runs don't change folder unnoticed.
    own = st._read_own_cluster_file()
    st._write_cluster_file({k: v for k, v in own.items() if k != "member_name"})
    assert st.load_saved_cluster_config()["ready"] is False
    # So must a login without a saved password.
    _connect_member(tmp_path, monkeypatch, save_password=False)
    assert st.load_saved_cluster_config()["ready"] is False


def test_connect_reports_a_missing_rapidwing_install(tmp_path, monkeypatch) -> None:
    from rapidwing.web.routers import cluster

    st, ssh, _ = _connect_member(tmp_path, monkeypatch)
    req = cluster.ClusterConnectRequest(**st.load_saved_cluster_config())
    assert cluster.connect_cluster(req)["install_ok"] is True
    assert "test -f /team/software/RapidWing/.venv/bin/activate" in ssh.commands
    monkeypatch.setattr(ssh, "run_command", lambda cmd, timeout=None: (int(cmd.startswith("test ")), "", ""))
    res = cluster.connect_cluster(req)
    assert res["connected"] is True and res["install_ok"] is False


def test_key_login_and_passwordless_setup(tmp_path, monkeypatch) -> None:
    from rapidwing.web.routers import cluster

    st, ssh, _ = _connect_member(tmp_path, monkeypatch, auto_connect=True, profile_name="Team")
    key = str(tmp_path / "id")
    monkeypatch.setattr(
        ssh, "setup_passwordless_key", lambda member: {"key_path": key, "display_path": "~/.ssh/id"}, raising=False
    )
    assert cluster.setup_key() == {"key_path": key, "display_path": "~/.ssh/id"}
    cfg = st.load_saved_cluster_config()
    assert (cfg["key_path"], cfg["ready"], cfg["auto_connect"], cfg["profile_name"]) == (key, True, True, "Team")
    assert cfg["has_saved_password"] is False
    assert not {"password", "password_dpapi"} & set(st._read_own_cluster_file())

    # An uploaded key is used for this login only, and a key login never sends the saved password.
    _, ssh, cfg_file = _connect_member(tmp_path, monkeypatch)
    cluster.connect_cluster(cluster.ClusterConnectRequest(
        host="h", username="team", key_data="KEYDATA", passphrase="secret-phrase", save_password=False,
    ))
    call = ssh.calls[-1]
    assert (call["password"], call["key_data"], call["passphrase"]) == (None, "KEYDATA", "secret-phrase")
    saved = cfg_file.read_text(encoding="utf-8")
    assert "KEYDATA" not in saved and "secret-phrase" not in saved


def test_rapidfoam_key_is_offered_for_the_same_login(tmp_path, monkeypatch) -> None:
    key = tmp_path / "rapidfoam_ed25519"
    key.write_text("x", encoding="utf-8")
    st, _ = _isolate_cluster_config(
        tmp_path, monkeypatch, rapidfoam_cfg={"host": "h", "username": "u", "key_path": str(key)}
    )
    login = {"host": "h", "port": 22, "remote_rapidwing_root": "/r"}
    st.save_cluster_config(**login, username="u")
    cfg = st.load_saved_cluster_config()
    assert cfg["key_path"] == str(key) and cfg["ready"] is False  # offered, not used without a click
    st.save_cluster_config(**login, username="u", password="pw", save_password=True)
    assert st.load_saved_cluster_config()["key_path"] == ""  # a saved password wins
    st.save_cluster_config(**login, username="someone-else")
    assert st.load_saved_cluster_config()["key_path"] == ""
    st.save_cluster_config(**login, username="u")
    key.unlink()
    assert st.load_saved_cluster_config()["key_path"] == ""


def test_importing_a_cluster_profile(tmp_path, monkeypatch) -> None:
    from rapidwing.web.routers import cluster

    st, _, _ = _connect_member(tmp_path, monkeypatch)
    profile = {"host": "h", "username": "", "remote_base_path": "/new", "profile_name": "Team"}
    cluster.save_profile_defaults(cluster.ClusterProfileRequest(**profile))
    cfg = st.load_saved_cluster_config()
    assert (cfg["username"], cfg["remote_base_path"], cfg["profile_name"]) == ("team", "/new", "Team")
    assert cfg["has_saved_password"] is True
    # A profile for another cluster must not take the saved password along.
    cluster.save_profile_defaults(cluster.ClusterProfileRequest(**{**profile, "host": "elsewhere"}))
    cfg = st.load_saved_cluster_config()
    assert cfg["host"] == "elsewhere" and cfg["has_saved_password"] is False and cfg["ready"] is False


def test_member_defaults_come_from_rapidfoam(tmp_path, monkeypatch) -> None:
    st, _ = _isolate_cluster_config(
        tmp_path, monkeypatch, rapidfoam_cfg={"host": "h", "remote_base_path": "/team", "member_name": "ana"}
    )
    st.save_cluster_config(host="h", port=22, username="u", remote_rapidwing_root="/r")
    own = st._read_own_cluster_file()
    st._write_cluster_file({k: v for k, v in own.items() if k not in ("remote_base_path", "member_name")})
    cfg = st.load_saved_cluster_config()  # a file saved before members existed
    assert (cfg["remote_base_path"], cfg["member_name"], cfg["ready"]) == ("/team", "ana", False)
