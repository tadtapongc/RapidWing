"""Tests for RapidFOAM adapter, live case generation, evaluator drift/sem gate, and SLURM retry."""

from __future__ import annotations

import json
import math
import os
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from rapidwing.cad.stl_builder import export_wing_stls
from rapidwing.cfd.evaluator import _unusable_reason, compute_series_stats, evaluate_trial
from rapidwing.cfd.rapidfoam_adapter import (
    build_rapidfoam_config,
    estimate_slurm_walltime,
    generate_case,
)
from rapidwing.cfd.runner import RunHandle, SlurmRunner, job_environment
from rapidwing.geometry.wing import build_wing_geometry
from rapidwing.schema import StudyConfig

STUDY_PATH = Path(__file__).resolve().parents[1] / "studies" / "rear_wing_3elem.json"


def _rapidfoam_importable() -> bool:
    try:
        import rapidfoam  # noqa: F401
        return True
    except ImportError:
        return False


def test_build_rapidfoam_config_contract() -> None:
    study = StudyConfig.from_json(STUDY_PATH)
    design = study.build_design()
    cfg = build_rapidfoam_config(design, study.cfd, fidelity="fast", reconstruct="none")

    assert cfg["fidelity"] == "fast"
    assert cfg["symmetry_plane"] == 0.0
    # "auto" resolves deterministically from design.rules_box (0..0.5, 0.5..1.2, -0.5..0.25)
    assert cfg["domain_box"]["min"] == pytest.approx([0.0, -1.6, -5.0])
    assert cfg["domain_box"]["max"] == pytest.approx([2.0, 3.3, 2.5])
    assert cfg["solver"]["reconstruct"] == "none"
    assert cfg["solver"]["purge_write"] == 1
    assert cfg["solver"]["end_time"] == 1000
    assert cfg["mesh_params"]["base_cell_size"] == pytest.approx(0.0375)
    assert cfg["mesh_params"]["auto_gap"] is True
    assert cfg["mesh_params"]["auto_size"] is True
    assert cfg["mesh_params"]["auto_feature_angle"] is True
    assert cfg["snap"]["multiRegionFeatureSnap"] is True
    assert cfg["force_refs"]["Aref"] == pytest.approx(1.0)
    assert cfg["force_refs"]["CofR"] == pytest.approx([0.0, 0.85, -0.125])
    assert cfg["monitor"]["fail_on_divergence"] is True
    assert cfg["slurm"]["exclude"] == "cpu-dx360m4-[01-02]"

    min_gap = min(el.slot_gap for el in design.elements[1:] if el.slot_gap is not None)
    assert cfg["layers"]["max_stack_m"] == pytest.approx(0.25 * min_gap)
    assert cfg["layers"]["n_layers"] == 4
    assert cfg["layers"]["expansion_ratio"] == pytest.approx(1.15)


def test_auto_domain_and_base_cell_constant_across_trials() -> None:
    """Two different wing trials in the same study must share identical domain & base_cell_size."""
    study = StudyConfig.from_json(STUDY_PATH)
    d_small = study.build_design({"flap1.chord": 0.14, "flap2.chord": 0.12, "flap2.aoa_deg": 42.0})
    d_large = study.build_design(
        {"flap1.chord": 0.24, "flap2.chord": 0.20, "flap2.aoa_deg": 62.0, "gurney.height_mm": 12.0}
    )

    cfg_a = build_rapidfoam_config(d_small, study.cfd, fidelity="fast", reconstruct="none")
    cfg_b = build_rapidfoam_config(d_large, study.cfd, fidelity="fast", reconstruct="none")

    assert cfg_a["domain_box"] == cfg_b["domain_box"]
    assert cfg_a["mesh_params"]["base_cell_size"] == cfg_b["mesh_params"]["base_cell_size"]
    assert cfg_a["force_refs"]["CofR"] == cfg_b["force_refs"]["CofR"]


