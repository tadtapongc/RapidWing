"""Tests for Phase 2: SQLite store, Pareto/HV math, async/sync BO loop, verification, and reporting."""

from __future__ import annotations

import json
import math
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from rapidwing.cfd.evaluator import TrialResult
from rapidwing.cfd.runner import CaseRunner, RunHandle, RunResult, SlurmRunner, SshSlurmRunner, job_was_lost
from rapidwing.optimize.driver import (
    BoTorchQLogNEHVIProposer,
    DesignSpaceCodec,
    OptimizationDriver,
    OptunaProposer,
    botorch_available,
    optuna_available,
)
from rapidwing.optimize.objectives import (
    compute_hypervolume_2d,
    fidelity_rank_correlation,
    pareto_front,
    select_top_k_for_verification,
)
from rapidwing.optimize.report import generate_study_report
from rapidwing.optimize.store import StudyStore, TrialRecord
from rapidwing.schema import StudyConfig, WingDesign

STUDY_PATH = Path(__file__).resolve().parents[1] / "studies" / "rear_wing_3elem.json"


class MockAsyncRunner(CaseRunner):
    """Deterministic non-blocking mock runner simulating staggered HPC completion times."""

    def __init__(self, polls_to_finish: int = 2) -> None:
        self.polls_to_finish = polls_to_finish
        self._counter = 0
        self._remaining: dict[str, int] = {}

    def submit(self, case_dir: str | Path) -> RunHandle:
        self._counter += 1
        jid = f"mock_{self._counter}"
        # Stagger completion counts so async X_pending slots free up at different ticks
        self._remaining[jid] = 1 + (self._counter % max(1, self.polls_to_finish))
        return RunHandle(case_dir=Path(case_dir), job_id=jid, backend="mock")

    def poll(self, handle: RunHandle) -> RunResult | None:
        left = self._remaining.get(handle.job_id, 0) - 1
        self._remaining[handle.job_id] = left
        if left > 0:
            return None
        return RunResult(
            case_dir=handle.case_dir,
            job_id=handle.job_id,
            state="COMPLETED",
            exit_code=0,
            attempts=1,
        )

    def cancel(self, handle: RunHandle) -> None:
        self._remaining[handle.job_id] = 0


