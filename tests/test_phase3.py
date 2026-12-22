"""Phase 3 tests: multi-station ground-effect Front Wing, footplate, braking dive, DRS, 2D screen."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from rapidwing.cad.stl_builder import export_wing_stls
from rapidwing.cfd.evaluator import TrialResult
from rapidwing.cfd.rapidfoam_adapter import generate_case
from rapidwing.cfd.runner import CaseRunner, RunHandle, RunResult
from rapidwing.cfd.screen_2d import (
    Screen2DResult,
    run_2d_screen,
    write_2d_openfoam_case,
)
from rapidwing.geometry.constraints import validate_wing_geometry
from rapidwing.geometry.multipoint import (
    apply_braking_dive,
    apply_dirty_air,
    apply_drs_open,
    drs_open_constraints,
    summarize_multipoint,
)
from rapidwing.geometry.wing import build_wing_geometry
from rapidwing.optimize.driver import OptimizationDriver
from rapidwing.schema import StudyConfig
from tests.test_optimizer import MockAsyncRunner, _mock_aero_evaluator, _mock_case_builder

REAR_STUDY = Path(__file__).resolve().parents[1] / "studies" / "rear_wing_3elem.json"
FRONT_STUDY = Path(__file__).resolve().parents[1] / "studies" / "front_wing_ground.json"


def _rapidfoam_importable() -> bool:
    try:
        import rapidfoam  # noqa: F401
        return True
    except ImportError:
        return False


def test_multistation_front_wing_loft_ride_height_and_footplate(tmp_path: Path) -> None:
    study = StudyConfig.from_json(FRONT_STUDY)
    design = study.build_design({"ride_height_m": 0.038, "gurney.height_mm": 5.0})
    geom = build_wing_geometry(design)

    # 3 distinct spanwise stations (inboard, mid-span, outboard)
    assert len(geom.stations) == 3
    assert geom.stations[0].x == pytest.approx(0.0)
    assert geom.stations[1].x == pytest.approx(0.34)
    assert geom.stations[2].x == pytest.approx(design.half_span - design.endplate.thickness_m)

    # Station 0 exact ride height == 38 mm above y=0 ground plane
    st0_y_min = min(float(np.min(el.contour_zy[:, 1])) for el in geom.stations[0].elements)
    assert st0_y_min == pytest.approx(0.038, abs=1e-5)

    # Station 2 has +10 mm outboard dihedral lift => 48 mm ground clearance
    st2_y_min = min(float(np.min(el.contour_zy[:, 1])) for el in geom.stations[2].elements)
    assert st2_y_min == pytest.approx(0.048, abs=1e-5)

    # Pre-CFD validation passes
    res = validate_wing_geometry(geom, study.constraints)
    assert res.valid, res.summary

    # Watertight per-part STLs include footplate.stl
    stl_paths, reports = export_wing_stls(geom, tmp_path / "stl", verify=True)
    assert set(stl_paths.keys()) == {"mainplane", "flap1", "flap2", "endplate", "footplate"}
    for name, rep in reports.items():
        assert rep.watertight, f"{name} not watertight: {rep}"
        assert rep.open_edges == 0
        assert rep.signed_volume > 0.0


@pytest.mark.skipif(not _rapidfoam_importable(), reason="rapidfoam sibling package not on PYTHONPATH")
def test_front_wing_live_rapidfoam_moving_ground_case(tmp_path: Path) -> None:
    study = StudyConfig.from_json(FRONT_STUDY)
    design = study.build_design()
    geom = build_wing_geometry(design)
    stl_paths, _ = export_wing_stls(geom, tmp_path / "stl", verify=True)

    case_dir = generate_case(
        design,
        study.cfd,
        stl_paths,
        tmp_path / "fw_case",
        project_dir=tmp_path,
        fidelity="fast",
        reconstruct="none",
    )
    assert case_dir is not None and case_dir.is_dir()

    u_field = (case_dir / "0" / "U").read_text(encoding="utf-8")
    # Moving ground boundary must have fixedValue uniform (0 0 -20)
    assert "ground" in u_field
    assert "fixedValue" in u_field

    ctrl = (case_dir / "system" / "controlDict").read_text(encoding="utf-8")
    assert "forces_footplate" in ctrl


def test_braking_dive_and_drs_open_transforms_and_multipoint_metrics(tmp_path: Path) -> None:
    # 1. Front Wing braking dive (-10 mm / +1 deg)
    fw_study = StudyConfig.from_json(FRONT_STUDY)
    fw_nom = fw_study.build_design({"ride_height_m": 0.040})
    fw_dive = apply_braking_dive(fw_nom, dive_mm=10.0, pitch_deg=1.0)
    assert fw_dive.ride_height_m == pytest.approx(0.030)
    assert fw_dive.elements[0].aoa_deg == pytest.approx(fw_nom.elements[0].aoa_deg + 1.0)
    fw_dive_geom = build_wing_geometry(fw_dive)
    assert validate_wing_geometry(fw_dive_geom, fw_study.constraints).valid

    # Stall guard triggers when DF drops >5% under dive
    nom_r = TrialResult("a", "nom", "converged", True, True, downforce_N=150.0, drag_N=45.0, cop_z=0.20)
    stalled_r = TrialResult("b", "dive", "converged", True, True, downforce_N=135.0, drag_N=52.0, cop_z=0.14)
    mp_dive = summarize_multipoint(nom_r, stalled_r, mode="dive")
    assert mp_dive.ground_stall_warning is True
    assert mp_dive.df_change_pct == pytest.approx(-10.0)
    assert mp_dive.cop_shift_m == pytest.approx(-0.06)

    # 2. Rear Wing DRS open
    rw_study = StudyConfig.from_json(REAR_STUDY)
    rw_closed = rw_study.build_design()
    rw_open = apply_drs_open(rw_closed, open_aoa_deg=6.0, open_slot_gap_m=0.040)
    assert rw_open.elements[-1].aoa_deg == pytest.approx(6.0)
    rw_open_geom = build_wing_geometry(rw_open)
    assert validate_wing_geometry(rw_open_geom, drs_open_constraints(rw_study.constraints)).valid
    stl_paths, reps = export_wing_stls(rw_open_geom, tmp_path / "drs_stl", verify=True)
    assert all(r.watertight for r in reps.values())

    drs_closed_r = TrialResult("c", "closed", "converged", True, True, downforce_N=220.0, drag_N=80.0)
    drs_open_r = TrialResult("d", "open", "converged", True, True, downforce_N=110.0, drag_N=48.0)
    mp_drs = summarize_multipoint(drs_closed_r, drs_open_r, mode="drs")
    assert mp_drs.drag_reduction_pct == pytest.approx(40.0)
    assert mp_drs.ground_stall_warning is False

    # 3. Dirty air config helper
    dirty = apply_dirty_air(rw_study.cfd, turbulence_intensity=0.08)
    assert dirty.turbulence_intensity == pytest.approx(0.08)


def test_driver_stage2_multipoint_drs_verification(tmp_path: Path) -> None:
    base = StudyConfig.from_json(REAR_STUDY)
    study = replace(
        base,
        cfd=replace(base.cfd, verify_top_k=2),
        optimization=replace(base.optimization, warmup_sobol_trials=4, n_trials=6, max_concurrent=2),
    )
    with OptimizationDriver(
        study,
        tmp_path / "rw_mp",
        MockAsyncRunner(polls_to_finish=1),
        sampler="scipy",
        seed=5,
        poll_interval_s=0.0,
        case_builder_fn=_mock_case_builder,
        evaluator_fn=_mock_aero_evaluator,
    ) as drv:
        drv.run_exploration(n_trials=6)
        drv.run_verification(top_k=2)
        mp_reports = drv.run_multipoint_verification(top_k=2, drs_open_aoa_deg=6.0)

    assert len(mp_reports) == 2
    for rep in mp_reports:
        assert rep["mode"] == "drs"
        assert rep["drag_reduction_pct"] is not None and float(rep["drag_reduction_pct"]) > 0.0


def test_stage0_2d_openfoam_case_and_low_ar_aoa_margin_lifter(tmp_path: Path) -> None:
    study = StudyConfig.from_json(REAR_STUDY)
    design = study.build_design()
    geom = build_wing_geometry(design)

    # Verify generated 2D OpenFOAM case files (empty frontAndBack, kOmegaSST, forceCoeffs)
    cdir = write_2d_openfoam_case(
        tmp_path / "case2d",
        geom.stations[0].elements,
        velocity=20.0,
        ground_mode="slip",
    )
    assert (cdir / "Allrun").is_file()
    assert "type empty;" in (cdir / "0" / "U").read_text(encoding="utf-8")
    assert "kOmegaSST" in (cdir / "constant" / "turbulenceProperties").read_text(encoding="utf-8")
    assert "forceCoeffs" in (cdir / "system" / "controlDict").read_text(encoding="utf-8")

    # Mock 2D screen where 2D stalls above flap2.aoa_deg = 50 deg
    def _mock_2d_eval(idx, params, sections, case_dir) -> Screen2DResult:
        a2 = params["flap2.aoa_deg"]
        g2 = params["flap2.slot_gap"]
        stalled = a2 > 50.0
        cl = 2.5 if stalled else (3.0 + 0.04 * a2 - 50.0 * abs(g2 - 0.015))
        cd = 0.9 if stalled else (0.35 + 0.005 * a2)
        return Screen2DResult(
            index=idx,
            params=params,
            cl_2d=cl,
            cd_2d=cd,
            ld_2d=cl / cd,
            converged=True,
            stalled=stalled,
            case_dir=str(case_dir),
        )

    results, lifted = run_2d_screen(
        study,
        tmp_path / "screen2d_out",
        n_samples=20,
        seed=13,
        aoa_upper_margin_deg=10.0,
        eval_2d_fn=_mock_2d_eval,
    )
    assert len(results) == 20
    assert (tmp_path / "screen2d_out" / "screen2d_summary.json").is_file()

    # Best 2D non-stalled flap2.aoa_deg is <= 50 deg, so lifted 3D upper bound MUST extend
    # well above 50 deg (+10 deg downwash margin -> ~58-60 deg) rather than clipping at 50 deg!
    lo2, hi2 = lifted["flap2.aoa_deg"]
    assert hi2 >= 56.0
    assert lo2 >= study.design_space["flap2.aoa_deg"][0]
    assert hi2 <= study.design_space["flap2.aoa_deg"][1]


class _OverlapRunner(MockAsyncRunner):
    """Mock runner that records how many off-design jobs were in flight at once."""

    def __init__(self) -> None:
        super().__init__(polls_to_finish=3)
        self.live_mp: set[str] = set()
        self.max_live_mp = 0

    def submit(self, case_dir: str | Path) -> RunHandle:
        handle = super().submit(case_dir)
        if "mp_" in Path(case_dir).parent.name:
            self.live_mp.add(handle.job_id)
            self.max_live_mp = max(self.max_live_mp, len(self.live_mp))
        return handle

    def poll(self, handle: RunHandle) -> RunResult | None:
        res = super().poll(handle)
        if res is not None:
            self.live_mp.discard(handle.job_id)
        return res


def _verified_drs_study(tmp_path: Path, runner: CaseRunner) -> tuple[StudyConfig, Path, list]:
    base = StudyConfig.from_json(REAR_STUDY)
    study = replace(
        base,
        cfd=replace(base.cfd, verify_top_k=3),
        optimization=replace(base.optimization, warmup_sobol_trials=4, n_trials=6, max_concurrent=2),
    )
    run_dir = tmp_path / "rw_mp_async"
    with _mp_driver(study, run_dir, runner) as drv:
        drv.run_exploration(n_trials=6)
        drv.run_verification(top_k=3)
        nominals = [
            t for t in drv.store.list_trials(study.study_name, stage="verify")
            if t.state == "COMPLETE" and t.feasible
        ][:3]
    assert len(nominals) >= 2
    return study, run_dir, nominals


def _mp_driver(study: StudyConfig, run_dir: Path, runner: CaseRunner) -> OptimizationDriver:
    return OptimizationDriver(
        study,
        run_dir,
        runner,
        sampler="scipy",
        seed=5,
        poll_interval_s=0.0,
        case_builder_fn=_mock_case_builder,
        evaluator_fn=_mock_aero_evaluator,
    )


def test_multipoint_runs_off_design_cases_concurrently(tmp_path: Path) -> None:
    """Off-design cases used to run one at a time (runner.wait), ~1 day each at standard."""
    runner = _OverlapRunner()
    study, run_dir, nominals = _verified_drs_study(tmp_path, runner)
    with _mp_driver(study, run_dir, runner) as drv:
        reports = drv.run_multipoint_verification(top_k=3)
        mp_trials = drv.store.list_trials(study.study_name, stage="multipoint_drs")

    assert runner.max_live_mp == min(len(nominals), study.optimization.max_concurrent)
    # One report per nominal, in nominal order, each with its finished off-design trial
    assert [r["nominal_trial_id"] for r in reports] == [n.trial_id for n in nominals]
    assert all(r["off_design_state"] == "COMPLETE" for r in reports)
    assert len(mp_trials) == len(nominals)

    # Re-running finds every off-design trial by provenance and submits nothing new
    with _mp_driver(study, run_dir, runner) as drv:
        again = drv.run_multipoint_verification(top_k=3)
    assert [r["off_design_trial_id"] for r in again] == [r["off_design_trial_id"] for r in reports]


def test_multipoint_resume_reattaches_off_design_jobs(tmp_path: Path) -> None:
    from tests.test_optimizer import _Interrupted, _InterruptingRunner, _ReattachingRunner

    study, run_dir, nominals = _verified_drs_study(tmp_path, MockAsyncRunner(polls_to_finish=1))
    with _mp_driver(study, run_dir, _InterruptingRunner()) as drv:
        with pytest.raises(_Interrupted):
            drv.run_multipoint_verification(top_k=3)
        orphans = drv.store.list_trials(study.study_name, stage="multipoint_drs", states=("RUNNING",))
    assert len(orphans) == min(len(nominals), study.optimization.max_concurrent)

    runner = _ReattachingRunner()
    runner._counter = 1000  # keep new mock job ids distinct from the orphans'
    with _mp_driver(study, run_dir, runner) as drv:
        reports = drv.run_multipoint_verification(top_k=3)
        mp_trials = drv.store.list_trials(study.study_name, stage="multipoint_drs")

    assert sorted(runner.reattached) == sorted(o.job_id for o in orphans)
    assert len(reports) == len(nominals)
    assert all(r["off_design_state"] == "COMPLETE" for r in reports)
    # Orphans were finished in place, not duplicated by a resubmission
    assert len(mp_trials) == len(nominals)
    assert {o.trial_id for o in orphans} <= {r["off_design_trial_id"] for r in reports}


@pytest.mark.parametrize(
    ("ground_mode", "is_wall", "velocity_bc"),
    [("slip", False, "type slip;"), ("moving", True, "uniform (0 0 -20)"), ("fixed", True, "type noSlip;")],
)
def test_2d_case_patches_match_the_mesh(tmp_path: Path, ground_mode: str, is_wall: bool, velocity_bc: str) -> None:
    geom = build_wing_geometry(StudyConfig.from_json(FRONT_STUDY).build_design())
    sections = geom.stations[0].elements
    case = write_2d_openfoam_case(tmp_path, sections, velocity=20.0, ground_mode=ground_mode)

    patches = {"inlet", "outlet", "top", "ground", "frontAndBack", *(s.name for s in sections)}
    for field in ("U", "p", "k", "omega", "nut"):
        text = (case / "0" / field).read_text(encoding="utf-8")
        body = text.split("boundaryField", 1)[1]
        assert {ln.split()[0] for ln in body.splitlines() if ln.startswith("    ")} == patches, field
    u_text = (case / "0" / "U").read_text(encoding="utf-8")
    ground_line = next(ln for ln in u_text.splitlines() if ln.split()[:1] == ["ground"])
    assert velocity_bc in ground_line

    # Wall functions only work on patches of type wall, which gmshToFoam does not set.
    change = (case / "system" / "changeDictionaryDict").read_text(encoding="utf-8")
    assert all(f"{s.name} {{ type wall; }}" in change for s in sections)
    assert ("ground { type wall; }" in change) is is_wall


def test_2d_coefficients_are_read_by_column_name(tmp_path: Path) -> None:
    from rapidwing.cfd.screen_2d import _read_2d_coefficients

    path = tmp_path / "coefficient.dat"
    header = "# Force coefficients\n# Time Cd Cd(f) Cd(r) Cl Cl(f) Cl(r) CmPitch\n"
    path.write_text(header + "1 9 9 9 9 9 9 9\n2 0.1 0.04 0.06 2.5 1 1.5 0.2\n", encoding="utf-8")
    assert _read_2d_coefficients(path, window=1) == pytest.approx((2.5, 0.1))
    path.write_text(header, encoding="utf-8")
    assert _read_2d_coefficients(path) is None