@pytest.mark.skipif(not _rapidfoam_importable(), reason="rapidfoam sibling package not on PYTHONPATH")
def test_live_rapidfoam_case_generation(tmp_path: Path) -> None:
    study = StudyConfig.from_json(STUDY_PATH)
    design = study.build_design({"gurney.height_mm": 8.0})
    geom = build_wing_geometry(design)

    stl_paths, _ = export_wing_stls(geom, tmp_path / "stl", verify=True)
    case_dir = generate_case(
        design,
        study.cfd,
        stl_paths,
        tmp_path / "case",
        project_dir=tmp_path,
        fidelity="fast",
        reconstruct="none",
    )
    assert case_dir is not None and case_dir.is_dir()

    case_cfg = json.loads((case_dir / "case_config.json").read_text(encoding="utf-8"))
    # Free-air rear wing: wake boxes wrap wing vertically instead of plunging to domain floor
    near_wake = next(r for r in case_cfg["mesh_params"]["refinement_regions"] if r["name"] == "nearWakeBox")
    assert near_wake["min"][1] > 0.0
    # Gap-safe prism stack stays well below max_stack_m
    assert case_cfg["layers"]["_resolved"]["stack"] <= case_cfg["layers"]["max_stack_m"] + 1e-6

    snappy = (case_dir / "system" / "snappyHexMeshDict").read_text(encoding="utf-8")
    assert "multiRegionFeatureSnap true;" in snappy

    ctrl = (case_dir / "system" / "controlDict").read_text(encoding="utf-8")
    for part in ("mainplane", "flap1", "flap2", "endplate"):
        assert f"forces_{part}" in ctrl
    assert "Aref            1.0;" in ctrl

    run_sh = (case_dir / "run.sh").read_text(encoding="utf-8")
    assert "--exclude=cpu-dx360m4-[01-02]" in run_sh or "cpu-dx360m4-[01-02]" in run_sh
    assert "module load GCC/11.3.0" in run_sh
    assert "module load OpenMPI/4.1.4-GCC-11.3.0" in run_sh


@pytest.mark.skipif(not _rapidfoam_importable(), reason="rapidfoam sibling package not on PYTHONPATH")
def test_live_front_wing_ground_and_gap_clamp(tmp_path: Path) -> None:
    fw_path = Path(__file__).resolve().parents[1] / "studies" / "front_wing_ground.json"
    study = StudyConfig.from_json(fw_path)
    design = study.build_design({"flap1.slot_gap": 0.005})
    geom = build_wing_geometry(design)

    stl_paths, _ = export_wing_stls(geom, tmp_path / "stl_fw", verify=True)
    case_dir = generate_case(
        design,
        study.cfd,
        stl_paths,
        tmp_path / "case_fw",
        project_dir=tmp_path,
        fidelity="fast",
        reconstruct="none",
    )
    assert case_dir is not None and case_dir.is_dir()

    case_cfg = json.loads((case_dir / "case_config.json").read_text(encoding="utf-8"))
    assert case_cfg["domain_box"]["min"][1] == pytest.approx(0.0)
    near_wake = next(r for r in case_cfg["mesh_params"]["refinement_regions"] if r["name"] == "nearWakeBox")
    assert near_wake["min"][1] <= 0.0
    assert case_cfg["layers"]["_resolved"]["ground_layers"] is True
    # 5 mm slot gap -> max_stack_m = 1.25 mm -> clamps the 1.35 mm default stack
    assert case_cfg["layers"]["max_stack_m"] == pytest.approx(0.00125)
    assert case_cfg["layers"]["_resolved"]["gap_clamped"] is True
    assert case_cfg["layers"]["_resolved"]["stack"] <= 0.00125 + 1e-6


def test_series_stats_distinguishes_limit_cycle_from_drift() -> None:
    # Stationary limit-cycle oscillation: low drift (<0.5%), measurable std (~2%), finite sem
    iters = list(range(200))
    limit_cycle = [100.0 + 2.5 * math.sin(2.0 * math.pi * i / 20.0) for i in iters]
    mean_lc, std_lc, drift_lc, sem_lc = compute_series_stats(limit_cycle, window=200)
    assert mean_lc == pytest.approx(100.0, abs=0.2)
    assert std_lc is not None and std_lc < 3.0
    assert drift_lc is not None and drift_lc < 0.5
    assert sem_lc is not None and sem_lc > 0.0

    # Monotonically drifting series: high drift (>5%)
    drifting = [80.0 + 0.2 * i for i in iters]
    _m, _s, drift_hi, _sem = compute_series_stats(drifting, window=200)
    assert drift_hi is not None and drift_hi > 10.0


