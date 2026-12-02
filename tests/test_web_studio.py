"""Tests for RapidWing Web Studio FastAPI endpoints (skipped if optional [web] extra not installed)."""

from __future__ import annotations

import io
import zipfile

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

        tel = get_trial_telemetry(case_dir=str(tmp_case), source="local")
        assert tel["ok"] is True
        assert len(tel["forces"]["iterations"]) == 20
        assert len(tel["forces"]["downforce_N"]) == 20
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
        co_refine_surface=False,
    )
    assert len(cases) == 2
    for c in cases:
        assert (tmp_path / "grid" / c["case_name"] / "system" / "blockMeshDict").is_file()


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
        self.reply = reply

    def ensure_remote_dir(self, path):
        pass

    def upload_text(self, text, path):
        pass

    def run_command(self, cmd, timeout=None):
        self.commands.append(cmd)
        return 0, self.reply or "12345\n", ""


def _connected_cluster(monkeypatch, ssh):
    from rapidwing.web import state as state_mod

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