def _mock_case_builder(
    design: WingDesign,
    study: StudyConfig,
    trial_dir: Path,
    fidelity: str,
    reconstruct: str,
) -> Path:
    """Fast mock case builder that persists design + fidelity metadata without meshing."""
    case_dir = trial_dir / "case"
    case_dir.mkdir(parents=True, exist_ok=True)
    meta = {
        "name": design.name,
        "fidelity": fidelity,
        "reconstruct": reconstruct,
        "main_aoa": design.elements[0].aoa_deg,
        "flap1_aoa": design.elements[1].aoa_deg,
        "flap1_gap": design.elements[1].slot_gap,
        "flap1_ov": design.elements[1].slot_overlap,
        "flap2_aoa": design.elements[2].aoa_deg,
        "flap2_gap": design.elements[2].slot_gap,
        "flap2_ov": design.elements[2].slot_overlap,
        "gurney_mm": design.gurney_height_mm,
    }
    (case_dir / "mock_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return case_dir


def _mock_aero_evaluator(case_dir: Path, study: StudyConfig) -> TrialResult:
    """Synthetic multi-element rear wing physics with stall, limit-cycle sem, and hidden CFD failures."""
    meta = json.loads((case_dir / "mock_meta.json").read_text(encoding="utf-8"))
    a0 = float(meta["main_aoa"])
    a1 = float(meta["flap1_aoa"])
    a2 = float(meta["flap2_aoa"])
    g1 = float(meta["flap1_gap"])
    g2 = float(meta["flap2_gap"])
    gh = float(meta["gurney_mm"])
    fid = str(meta["fidelity"])

    # Hidden-constraint CFD divergence / severe drift at extreme flap2 AoA + tight gap
    if a2 > 64.5 and g2 < 0.014:
        return TrialResult(
            case_dir=str(case_dir),
            case_name=case_dir.name,
            status="diverged",
            usable=False,
            feasible=False,
            infeasible_reason="solver_diverged",
        )

    # Smooth trade-off: optimal gaps near 16 mm / 14 mm, strong DF with AoA & Gurney, quadratic drag
    gap_eff = math.exp(-((g1 - 0.016) / 0.012) ** 2) * math.exp(-((g2 - 0.014) / 0.010) ** 2)
    df = (110.0 + 3.2 * a0 + 1.8 * a1 + 1.4 * a2 + 2.2 * gh) * (0.75 + 0.25 * gap_eff)
    # Mild stall rollover near very high flap2 AoA
    if a2 > 58.0:
        df -= 2.0 * (a2 - 58.0) ** 1.4
    drag = 32.0 + 0.03 * (a0**2) + 0.025 * (a1**2) + 0.012 * (max(0.0, a2) ** 2) + 0.9 * gh
    drag *= 1.05 - 0.08 * gap_eff

    # Standard fidelity shifts absolute bias by +4% DF / -3% Drag while preserving strong rank order
    if fid == "standard":
        df *= 1.04
        drag *= 0.97

    # Higher AoA introduces larger steady-RANS limit-cycle SEM
    sem_df = 0.6 + 0.08 * max(0.0, a2 - 45.0)
    sem_dr = 0.25 + 0.03 * max(0.0, a2 - 45.0)
    q_dyn = 0.5 * 1.225 * (study.cfd.velocity**2)

    return TrialResult(
        case_dir=str(case_dir),
        case_name=case_dir.name,
        status="converged" if a2 <= 56.0 else "completed",
        usable=True,
        feasible=True,
        downforce_N=df,
        drag_N=drag,
        ld_ratio=df / drag,
        cl_a=df / q_dyn,
        cd_a=drag / q_dyn,
        cm=-0.15 - 0.002 * a2,
        cop_z=-0.22 - 0.001 * (a2 - 50.0),
        downforce_std_pct=1.2 if a2 > 56.0 else 0.25,
        drag_std_pct=1.0 if a2 > 56.0 else 0.20,
        downforce_drift_pct=0.4 if a2 > 56.0 else 0.10,
        drag_drift_pct=0.3 if a2 > 56.0 else 0.08,
        downforce_sem_N=sem_df,
        drag_sem_N=sem_dr,
        parts={
            "mainplane": {"downforce_N": 0.45 * df, "drag_N": 0.30 * drag},
            "flap1": {"downforce_N": 0.33 * df, "drag_N": 0.32 * drag},
            "flap2": {"downforce_N": 0.22 * df, "drag_N": 0.28 * drag},
            "endplate": {"downforce_N": 0.0, "drag_N": 0.10 * drag},
        },
        cell_count=2_100_000 if fid == "fast" else 8_500_000,
        yplus_mean=38.0 if fid == "fast" else 24.0,
        yplus_max=72.0 if fid == "fast" else 48.0,
    )


def test_store_nfs_safe_journal_and_dedup(tmp_path: Path) -> None:
    db_path = tmp_path / "study.db"
    with StudyStore(db_path) as store:
        assert store.journal_mode == "DELETE"
        store.ensure_study("s1", {"a": 1}, rapidwing_sha="abc", rapidfoam_sha="def")
        t1 = store.create_trial(
            study_name="s1",
            stage="explore",
            fidelity="fast",
            state="COMPLETE",
            sampler="sobol",
            params={"x": 1.0},
            design_hash="d1",
            provenance_hash="p1",
            feasible=True,
        )
        found = store.find_by_provenance("s1", "p1", stage="explore", fidelity="fast")
        assert found is not None and found.trial_id == t1.trial_id
        assert store.find_by_provenance("s1", "p1", stage="verify", fidelity="standard") is None


def test_pareto_hypervolume_and_top_k_selection() -> None:
    def _rec(tid: int, df: float, dr: float, hash_: str | None = None) -> TrialRecord:
        return TrialRecord(
            trial_id=tid,
            study_name="s",
            stage="explore",
            fidelity="fast",
            state="COMPLETE",
            sampler="sobol",
            params={"a": float(tid)},
            design_hash=hash_ or f"h{tid}",
            provenance_hash=f"p{tid}",
            feasible=True,
            downforce_N=df,
            drag_N=dr,
            ld_ratio=df / dr,
        )

    trials = [
        _rec(1, 100.0, 40.0),   # Pareto
        _rec(2, 130.0, 50.0),   # Pareto
        _rec(3, 120.0, 55.0),   # Dominated by trial 2
        _rec(4, 160.0, 70.0),   # Pareto
        _rec(5, 180.0, 95.0),   # Pareto
        _rec(6, 175.0, 100.0),  # Dominated by trial 5
    ]
    front = pareto_front(trials)
    assert [t.trial_id for t in front] == [1, 2, 4, 5]

    hv = compute_hypervolume_2d(
        [float(t.downforce_N) for t in trials],  # type: ignore[arg-type]
        [float(t.drag_N) for t in trials],       # type: ignore[arg-type]
        ref_downforce=50.0,
        ref_drag=120.0,
    )
    # Manual exact strips: (120-40)*(100-50) + (120-50)*(130-100) + (120-70)*(160-130) + (120-95)*(180-160)
    expected_hv = 80 * 50 + 70 * 30 + 50 * 30 + 25 * 20
    assert hv == pytest.approx(expected_hv, abs=1e-6)

    top3 = select_top_k_for_verification(trials, k_count=3, lap_time_drag_weight_k=2.0)
    assert len(top3) == 3
    assert 5 in {t.trial_id for t in top3}  # max DF extreme included

    # Verify rank correlation helper
    ver = [
        _rec(10 + i, float(t.downforce_N) * 1.05, float(t.drag_N) * 0.96, hash_=t.design_hash)  # type: ignore[arg-type]
        for i, t in enumerate(front)
    ]
    corr = fidelity_rank_correlation(front, ver)
    assert corr["n_pairs"] == 4
    assert corr["spearman_downforce"] == pytest.approx(1.0)
    assert corr["spearman_drag"] == pytest.approx(1.0)


def test_async_closed_loop_resume_verify_and_report(tmp_path: Path) -> None:
    base_study = StudyConfig.from_json(STUDY_PATH)
    opt_cfg = replace(
        base_study.optimization,
        sampler="qlognehvi",
        dispatch="async",
        max_concurrent=4,
        warmup_sobol_trials=10,
        n_trials=22,
    )
    cfd_cfg = replace(base_study.cfd, verify_top_k=3)
    study = replace(base_study, optimization=opt_cfg, cfd=cfd_cfg)

    run_dir = tmp_path / "opt_async"

    # Phase A: run first 12 trials (10 Sobol warmup + 2 active)
    with OptimizationDriver(
        study,
        run_dir,
        MockAsyncRunner(polls_to_finish=2),
        sampler="scipy",
        seed=7,
        poll_interval_s=0.0,
        case_builder_fn=_mock_case_builder,
        evaluator_fn=_mock_aero_evaluator,
    ) as drv1:
        part1 = drv1.run_exploration(n_trials=12)
        cfd_part1 = [t for t in part1 if t.state in ("COMPLETE", "CFD_FAILED")]
        assert len(cfd_part1) == 12
        warmup_feas = [t for t in cfd_part1[:10] if t.feasible]
        hv_warmup = compute_hypervolume_2d(
            [float(t.downforce_N) for t in warmup_feas if t.downforce_N is not None],
            [float(t.drag_N) for t in warmup_feas if t.drag_N is not None],
            ref_downforce=60.0,
            ref_drag=180.0,
        )

    # Phase B: resume from exact same SQLite DB up to 22 trials + Stage 2 verification
    with OptimizationDriver(
        study,
        run_dir,
        MockAsyncRunner(polls_to_finish=2),
        sampler="scipy",
        seed=7,
        poll_interval_s=0.0,
        case_builder_fn=_mock_case_builder,
        evaluator_fn=_mock_aero_evaluator,
    ) as drv2:
        all_exp = drv2.run_exploration(n_trials=22)
        cfd_all = [t for t in all_exp if t.state in ("COMPLETE", "CFD_FAILED")]
        assert len(cfd_all) == 22

        # Provenance hashes must be unique across all CFD trials (resumed cleanly with 0 duplicates)
        hashes = [t.provenance_hash for t in cfd_all]
        assert len(hashes) == len(set(hashes))

        all_feas = [t for t in cfd_all if t.feasible]
        assert len(all_feas) >= 12
        hv_final = compute_hypervolume_2d(
            [float(t.downforce_N) for t in all_feas if t.downforce_N is not None],
            [float(t.drag_N) for t in all_feas if t.drag_N is not None],
            ref_downforce=60.0,
            ref_drag=180.0,
        )
        assert hv_final >= hv_warmup

        # Stage 2 verification promotion (fast -> standard)
        ver_trials, corr = drv2.run_verification()
        assert len(ver_trials) == 3
        assert corr["n_pairs"] == 3
        assert corr["spearman_downforce"] is not None and float(corr["spearman_downforce"]) >= 0.99

    # Phase C: generate Pareto report + iso-lap-time SVG + winner STLs
    summary = generate_study_report(study, run_dir, export_winners=True, export_step=False)
    assert summary["pareto_count"] >= 2
    assert summary["verify_feasible_count"] == 3
    for key in ("all_trials_csv", "pareto_csv", "pareto_svg", "report_md"):
        p = Path(summary["files"][key])
        assert p.is_file() and p.stat().st_size > 0
    assert "<svg" in Path(summary["files"]["pareto_svg"]).read_text(encoding="utf-8")
    assert len(summary["winners"]) == 3
    for w in summary["winners"]:
        assert set(w["stl_files"].keys()) == {"mainplane", "flap1", "flap2", "endplate"}


def test_sync_batch_dispatch_with_hidden_constraints(tmp_path: Path) -> None:
    base_study = StudyConfig.from_json(STUDY_PATH)
    opt_cfg = replace(
        base_study.optimization,
        dispatch="sync",
        max_concurrent=3,
        warmup_sobol_trials=6,
        n_trials=12,
    )
    study = replace(base_study, optimization=opt_cfg)

    with OptimizationDriver(
        study,
        tmp_path / "opt_sync",
        MockAsyncRunner(polls_to_finish=1),
        sampler="scipy",
        seed=11,
        poll_interval_s=0.0,
        case_builder_fn=_mock_case_builder,
        evaluator_fn=_mock_aero_evaluator,
    ) as drv:
        # Pre-seed one hidden-constraint CFD failure so feasibility surrogate is exercised
        drv.store.create_trial(
            study_name=study.study_name,
            stage="explore",
            fidelity="fast",
            state="CFD_FAILED",
            sampler="sobol",
            params={
                "mainplane.aoa_deg": 12.0,
                "flap1.aoa_deg": 38.0,
                "flap1.slot_gap": 0.012,
                "flap1.slot_overlap": 0.010,
                "flap2.aoa_deg": 67.0,
                "flap2.slot_gap": 0.009,
                "flap2.slot_overlap": 0.008,
                "gurney.height_mm": 10.0,
            },
            design_hash="seeded_fail",
            provenance_hash="seeded_fail_prov",
            feasible=False,
            infeasible_reason="solver_diverged",
        )
        trials = drv.run_exploration(n_trials=12)
        cfd_trials = [t for t in trials if t.state in ("COMPLETE", "CFD_FAILED")]
        assert len(cfd_trials) == 12
        assert any(t.state == "CFD_FAILED" for t in cfd_trials)
        assert sum(1 for t in cfd_trials if t.state == "COMPLETE") >= 8


@pytest.mark.skipif(not botorch_available(), reason="Optional [bo] botorch/torch extra not installed")
def test_botorch_qlognehvi_proposer_with_sem_and_feasibility_gp() -> None:
    study = StudyConfig.from_json(STUDY_PATH)
    codec = DesignSpaceCodec(study.design_space)
    proposer = BoTorchQLogNEHVIProposer(seed=42, num_restarts=2, raw_samples=32)

    history = []
    for i in range(6):
        p = {k: lo + (hi - lo) * ((i + 1) / 7.0) for k, (lo, hi) in study.design_space.items()}
        history.append(
            TrialRecord(
                trial_id=i + 1,
                study_name=study.study_name,
                stage="explore",
                fidelity="fast",
                state="COMPLETE" if i < 5 else "CFD_FAILED",
                sampler="sobol",
                params=p,
                design_hash=f"d{i}",
                provenance_hash=f"p{i}",
                feasible=(i < 5),
                downforce_N=140.0 + 10.0 * i if i < 5 else None,
                drag_N=55.0 + 4.0 * i if i < 5 else None,
                downforce_sem_N=1.2 if i < 5 else None,
                drag_sem_N=0.4 if i < 5 else None,
            )
        )
    cands = proposer.propose(study, codec, history, [], n_candidates=2)
    assert len(cands) == 2


@pytest.mark.skipif(not optuna_available(), reason="Optional [hpc] optuna extra not installed")
def test_optuna_proposer_with_hidden_constraints() -> None:
    study = StudyConfig.from_json(STUDY_PATH)
    codec = DesignSpaceCodec(study.design_space)
    proposer = OptunaProposer(seed=42)
    history = [
        TrialRecord(
            trial_id=i + 1,
            study_name=study.study_name,
            stage="explore",
            fidelity="fast",
            state="COMPLETE" if i < 5 else "CFD_FAILED",
            sampler="sobol",
            params={k: lo + (hi - lo) * ((i + 1) / 7.0) for k, (lo, hi) in study.design_space.items()},
            design_hash=f"d{i}",
            provenance_hash=f"p{i}",
            feasible=(i < 5),
            downforce_N=140.0 + 10.0 * i if i < 5 else None,
            drag_N=55.0 + 4.0 * i if i < 5 else None,
        )
        for i in range(6)
    ]
    cands = proposer.propose(study, codec, history, [], n_candidates=2)
    assert len(cands) == 2


@pytest.mark.skipif(not optuna_available(), reason="Optional [hpc] optuna extra not installed")
def test_optuna_proposer_learns_from_history() -> None:
    # Regression: the proposer used NSGA-II, rebuilt from the store on every call. Rebuilt
    # trials carry no generation, so NSGA-II stayed in its random first generation (population
    # 50) and a 48-trial study never optimized. The sampler must model past results.
    import optuna

    assert isinstance(OptunaProposer.build_sampler(seed=0), optuna.samplers.TPESampler)

    study = StudyConfig.from_json(STUDY_PATH)
    codec = DesignSpaceCodec(study.design_space)
    first = codec.keys[0]
    lo, hi = study.design_space[first]
    rng = np.random.default_rng(0)
    history = []
    for i in range(30):
        u = rng.uniform(0.0, 1.0, size=codec.dim)
        params = codec.decode(u)
        x = (params[first] - lo) / (hi - lo)
        # Raising the first parameter adds downforce at no drag cost: the front is at x = 1.
        history.append(
            TrialRecord(
                trial_id=i + 1,
                study_name=study.study_name,
                stage="explore",
                fidelity="fast",
                state="COMPLETE",
                sampler="sobol",
                params=params,
                design_hash=f"d{i}",
                provenance_hash=f"p{i}",
                feasible=True,
                downforce_N=200.0 + 200.0 * x,
                drag_N=80.0,
            )
        )
    cands = OptunaProposer(seed=1).propose(study, codec, history, [], n_candidates=8)
    assert cands
    mean_x = float(np.mean([(c[first] - lo) / (hi - lo) for c in cands]))
    assert mean_x > 0.6, f"proposals ignore the history (mean normalised {first} = {mean_x:.2f})"


# ---------------------------------------------------------------------------
# Resume after an interruption while CFD jobs are still in flight
# ---------------------------------------------------------------------------


class _Interrupted(Exception):
    """Stands in for Ctrl+C / a dropped SSH session while jobs are running."""


class _InterruptingRunner(MockAsyncRunner):
    """Submits normally, then 'crashes' the driver on the first poll."""

    def poll(self, handle: RunHandle) -> RunResult | None:
        raise _Interrupted


class _ReattachingRunner(MockAsyncRunner):
    """Mock SLURM-like backend whose jobs outlive the submitting process."""

    def __init__(self) -> None:
        super().__init__(polls_to_finish=2)
        self.reattached: list[str] = []

    def reattach(self, case_dir: str | Path, job_id: str) -> RunHandle:
        self.reattached.append(job_id)
        self._remaining[job_id] = 2  # still running for one more poll
        return RunHandle(case_dir=Path(case_dir), job_id=job_id, backend="mock")


def _small_async_study() -> StudyConfig:
    base = StudyConfig.from_json(STUDY_PATH)
    opt = replace(
        base.optimization,
        dispatch="async",
        max_concurrent=4,
        warmup_sobol_trials=4,
        n_trials=6,
    )
    return replace(base, optimization=opt)


def _driver(study: StudyConfig, run_dir: Path, runner: CaseRunner, evaluator=_mock_aero_evaluator):
    return OptimizationDriver(
        study,
        run_dir,
        runner,
        sampler="scipy",
        seed=11,
        poll_interval_s=0.0,
        case_builder_fn=_mock_case_builder,
        evaluator_fn=evaluator,
    )


def _interrupt_with_jobs_in_flight(study: StudyConfig, run_dir: Path) -> list[TrialRecord]:
    with _driver(study, run_dir, _InterruptingRunner()) as drv:
        with pytest.raises(_Interrupted):
            drv.run_exploration()
        orphans = drv.store.list_trials(study.study_name, stage="explore", states=("RUNNING",))
    assert len(orphans) == 4  # max_concurrent jobs were in flight
    return orphans


def test_resume_reattaches_running_jobs_instead_of_stranding_them(tmp_path: Path) -> None:
    study = _small_async_study()
    run_dir = tmp_path / "resume_reattach"
    orphans = _interrupt_with_jobs_in_flight(study, run_dir)

    runner = _ReattachingRunner()
    with _driver(study, run_dir, runner) as drv:
        trials = drv.run_exploration()

    assert sorted(runner.reattached) == sorted(o.job_id for o in orphans)
    by_id = {t.trial_id: t for t in trials}
    # Interrupted trials got their real results instead of staying RUNNING forever
    for o in orphans:
        assert by_id[o.trial_id].state in ("COMPLETE", "CFD_FAILED")
    assert not [t for t in trials if t.state in ("PENDING", "RUNNING")]
    cfd = [t for t in trials if t.state in ("COMPLETE", "CFD_FAILED")]
    assert len(cfd) == study.optimization.n_trials
    hashes = [t.provenance_hash for t in cfd]
    assert len(hashes) == len(set(hashes))


def test_resume_without_reattach_records_finished_cases_and_retries_dead_ones(tmp_path: Path) -> None:
    study = _small_async_study()
    run_dir = tmp_path / "resume_local"
    orphans = _interrupt_with_jobs_in_flight(study, run_dir)

    # Two jobs finished before the crash, two were killed mid-run (no results on disk)
    finished_ids = {orphans[0].trial_id, orphans[1].trial_id}
    killed_ids = {orphans[2].trial_id, orphans[3].trial_id}
    killed_dirs = {str(Path(o.case_dir)) for o in orphans[2:]}

    def evaluator(case_dir: Path, s: StudyConfig) -> TrialResult:
        if str(Path(case_dir)) in killed_dirs:
            # Run was killed mid-way: RapidFOAM reports no usable data
            return TrialResult(
                case_dir=str(case_dir),
                case_name=case_dir.name,
                status="no_data",
                usable=False,
                feasible=False,
                infeasible_reason="unusable_case(status=no_data)",
            )
        return _mock_aero_evaluator(case_dir, s)

    # A stale PENDING row (crash between create_trial and submit) must not block anything
    with StudyStore(run_dir / "study.db") as store:
        stale = store.create_trial(
            study_name=study.study_name,
            stage="explore",
            fidelity="fast",
            state="PENDING",
            sampler="sobol",
            params={"mainplane.aoa_deg": 5.0},
            design_hash="stale",
            provenance_hash="stale",
        )

    # Default CaseRunner.reattach() returns None, like LocalRunner
    with _driver(study, run_dir, MockAsyncRunner(polls_to_finish=2), evaluator) as drv:
        trials = drv.run_exploration()

    ids = {t.trial_id for t in trials}
    assert finished_ids <= ids  # finished-before-crash results were kept
    assert not (killed_ids & ids)  # killed runs were discarded, not marked infeasible
    assert stale.trial_id not in ids
    assert not [t for t in trials if t.state in ("PENDING", "RUNNING")]
    cfd = [t for t in trials if t.state in ("COMPLETE", "CFD_FAILED")]
    assert len(cfd) == study.optimization.n_trials  # discarded slots were refilled


def test_slurm_runners_reattach_handles(tmp_path: Path) -> None:
    case = tmp_path / "exp_0007_fast" / "case"
    h = SlurmRunner().reattach(case, "12345")
    assert (h.job_id, h.backend, h.case_dir) == ("12345", "slurm", case.resolve())

    ssh = SshSlurmRunner(object(), remote_cases_root="/work/rw_runs/")
    h2 = ssh.reattach(case, "678")
    assert h2.backend == "ssh_slurm"
    assert h2.remote_case_dir == "/work/rw_runs/exp_0007_fast/case"


def test_case_build_failure_is_recorded_and_study_continues(tmp_path: Path) -> None:
    """A design whose STL fails the pre-CFD mesh gate must not stop the whole study."""
    study = _small_async_study()
    calls = {"n": 0}

    def flaky_builder(design, s, trial_dir, fidelity, reconstruct):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("Generated STL for 'flap1' has near-collinear triangles")
        return _mock_case_builder(design, s, trial_dir, fidelity, reconstruct)

    with OptimizationDriver(
        study,
        tmp_path / "flaky",
        MockAsyncRunner(polls_to_finish=2),
        sampler="scipy",
        seed=3,
        poll_interval_s=0.0,
        case_builder_fn=flaky_builder,
        evaluator_fn=_mock_aero_evaluator,
    ) as drv:
        trials = drv.run_exploration()

    failed = [t for t in trials if (t.infeasible_reason or "").startswith("case_build_error")]
    assert len(failed) == 1 and failed[0].state == "GEO_INFEASIBLE"
    assert not [t for t in trials if t.state in ("PENDING", "RUNNING")]
    assert len([t for t in trials if t.state in ("COMPLETE", "CFD_FAILED")]) == study.optimization.n_trials


def _verify_study() -> StudyConfig:
    study = _small_async_study()
    return replace(
        study,
        cfd=replace(study.cfd, verify_top_k=3),
        optimization=replace(study.optimization, max_concurrent=2),
    )


def _driver_at_commit(study: StudyConfig, run_dir: Path, runner: CaseRunner, sha: str):
    drv = _driver(study, run_dir, runner)
    drv.rw_sha = sha  # what detect_repo_shas() returns after a new commit is checked out
    return drv


def test_verify_resumed_on_a_new_commit_is_not_repeated(tmp_path: Path) -> None:
    """Restarting after `git pull` re-verified every design (~1 day each at standard)."""
    study = _verify_study()
    run_dir = tmp_path / "verify_new_commit"
    with _driver_at_commit(study, run_dir, MockAsyncRunner(polls_to_finish=1), "aaaa") as drv:
        drv.run_exploration()
    with _driver_at_commit(study, run_dir, _InterruptingRunner(), "aaaa") as drv:
        with pytest.raises(_Interrupted):
            drv.run_verification()
        orphans = drv.store.list_trials(study.study_name, stage="verify", states=("RUNNING",))
    assert len(orphans) == 2

    runner = _ReattachingRunner()
    runner._counter = 1000
    with _driver_at_commit(study, run_dir, runner, "bbbb") as drv:
        verify, _ = drv.run_verification()
    assert sorted(runner.reattached) == sorted(o.job_id for o in orphans)
    designs = [t.design_hash for t in verify]
    assert len(designs) == len(set(designs)) >= len(orphans)  # orphans finished, none resubmitted
    assert all(t.state == "COMPLETE" for t in verify)

    # Another commit later: nothing is re-run at all.
    with _driver_at_commit(study, run_dir, MockAsyncRunner(polls_to_finish=1), "cccc") as drv:
        again, _ = drv.run_verification()
    assert [t.trial_id for t in again] == [t.trial_id for t in verify]


def test_verify_reruns_when_cfd_setup_changes(tmp_path: Path) -> None:
    study = _verify_study()
    run_dir = tmp_path / "verify_new_setup"
    with _driver_at_commit(study, run_dir, MockAsyncRunner(polls_to_finish=1), "aaaa") as drv:
        drv.run_exploration()
        first, _ = drv.run_verification()

    faster = replace(study, cfd=replace(study.cfd, velocity=study.cfd.velocity + 5.0))
    with _driver_at_commit(faster, run_dir, MockAsyncRunner(polls_to_finish=1), "aaaa") as drv:
        second, _ = drv.run_verification()
    assert len(second) == 2 * len(first)  # a real setup change still forces new runs


def test_find_same_setup_rules_and_legacy_database(tmp_path: Path) -> None:
    import sqlite3

    db = tmp_path / "legacy.db"
    with StudyStore(db):
        pass
    # Simulate a database written before setup_hash existed.
    with sqlite3.connect(db) as conn:
        conn.execute("ALTER TABLE trials DROP COLUMN setup_hash")
        conn.execute("DROP INDEX IF EXISTS idx_trials_design")
        conn.execute("INSERT INTO studies VALUES ('s', '{}', 'a', 'b', 0)")
        conn.execute(
            "INSERT INTO trials (study_name, stage, fidelity, state, sampler, params_json, design_hash,"
            " provenance_hash, created_at, updated_at) VALUES"
            " ('s', 'verify', 'standard', 'RUNNING', 'x', '{}', 'D1', 'P_old', 0, 0)"
        )

    with StudyStore(db) as store:  # migrates: adds the column, old row has NULL
        legacy = store.find_same_setup("s", stage="verify", fidelity="standard", design_hash="D1", setup_hash="S1")
        assert legacy is not None and legacy.setup_hash is None
        assert store.find_same_setup("s", stage="verify", fidelity="fast", design_hash="D1", setup_hash="S1") is None

        kw = dict(study_name="s", stage="verify", fidelity="standard", sampler="x", params={})
        store.create_trial(state="CFD_FAILED", design_hash="D2", provenance_hash="P1", setup_hash="S2", **kw)
        assert (
            store.find_same_setup("s", stage="verify", fidelity="standard", design_hash="D2", setup_hash="S2")
            is None
        )

        done = store.create_trial(state="COMPLETE", design_hash="D3", provenance_hash="P2", setup_hash="S3", **kw)
        found = store.find_same_setup("s", stage="verify", fidelity="standard", design_hash="D3", setup_hash="S3")
        assert found is not None and found.trial_id == done.trial_id
        assert (
            store.find_same_setup("s", stage="verify", fidelity="standard", design_hash="D3", setup_hash="other")
            is None
        )
        assert store.journal_mode == "DELETE"


def _bulky_case_builder(design, study, trial_dir, fidelity, reconstruct):
    """Mock case with the files a real finished RapidFOAM case leaves behind."""
    case_dir = _mock_case_builder(design, study, trial_dir, fidelity, reconstruct)
    (case_dir / "case_config.json").write_text("{}", encoding="utf-8")
    for rel in ("constant/polyMesh", "constant/triSurface", "meshDiagnostics/processor0_0",
                "processor0", "postProcessing/forces/0"):
        (case_dir / rel).mkdir(parents=True, exist_ok=True)
        (case_dir / rel / "data").write_text("x", encoding="utf-8")
    (case_dir / "log.simpleFoam").write_text("log", encoding="utf-8")
    return case_dir


def _evaluator_failing_trial_3(case_dir: Path, study: StudyConfig) -> TrialResult:
    if case_dir.parent.name.startswith("exp_0003"):
        return TrialResult(
            case_dir=str(case_dir), case_name=case_dir.name, status="diverged",
            usable=False, feasible=False, infeasible_reason="solver_diverged",
        )
    return _mock_aero_evaluator(case_dir, study)


def _run_prune_study(tmp_path: Path, keep: str) -> list[TrialRecord]:
    study = _verify_study()
    study = replace(study, optimization=replace(study.optimization, keep_after_eval=keep))
    with OptimizationDriver(
        study, tmp_path / keep, MockAsyncRunner(polls_to_finish=1), sampler="scipy", seed=5,
        poll_interval_s=0.0, case_builder_fn=_bulky_case_builder,
        evaluator_fn=_evaluator_failing_trial_3,
    ) as drv:
        drv.run_exploration()
        drv.run_verification()
        return drv.store.list_trials(study.study_name)


def test_finished_exploration_trials_keep_results_only(tmp_path: Path) -> None:
    trials = _run_prune_study(tmp_path, "results")
    explore = [t for t in trials if t.stage == "explore" and t.case_dir]
    verify = [t for t in trials if t.stage == "verify"]
    assert verify and any(t.state == "CFD_FAILED" for t in explore)
    for t in explore:
        case = Path(t.case_dir)
        # Results and small inputs always stay.
        assert (case / "postProcessing/forces/0/data").is_file()
        assert (case / "log.simpleFoam").is_file() and (case / "constant/triSurface").is_dir()
        pruned = t.state == "COMPLETE"
        assert (case / "constant/polyMesh").exists() is not pruned, t
        assert (case / "meshDiagnostics/processor0_0/data").is_file()  # only the mesh goes
        assert (case / "processor0/data").is_file()
    for t in verify:  # verification cases keep their mesh for post-processing
        assert (Path(t.case_dir) / "constant/polyMesh").is_dir()


def test_keep_after_eval_all_keeps_every_mesh(tmp_path: Path) -> None:
    trials = _run_prune_study(tmp_path, "all")
    assert all((Path(t.case_dir) / "constant/polyMesh").is_dir() for t in trials if t.case_dir)


def test_keep_after_eval_parsing_and_hash_independence() -> None:
    from rapidwing.optimize.store import compute_provenance_hash, compute_setup_hash

    base = StudyConfig.from_json(STUDY_PATH)
    assert base.optimization.keep_after_eval == "results"
    raw = json.loads(STUDY_PATH.read_text(encoding="utf-8"))
    raw["optimization"]["keep_after_eval"] = "ALL"
    kept = StudyConfig.from_dict(raw)
    assert kept.optimization.keep_after_eval == "all"
    assert StudyConfig.from_dict(kept.to_dict()).optimization.keep_after_eval == "all"
    raw["optimization"]["keep_after_eval"] = "mesh"
    with pytest.raises(ValueError, match="keep_after_eval"):
        StudyConfig.from_dict(raw)

    # Disk housekeeping must not make finished trials look like a different setup.
    design = base.build_design({})
    assert compute_setup_hash(design, base.cfd, fidelity="fast") == compute_setup_hash(
        design, kept.cfd, fidelity="fast"
    )
    assert compute_provenance_hash(design, base.cfd, fidelity="fast", rapidwing_sha="a", rapidfoam_sha="b") == (
        compute_provenance_hash(design, kept.cfd, fidelity="fast", rapidwing_sha="a", rapidfoam_sha="b")
    )


class _ResubmittingRunner(MockAsyncRunner):
    """Moves each job to a new id on its first poll, as the SLURM runners do after a node failure."""

    def poll(self, handle: RunHandle) -> RunResult | None:
        if not handle.job_id.endswith("_retry"):
            handle.job_id += "_retry"
            handle.attempts += 1
            return None
        return super().poll(handle)


def test_resubmitted_job_id_is_stored(tmp_path: Path) -> None:
    study = _small_async_study()
    with _driver(study, tmp_path / "resub", _ResubmittingRunner()) as drv:
        trials = drv.run_exploration()
    ran = [t for t in trials if t.job_id]
    assert ran and all(t.job_id.endswith("_retry") for t in ran)


def test_exploration_stops_when_no_design_can_be_submitted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("rapidwing.optimize.driver._MAX_FRUITLESS_ROUNDS", 2)
    base = _small_async_study()
    study = replace(base, constraints=replace(base.constraints, min_slot_gap_m=0.5))
    with _driver(study, tmp_path / "impossible", MockAsyncRunner()) as drv:
        with pytest.raises(RuntimeError, match="No design could be submitted.*slot_gap"):
            drv.run_exploration()


@pytest.mark.skipif(not optuna_available(), reason="Optional optuna extra not installed")
def test_optuna_proposes_new_designs_while_others_run(tmp_path: Path) -> None:
    study = _small_async_study()
    codec = DesignSpaceCodec(study.design_space)
    proposer = OptunaProposer(seed=1)
    first = proposer.propose(study, codec, [], [], 1)
    with StudyStore(tmp_path / "study.db") as store:
        store.ensure_study(study.study_name, {}, rapidwing_sha="a", rapidfoam_sha="b")
        running = store.create_trial(
            study_name=study.study_name, stage="explore", fidelity="fast", state="RUNNING",
            sampler="optuna", params=first[0], design_hash="d", provenance_hash="p",
        )
    assert proposer.propose(study, codec, [], [running], 1) != first


def test_multipoint_uses_the_nominal_fidelity_and_is_reported(tmp_path: Path) -> None:
    study = _small_async_study()
    run_dir = tmp_path / "mp"
    with _driver(study, run_dir, MockAsyncRunner()) as drv:
        drv.run_exploration()
        reports = drv.run_multipoint_verification(top_k=2)  # no verified trials: nominals are fast
        off = drv.store.list_trials(study.study_name, stage="multipoint_drs")
    assert off and {t.fidelity for t in off} == {study.cfd.explore_fidelity}

    summary = generate_study_report(study, run_dir, export_winners=False)
    by_id = {r["off_design_trial_id"]: r for r in summary["multipoint"]}
    assert set(by_id) == {r["off_design_trial_id"] for r in reports}
    for r in reports:
        assert by_id[r["off_design_trial_id"]]["nominal_trial_id"] == r["nominal_trial_id"]
        assert by_id[r["off_design_trial_id"]]["drag_reduction_pct"] == r["drag_reduction_pct"]
    assert "## Off-Design Check" in (run_dir / "report" / "report.md").read_text(encoding="utf-8")


class _LosingRunner(MockAsyncRunner):
    """SLURM-like backend: chosen jobs (by submission number) end without finishing."""

    def __init__(self, lost: dict[int, tuple[str, int | None]] | None = None, *, lose_all: bool = False) -> None:
        super().__init__(polls_to_finish=2)
        self.lost = lost or {}
        self.lose_all = lose_all

    def poll(self, handle: RunHandle) -> RunResult | None:
        res = super().poll(handle)
        number = int(handle.job_id.removeprefix("mock_"))
        if res is not None and (self.lose_all or number in self.lost):
            res.state, res.exit_code = self.lost.get(number, ("CANCELLED by 1234", 0))
        return res


def _incomplete_result(case_dir: Path) -> TrialResult:
    """What a run stopped halfway gives: RapidFOAM calls it usable because it has forces."""
    return TrialResult(
        case_dir=str(case_dir), case_name=case_dir.name, status="incomplete", usable=True,
        feasible=False, infeasible_reason="incomplete_run(status=incomplete)", downforce_N=50.0, drag_N=90.0,
    )


def _evaluator_incomplete(*trial_ids: int):
    names = {f"exp_{i:04d}_fast" for i in trial_ids}

    def evaluate(case_dir: Path, study: StudyConfig) -> TrialResult:
        if case_dir.parent.name in names:
            return _incomplete_result(case_dir)
        return _mock_aero_evaluator(case_dir, study)

    return evaluate


@pytest.mark.parametrize(
    ("state", "exit_code", "lost"),
    [
        ("CANCELLED", 0, True),
        ("CANCELLED by 1234", 0, True),
        ("NODE_FAIL", 1, True),
        ("BOOT_FAIL", None, True),
        ("PREEMPTED", 0, True),
        ("FAILED", 132, True),  # SIGILL: the node lacks an instruction set, whatever the design
        ("FAILED", 1, False),
        ("COMPLETED", 0, False),
        ("TIMEOUT", 0, False),
        ("OUT_OF_MEMORY", 0, False),
    ],
)
def test_job_was_lost(state: str, exit_code: int | None, lost: bool) -> None:
    assert job_was_lost(state, exit_code) is lost


def test_lost_jobs_are_not_bad_designs(tmp_path: Path) -> None:
    """A cancelled job or a dead node says nothing about the wing: it must not train the optimizer
    or use up a trial."""
    study = _small_async_study()
    runner = _LosingRunner({1: ("CANCELLED by 1234", 0), 3: ("NODE_FAIL", 1), 4: ("FAILED", 132)})
    run_dir = tmp_path / "lost"
    seen: list[TrialRecord] = []
    with _driver(study, run_dir, runner, _evaluator_incomplete(1, 3, 4)) as drv:
        propose = drv.active_proposer.propose
        drv.active_proposer.propose = lambda s, c, hist, run, n: (seen.extend(hist), propose(s, c, hist, run, n))[1]
        trials = drv.run_exploration()

    by_id = {t.trial_id: t for t in trials}
    assert {i: by_id[i].infeasible_reason for i in (1, 3, 4)} == {
        1: "job_cancelled", 3: "job_node_fail", 4: "job_failed(exit 132)",
    }
    for i in (1, 3, 4):
        assert (by_id[i].state, by_id[i].feasible, by_id[i].downforce_N) == ("JOB_LOST", None, None)
        assert by_id[i].job_id  # kept, so the job can still be looked up
    # The lost slots were refilled, and no proposer was shown a lost design.
    assert len([t for t in trials if t.state in ("COMPLETE", "CFD_FAILED")]) == study.optimization.n_trials
    assert seen and not {1, 3, 4} & {t.trial_id for t in seen}

    summary = generate_study_report(study, run_dir, export_winners=False)
    assert summary["explore_job_lost_count"] == 3
    assert summary["explore_feasible_count"] + summary["explore_cfd_failed_count"] == study.optimization.n_trials
    assert "3 job(s) lost" in (run_dir / "report" / "report.md").read_text(encoding="utf-8")


def test_job_cancelled_after_the_solver_finished_keeps_its_result(tmp_path: Path) -> None:
    study = _small_async_study()
    with _driver(study, tmp_path / "late", _LosingRunner({1: ("CANCELLED", 0)})) as drv:
        trials = drv.run_exploration()
    assert trials[0].state in ("COMPLETE", "CFD_FAILED") and trials[0].infeasible_reason != "job_cancelled"
    assert not [t for t in trials if t.state == "JOB_LOST"]


def test_a_run_that_really_failed_is_still_a_failed_design(tmp_path: Path) -> None:
    study = _small_async_study()
    runner = _LosingRunner({1: ("FAILED", 1), 2: ("TIMEOUT", 0)})
    with _driver(study, tmp_path / "failed", runner, _evaluator_incomplete(1, 2)) as drv:
        trials = drv.run_exploration()
    assert [t.state for t in trials[:2]] == ["CFD_FAILED", "CFD_FAILED"]
    assert len(trials) == study.optimization.n_trials


def test_exploration_stops_when_every_job_is_lost_and_can_resume(tmp_path: Path) -> None:
    """Cancelling all jobs must stop the study, not make it submit replacements for ever."""
    study = _small_async_study()
    run_dir = tmp_path / "all_lost"
    runner = _LosingRunner(lose_all=True)
    with _driver(study, run_dir, runner, lambda case_dir, _s: _incomplete_result(case_dir)) as drv:
        with pytest.raises(RuntimeError, match="jobs in a row.*job_cancelled"):
            drv.run_exploration()
        rows = drv.store.list_trials(study.study_name)
    assert rows and {t.state for t in rows} == {"JOB_LOST"}  # nothing left running
    assert len(rows) < 2 * study.optimization.max_concurrent

    with _driver(study, run_dir, MockAsyncRunner()) as drv:
        trials = drv.run_exploration()
    assert len([t for t in trials if t.state in ("COMPLETE", "CFD_FAILED")]) == study.optimization.n_trials


def test_lost_verification_runs_again_on_restart(tmp_path: Path) -> None:
    study = _verify_study()
    run_dir = tmp_path / "ver_lost"
    with _driver(study, run_dir, MockAsyncRunner()) as drv:
        drv.run_exploration()

    def incomplete(case_dir: Path, _s: StudyConfig) -> TrialResult:
        return _incomplete_result(case_dir)

    with _driver(study, run_dir, _LosingRunner(lose_all=True), incomplete) as drv:
        first, _corr = drv.run_verification()
    assert first and {t.state for t in first} == {"JOB_LOST"}

    with _driver(study, run_dir, MockAsyncRunner()) as drv:
        second, _corr = drv.run_verification()
    done = [t for t in second if t.state in ("COMPLETE", "CFD_FAILED")]
    assert {t.design_hash for t in done} == {t.design_hash for t in first}


def test_interrupted_local_run_with_partial_forces_is_retried(tmp_path: Path) -> None:
    study = _small_async_study()
    run_dir = tmp_path / "partial"
    killed = _interrupt_with_jobs_in_flight(study, run_dir)[0]
    # MockAsyncRunner cannot re-attach, like LocalRunner
    with _driver(study, run_dir, MockAsyncRunner(), _evaluator_incomplete(killed.trial_id)) as drv:
        trials = drv.run_exploration()
    assert killed.trial_id not in {t.trial_id for t in trials}