def _write_mock_case(
    case_dir: Path,
    *,
    force_rows: list[tuple[int, float, float]],
    moment_mx: float = -10.0,
    cm_pitch: float = -0.12,
    monitor_status: dict | None = None,
) -> None:
    case_dir.mkdir(parents=True, exist_ok=True)
    cfg = {
        "outputs": {"drag_axis": "-z", "downforce_axis": "-y"},
        "domain_faces": {"-x": "symmetry"},
        "solver": {"end_time": len(force_rows)},
        "monitor": {"window": 200, "threshold": 0.5},
        "force_refs": {"Aref": 1.0, "lRef": 1.0, "CofR": [0.0, 0.85, -0.15]},
    }
    (case_dir / "case_config.json").write_text(json.dumps(cfg), encoding="utf-8")
    if monitor_status is not None:
        (case_dir / "monitor_status.json").write_text(json.dumps(monitor_status), encoding="utf-8")

    fdir = case_dir / "postProcessing" / "forces" / "0"
    fdir.mkdir(parents=True, exist_ok=True)
    flines = [
        "# Time\ttotal_x\ttotal_y\ttotal_z\tpressure_x\tpressure_y\tpressure_z\tviscous_x\tviscous_y\tviscous_z"
    ]
    for t, drag, df in force_rows:
        # drag_axis = -z => F_z = -drag; downforce_axis = -y => F_y = -df
        flines.append(
            f"{t}\t0.0\t{-df:.6f}\t{-drag:.6f}\t0.0\t{-df:.6f}\t{-drag:.6f}\t0.0\t0.0\t0.0"
        )
    (fdir / "force.dat").write_text("\n".join(flines) + "\n", encoding="utf-8")

    mlines = [
        "# Time\ttotal_x\ttotal_y\ttotal_z\tpressure_x\tpressure_y\tpressure_z\tviscous_x\tviscous_y\tviscous_z"
    ]
    for t, _d, _f in force_rows:
        mlines.append(
            f"{t}\t{moment_mx:.6f}\t0.0\t0.0\t{moment_mx:.6f}\t0.0\t0.0\t0.0\t0.0\t0.0"
        )
    (fdir / "moment.dat").write_text("\n".join(mlines) + "\n", encoding="utf-8")

    cdir = case_dir / "postProcessing" / "forceCoeffs" / "0"
    cdir.mkdir(parents=True, exist_ok=True)
    clines = ["# Time\tCd\tCl\tCmPitch"]
    for t, drag, df in force_rows:
        clines.append(f"{t}\t{drag/245.0:.6f}\t{df/245.0:.6f}\t{cm_pitch:.6f}")
    (cdir / "coefficient.dat").write_text("\n".join(clines) + "\n", encoding="utf-8")

    ydir = case_dir / "postProcessing" / "yPlus" / "0"
    ydir.mkdir(parents=True, exist_ok=True)
    ylines = [
        "# Time\tpatch\tmin\tmax\taverage",
        f"{len(force_rows)}\tmainplane\t1.2\t38.5\t14.0",
        f"{len(force_rows)}\tflap1\t0.8\t46.2\t18.0",
    ]
    (ydir / "yPlus.dat").write_text("\n".join(ylines) + "\n", encoding="utf-8")


@pytest.mark.skipif(not _rapidfoam_importable(), reason="rapidfoam sibling package not on PYTHONPATH")
def test_evaluator_drift_limit_cycle_and_divergence_gate(tmp_path: Path) -> None:
    # 1. Stationary limit-cycle completed run -> FEASIBLE with finite sem, CoP, and y+
    lc_rows = [
        (i + 1, 25.0 + 0.4 * math.sin(i * 0.4), 75.0 + 1.5 * math.sin(i * 0.4))
        for i in range(250)
    ]
    lc_dir = tmp_path / "case_limit_cycle"
    _write_mock_case(lc_dir, force_rows=lc_rows, moment_mx=-7.5, cm_pitch=-0.10)
    res_lc = evaluate_trial(lc_dir, max_accept_drift_pct=1.5, max_accept_std_pct=5.0)
    assert res_lc.feasible
    assert res_lc.downforce_N == pytest.approx(150.0, abs=1.0)  # sym_factor=2
    assert res_lc.drag_N == pytest.approx(50.0, abs=0.5)
    assert res_lc.downforce_sem_N is not None and res_lc.downforce_sem_N > 0.0
    assert res_lc.cm == pytest.approx(-0.20, abs=1e-3)
    # cop_z = cofr_z + (2 * moment_mx) / downforce_N = -0.15 + (-15.0 / 150.0) = -0.25
    assert res_lc.cop_z == pytest.approx(-0.25, abs=0.01)
    assert res_lc.yplus_mean == pytest.approx(16.0, abs=0.1)
    assert res_lc.yplus_max == pytest.approx(46.2, abs=0.1)

    # 2. High-drift completed run -> INFEASIBLE (hidden constraint)
    drift_rows = [(i + 1, 25.0 + 0.05 * i, 60.0 + 0.25 * i) for i in range(250)]
    drift_dir = tmp_path / "case_drifting"
    _write_mock_case(drift_dir, force_rows=drift_rows)
    res_drift = evaluate_trial(drift_dir, max_accept_drift_pct=1.5, max_accept_std_pct=5.0)
    assert not res_drift.feasible
    assert res_drift.infeasible_reason is not None and "high_drift" in res_drift.infeasible_reason

    # 3. Diverged run -> INFEASIBLE
    div_dir = tmp_path / "case_diverged"
    _write_mock_case(div_dir, force_rows=lc_rows[:50], monitor_status={"status": "diverged"})
    res_div = evaluate_trial(div_dir)
    assert not res_div.feasible


def test_unusable_reason_names_the_actual_cause() -> None:
    # Regression: converged cases rejected for a self-intersecting STL were labelled only
    # "unusable_case(status=converged)", which read like a solver problem.
    summary = {
        "forces": {"available": True, "drag_N": 50.0, "downforce_N": 150.0},
        "mesh": {"fatal_issues": []},
        "surface": {"available": True, "ok": False, "issues": ["surface is self-intersecting at 5 location(s)"]},
    }
    assert _unusable_reason(summary, "converged") == (
        "unusable_case(status=converged): surface: surface is self-intersecting at 5 location(s)"
    )

    summary = {
        "forces": {"available": False},
        "mesh": {"fatal_issues": ["non-positive min cell volume (-1e-12)"]},
        "surface": {"available": False},
    }
    assert _unusable_reason(summary, "no_data") == (
        "unusable_case(status=no_data): no force data | mesh: non-positive min cell volume (-1e-12)"
    )

    # Nothing to name: keep the bare label.
    assert _unusable_reason({}, "incomplete") == "unusable_case(status=incomplete): no force data"


@pytest.mark.skipif(not _rapidfoam_importable(), reason="rapidfoam sibling package not on PYTHONPATH")
def test_evaluator_reports_surface_rejection(tmp_path: Path) -> None:
    rows = [(i + 1, 25.0, 75.0) for i in range(250)]
    case_dir = tmp_path / "case_self_intersecting"
    _write_mock_case(case_dir, force_rows=rows, monitor_status={"status": "converged"})

    from rapidwing.cfd import evaluator as ev

    real = ev.evaluate_rapidfoam_case

    def _with_bad_surface(base, config_path=None):
        summary = real(base, config_path=config_path)
        summary["usable"] = False
        summary["surface"] = {"available": True, "ok": False, "verdict": "bad",
                              "issues": ["surface is self-intersecting at 4 location(s)"]}
        return summary

    with patch.object(ev, "evaluate_rapidfoam_case", _with_bad_surface):
        res = evaluate_trial(case_dir)
    assert not res.feasible
    assert res.infeasible_reason is not None
    assert "self-intersecting at 4 location(s)" in res.infeasible_reason


def test_slurm_runner_auto_retries_once_on_node_fail(tmp_path: Path) -> None:
    (tmp_path / "run.sh").write_text("#!/bin/bash\necho ok\n", encoding="utf-8")
    runner = SlurmRunner(exclude="cpu-dx360m4-[01-02]", max_node_fail_retries=1)

    handle = RunHandle(case_dir=tmp_path, job_id="1001", backend="slurm", attempts=1)
    with (
        patch.object(runner, "_query_slurm_state", side_effect=[("NODE_FAIL", 132), ("COMPLETED", 0)]),
        patch.object(runner, "_sbatch_submit", return_value="1002") as mock_sub,
    ):
        first_poll = runner.poll(handle)
        assert first_poll is None  # retried automatically
        assert handle.job_id == "1002"
        assert handle.attempts == 2
        mock_sub.assert_called_once()

        second_poll = runner.poll(handle)
        assert second_poll is not None
        assert second_poll.state == "COMPLETED"
        assert second_poll.attempts == 2


def _walltime_hours(limit: str) -> float:
    days, _, hms = limit.rpartition("-")
    h, m, sec = (int(x) for x in hms.split(":"))
    return (int(days) if days else 0) * 24 + h + m / 60 + sec / 3600


def test_walltime_covers_the_measured_standard_run() -> None:
    """A 20M-cell standard run solved at ~31 s/iteration on 16 ranks (cluster, verify stage).

    The old fixed 8 h preset could not fit meshing plus 2500 iterations, so every
    verification job ended in TIMEOUT. The estimate must cover the measured run.
    """
    measured_hours = (77 * 60 + 2500 * 31.0) / 3600  # ~22.8 h
    limit = estimate_slurm_walltime("standard", n_procs=16)
    assert _walltime_hours(limit) >= measured_hours
    assert _walltime_hours(limit) <= 14 * 24
    assert limit.count("-") == 1  # > 24 h uses SLURM's D-HH:MM:SS form

    # More ranks and fewer iterations shorten it; never below the 4 h floor.
    assert _walltime_hours(estimate_slurm_walltime("standard", n_procs=48)) < _walltime_hours(limit)
    assert _walltime_hours(estimate_slurm_walltime("standard", n_procs=16, end_time=1000)) < _walltime_hours(limit)
    assert estimate_slurm_walltime("fast", n_procs=192, end_time=10, max_cells=1e5) == "04:00:00"
    # Capped at the cu_hpc QoS limit of 14 days.
    assert _walltime_hours(estimate_slurm_walltime("fine", n_procs=1)) == 14 * 24


def test_walltime_leaves_a_margin_on_the_slowest_node() -> None:
    """Measured on cpu-x3850x6-01 (16 ranks, Dec 2026): up to 45 core-us per cell and iteration, and
    5.5 core-ms per cell to mesh. A run that hits its limit is recorded as a failed design."""
    for fidelity, end_time, cells in (("standard", 2500, 20e6), ("fast", 1000, 10e6)):
        slowest_hours = (cells * end_time * 45e-6 + cells * 5.5e-3) / 16 / 3600
        limit = _walltime_hours(estimate_slurm_walltime(fidelity, n_procs=16, end_time=end_time, max_cells=cells))
        assert limit >= 1.2 * slowest_hours, fidelity


def test_config_sets_walltime_unless_the_study_pins_it() -> None:
    study = StudyConfig.from_json(STUDY_PATH)
    design = study.build_design()
    cfd = study.cfd

    std = build_rapidfoam_config(design, cfd, fidelity="standard")
    assert std["slurm"]["time"] == estimate_slurm_walltime("standard", n_procs=cfd.n_procs)
    assert _walltime_hours(std["slurm"]["time"]) > 8

    auto = replace(cfd, slurm={**cfd.slurm, "time": "auto"})
    assert build_rapidfoam_config(design, auto, fidelity="standard")["slurm"]["time"] == std["slurm"]["time"]

    pinned = replace(cfd, slurm={**cfd.slurm, "time": "06:00:00"})
    assert build_rapidfoam_config(design, pinned, fidelity="standard")["slurm"]["time"] == "06:00:00"
    assert "time" not in cfd.slurm  # the study config itself is not mutated


def test_job_environment_drops_the_submitting_virtualenv() -> None:
    """sbatch exports the caller's env; a venv python3 breaks after run.sh's ``module purge``."""
    venv = "/work/home/u/RapidWing/.venv"
    env = {
        "PATH": os.pathsep.join([f"{venv}/bin", "/work/app/Python/3.10.8/bin", "/usr/bin", "/bin"]),
        "VIRTUAL_ENV": venv,
        "PYTHONPATH": "/work/home/u/RapidWing/src",
        "PYTHONHOME": "/work/app/Python/3.10.8",
        "BASH_FUNC_module%%": "() { eval $(modulecmd bash $*); }",
        "HOME": "/work/home/u",
    }
    out = job_environment(env, venv_dirs=[])
    parts = out["PATH"].split(os.pathsep)
    assert parts[0] == "/work/app/Python/3.10.8/bin"
    assert f"{venv}/bin" not in parts
    for key in ("VIRTUAL_ENV", "PYTHONPATH", "PYTHONHOME"):
        assert key not in out
    assert out["BASH_FUNC_module%%"] == env["BASH_FUNC_module%%"]
    assert out["HOME"] == "/work/home/u"
    assert env["VIRTUAL_ENV"] == venv  # caller's mapping untouched

    # A venv used without activation (no VIRTUAL_ENV) is still removed via venv_dirs.
    bare = job_environment({"PATH": f"{venv}/bin{os.pathsep}/usr/bin"}, venv_dirs=[venv])
    assert bare["PATH"] == "/usr/bin"


def test_slurm_runner_submits_without_the_virtualenv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "run.sh").write_text("#!/bin/bash\necho ok\n", encoding="utf-8")
    monkeypatch.setenv("VIRTUAL_ENV", "/opt/venv")
    monkeypatch.setenv("PYTHONPATH", "/opt/src")
    runner = SlurmRunner()
    done = MagicMock(returncode=0, stdout="Submitted batch job 4242\n", stderr="")
    with patch("rapidwing.cfd.runner.subprocess.run", return_value=done) as mock_run:
        handle = runner.submit(tmp_path)
    assert handle.job_id == "4242"
    env = mock_run.call_args.kwargs["env"]
    assert "VIRTUAL_ENV" not in env and "PYTHONPATH" not in env


@pytest.mark.parametrize(
    ("feasible", "status", "job_id", "active", "expected"),
    [
        # A sweep case still running has partial ("incomplete") results: it must not read as failed.
        (False, "incomplete", "336771", {"336771": "RUNNING"}, "RUNNING"),
        (False, "no_data", "336771", {"336771": "PENDING"}, "PENDING"),
        (False, "no_data", "336771", {"336771": "CONFIGURING"}, "PENDING"),
        # The job left the queue: judge by the result.
        (True, "converged", "336771", {}, "COMPLETE"),
        (False, "incomplete", "336771", {"999": "RUNNING"}, "CFD_FAILED"),
        (False, "no_data", "336771", {}, "CFD_FAILED"),
        (False, "converged", None, {}, "CFD_FAILED"),
        # No queue to ask (e.g. a local sweep): partial or missing data may still be running.
        (False, "incomplete", "336771", None, "RUNNING"),
        (False, "no_data", None, None, "RUNNING"),
        (False, "diverged", "336771", None, "CFD_FAILED"),
        (True, "converged", None, None, "COMPLETE"),
    ],
)
def test_sweep_trial_state_asks_the_queue_before_the_results(feasible, status, job_id, active, expected) -> None:
    from rapidwing.cfd.runner import sweep_trial_state

    assert sweep_trial_state(feasible=feasible, status=status, job_id=job_id, active_jobs=active) == expected


def test_active_slurm_jobs_parses_squeue_and_reports_when_it_cannot(monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    from rapidwing.cfd import runner

    def fake_run(cmd, **kwargs):
        assert cmd[0] == "squeue" and "-u" in cmd
        return subprocess.CompletedProcess(cmd, 0, stdout="336753|RUNNING\n336771|PENDING\n\n", stderr="")

    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    assert runner.active_slurm_jobs() == {"336753": "RUNNING", "336771": "PENDING"}

    def no_slurm(cmd, **kwargs):
        raise FileNotFoundError("squeue")

    monkeypatch.setattr(runner.subprocess, "run", no_slurm)
    assert runner.active_slurm_jobs() is None

    monkeypatch.setattr(
        runner.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="error")
    )
    assert runner.active_slurm_jobs() is None


def test_prune_case_dir_keeps_results_and_refuses_non_cases(tmp_path: Path) -> None:
    from rapidwing.cfd.runner import prune_case_dir

    case = tmp_path / "case"
    for rel in ("constant/polyMesh", "constant/triSurface", "meshDiagnostics/processor0_0",
                "processor0", "processor15", "postProcessing/forces/0", "system", "0"):
        (case / rel).mkdir(parents=True)
        (case / rel / "f").write_text("x", encoding="utf-8")
    (case / "log.simpleFoam").write_text("log", encoding="utf-8")

    assert prune_case_dir(case) == []  # no case_config.json: not a RapidFOAM case, untouched
    assert (case / "constant/polyMesh").is_dir()

    (case / "case_config.json").write_text("{}", encoding="utf-8")
    removed = prune_case_dir(case)
    assert removed == ["constant/polyMesh"]
    for rel in ("constant/triSurface/f", "postProcessing/forces/0/f", "system/f", "0/f",
                "meshDiagnostics/processor0_0/f", "processor0/f", "processor15/f",
                "log.simpleFoam", "case_config.json"):
        assert (case / rel).is_file(), rel
    assert prune_case_dir(case) == []  # nothing left to remove


def test_ssh_slurm_runner_prunes_the_remote_case() -> None:
    from rapidwing.cfd.runner import SshSlurmRunner

    class _SSH:
        def __init__(self) -> None:
            self.commands: list[str] = []

        def run_command(self, cmd: str):
            self.commands.append(cmd)
            return 0, "", ""

    ssh = _SSH()
    runner = SshSlurmRunner(ssh, remote_cases_root="/work/runs/s")
    handle = RunHandle(case_dir=Path("exp_0001"), job_id="1", backend="ssh_slurm",
                       remote_case_dir="/work/runs/s/exp 0001")
    runner.prune(handle)
    (cmd,) = ssh.commands
    assert cmd == "cd '/work/runs/s/exp 0001' && test -f case_config.json && rm -rf -- constant/polyMesh"
    assert runner.prune(RunHandle(case_dir=Path("x"), job_id="2", backend="ssh_slurm")) == []


class _ClusterSSH:
    """Cluster stand-in: records uploads and answers sbatch / squeue / sacct from fixed replies."""

    def __init__(self, squeue=(0, "", ""), sacct=(0, "", "")) -> None:
        self.squeue, self.sacct = squeue, sacct
        self.uploads: list[str] = []
        self.commands: list[str] = []

    def ensure_remote_dir(self, path: str) -> None:
        pass

    def upload_file(self, local: Path, remote: str) -> None:
        self.uploads.append(remote)

    def remote_file_exists(self, path: str) -> bool:
        return False

    def run_command(self, cmd: str, timeout: float = 30.0):
        self.commands.append(cmd)
        if cmd.startswith("squeue"):
            return self.squeue
        if cmd.startswith("sacct"):
            return self.sacct
        return 0, f"Submitted batch job {len(self.commands)}\n", ""


def test_ssh_runner_gives_every_trial_its_own_remote_folder(tmp_path: Path) -> None:
    from rapidwing.cfd.runner import SshSlurmRunner

    ssh = _ClusterSSH()
    runner = SshSlurmRunner(ssh, remote_cases_root="/r/study")
    remote_dirs = []
    for trial in ("exp_0001_fast", "exp_0002_fast"):
        case = tmp_path / trial / "case"
        case.mkdir(parents=True)
        (case / "run.sh").write_text("#!/bin/bash\n", encoding="utf-8")
        handle = runner.submit(case)
        assert runner.reattach(case, handle.job_id).remote_case_dir == handle.remote_case_dir
        remote_dirs.append(handle.remote_case_dir)
    assert remote_dirs == ["/r/study/exp_0001_fast/case", "/r/study/exp_0002_fast/case"]
    assert ssh.uploads == [f"{d}/run.sh" for d in remote_dirs]


@pytest.mark.parametrize(
    ("squeue", "sacct", "expected"),
    [
        ((0, "SUSPENDED\n", ""), (0, "", ""), None),
        # squeue timed out and there is no accounting record: the job may still be running.
        ((1, "", "slurm_load_jobs error: Socket timed out"), (0, "", ""), None),
        ((1, "", "slurm_load_jobs error: Socket timed out"), (0, "RUNNING|0:0\n", ""), None),
        ((1, "", "slurm_load_jobs error: Socket timed out"), (0, "COMPLETED|0:0\n", ""), "COMPLETED"),
        # squeue answered and the job is gone: judge by the results even without sacct.
        ((1, "", "slurm_load_jobs error: Invalid job id specified"), (1, "", "no sacct"), "COMPLETED"),
        ((0, "", ""), (1, "", "no sacct"), "COMPLETED"),
        ((0, "", ""), (0, "TIMEOUT|0:0\n", ""), "TIMEOUT"),
    ],
)
def test_slurm_poll_only_finishes_when_slurm_says_so(
    squeue, sacct, expected, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    from rapidwing.cfd import runner as runner_mod

    replies = {"squeue": squeue, "sacct": sacct}
    monkeypatch.setattr(
        runner_mod.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, *replies[cmd[0]])
    )
    local = SlurmRunner().poll(RunHandle(case_dir=tmp_path, job_id="7", backend="slurm"))
    ssh = runner_mod.SshSlurmRunner(_ClusterSSH(squeue, sacct), remote_cases_root="/r")
    remote = ssh.poll(ssh.reattach(tmp_path, "7"))
    assert (local and local.state) == expected
    assert (remote and remote.state) == expected
