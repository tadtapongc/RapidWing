"""Closed-loop multi-objective optimization driver: Sobol -> BoTorch qLogNEHVI / Optuna / SciPy."""

from __future__ import annotations

import logging
import math
import time
import warnings
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Callable, Sequence

import numpy as np
from scipy.interpolate import RBFInterpolator
from scipy.stats.qmc import Sobol

from rapidwing.cad.stl_builder import export_wing_stls
from rapidwing.cfd.evaluator import TrialResult, evaluate_trial
from rapidwing.cfd.rapidfoam_adapter import generate_case
from rapidwing.cfd.runner import CaseRunner, RunHandle, job_was_lost
from rapidwing.geometry.constraints import validate_wing_geometry
from rapidwing.geometry.wing import build_wing_geometry
from rapidwing.optimize.container import WORKER as CONTAINER_WORKER
from rapidwing.optimize.container import ContainerEnv, record_to_json
from rapidwing.optimize.objectives import (
    compute_hypervolume_2d,
    fidelity_rank_correlation,
    pareto_front,
    select_top_k_for_verification,
)
from rapidwing.optimize.store import (
    StudyStore,
    TrialRecord,
    compute_provenance_hash,
    compute_setup_hash,
    detect_repo_shas,
)
from rapidwing.schema import StudyConfig, WingDesign

log = logging.getLogger(__name__)


def botorch_available() -> bool:
    try:
        import botorch  # noqa: F401
        import torch  # noqa: F401
        return True
    except ImportError:
        return False


def optuna_available() -> bool:
    try:
        import optuna  # noqa: F401
        return True
    except ImportError:
        return False


class DesignSpaceCodec:
    """Bijective normalization between physical ``design_space`` dicts and ``[0, 1]^D``."""

    def __init__(self, design_space: dict[str, tuple[float, float]]) -> None:
        self.keys = sorted(design_space.keys())
        self.lo = np.array([design_space[k][0] for k in self.keys], dtype=float)
        self.hi = np.array([design_space[k][1] for k in self.keys], dtype=float)
        self.span = np.maximum(self.hi - self.lo, 1e-12)

    @property
    def dim(self) -> int:
        return len(self.keys)

    def encode(self, params: dict[str, float]) -> np.ndarray:
        vec = np.array([float(params[k]) for k in self.keys], dtype=float)
        return np.clip((vec - self.lo) / self.span, 0.0, 1.0)

    def decode(self, u: np.ndarray) -> dict[str, float]:
        clipped = np.clip(np.asarray(u, dtype=float), 0.0, 1.0)
        phys = self.lo + clipped * self.span
        return {k: float(v) for k, v in zip(self.keys, phys)}


def resolve_ref_point(
    study: StudyConfig,
    feasible_trials: Sequence[TrialRecord],
) -> tuple[float, float]:
    """Resolve ``(ref_downforce_N, ref_drag_N)`` from config or feasible-trial nadir."""
    rp = study.optimization.ref_point
    if rp and "downforce_N" in rp and "drag_N" in rp:
        return float(rp["downforce_N"]), float(rp["drag_N"])

    dfs = [float(t.downforce_N) for t in feasible_trials if t.downforce_N is not None]
    drs = [float(t.drag_N) for t in feasible_trials if t.drag_N is not None]
    if not dfs or not drs:
        ref_df = float(study.optimization.min_downforce_N or 0.0) * 0.5
        return ref_df, 200.0

    df_span = max(max(dfs) - min(dfs), 10.0)
    dr_span = max(max(drs) - min(drs), 5.0)
    ref_df = min(dfs) - 0.15 * df_span
    if study.optimization.min_downforce_N is not None:
        ref_df = min(ref_df, 0.85 * float(study.optimization.min_downforce_N))
    ref_dr = max(drs) + 0.15 * dr_span
    return ref_df, ref_dr


def _check_geometry_valid(
    study: StudyConfig,
    params: dict[str, float],
) -> tuple[bool, str | None, dict[str, float]]:
    """Run <10 ms geometry + FSAE constraints check."""
    try:
        design = study.build_design(params)
        geom = build_wing_geometry(design)
        res = validate_wing_geometry(geom, study.constraints)
        return res.valid, (None if res.valid else res.summary), res.metrics
    except Exception as exc:
        return False, str(exc), {}


class CandidateProposer(ABC):
    """Base interface for multi-objective candidate proposers."""

    name: str = "base"

    @abstractmethod
    def propose(
        self,
        study: StudyConfig,
        codec: DesignSpaceCodec,
        history: Sequence[TrialRecord],
        running: Sequence[TrialRecord],
        n_candidates: int,
    ) -> list[dict[str, float]]:
        """Propose ``n_candidates`` physical parameter dicts."""


class SobolProposer(CandidateProposer):
    """Scrambled Sobol QMC warmup proposer."""

    name = "sobol"

    def __init__(self, seed: int = 42) -> None:
        self.seed = seed
        self._offset = 0

    def propose(
        self,
        study: StudyConfig,
        codec: DesignSpaceCodec,
        history: Sequence[TrialRecord],
        running: Sequence[TrialRecord],
        n_candidates: int,
    ) -> list[dict[str, float]]:
        # Advance past already-seen trials so resumed runs stay space-filling
        start = max(self._offset, len(history) + len(running))
        n_gen = max(n_candidates * 8, 32)
        m_pow = int(math.ceil(math.log2(max(start + n_gen, 2))))
        sampler = Sobol(d=codec.dim, scramble=True, seed=self.seed)
        pts = sampler.random_base2(m=m_pow)[start:]

        out: list[dict[str, float]] = []
        for idx, u in enumerate(pts):
            params = codec.decode(u)
            ok, _reason, _metrics = _check_geometry_valid(study, params)
            self._offset = start + idx + 1
            if ok:
                out.append(params)
                if len(out) >= n_candidates:
                    break
        return out


class BoTorchQLogNEHVIProposer(CandidateProposer):
    """Direct BoTorch qLogNEHVI with per-trial ``train_Yvar=sem**2`` and Feasibility GP."""

    name = "qlognehvi"

    def __init__(self, seed: int = 42, num_restarts: int = 8, raw_samples: int = 256) -> None:
        self.seed = seed
        self.num_restarts = num_restarts
        self.raw_samples = raw_samples
        self._rng = np.random.default_rng(seed)

    def propose(
        self,
        study: StudyConfig,
        codec: DesignSpaceCodec,
        history: Sequence[TrialRecord],
        running: Sequence[TrialRecord],
        n_candidates: int,
    ) -> list[dict[str, float]]:
        import torch
        from botorch.acquisition.multi_objective.logei import (
            qLogNoisyExpectedHypervolumeImprovement,
        )
        from botorch.acquisition.multi_objective.objective import (
            IdentityMCMultiOutputObjective,
        )
        from botorch.fit import fit_gpytorch_mll
        from botorch.models.gp_regression import SingleTaskGP
        from botorch.models.model_list_gp_regression import ModelListGP
        from botorch.models.transforms.outcome import Standardize
        from botorch.optim.optimize import optimize_acqf
        from gpytorch.mlls.sum_marginal_log_likelihood import SumMarginalLogLikelihood

        feasible = [
            t for t in history
            if t.state == "COMPLETE" and t.feasible and t.downforce_N is not None and t.drag_N is not None
        ]
        cfd_failed = [t for t in history if t.state == "CFD_FAILED"]

        if len(feasible) < 2:
            return SobolProposer(seed=self.seed + len(history)).propose(
                study, codec, history, running, n_candidates
            )

        tkwargs = {"dtype": torch.double}
        x_feas = torch.tensor(np.vstack([codec.encode(t.params) for t in feasible]), **tkwargs)
        y_df = torch.tensor([[float(t.downforce_N)] for t in feasible], **tkwargs)  # type: ignore[arg-type]
        y_neg_drag = torch.tensor([[-float(t.drag_N)] for t in feasible], **tkwargs)  # type: ignore[arg-type]

        # Observation noise variance (train_Yvar = sem**2) when available
        has_df_sem = all(
            t.downforce_sem_N is not None and math.isfinite(t.downforce_sem_N) and t.downforce_sem_N >= 0.0
            for t in feasible
        )
        has_dr_sem = all(
            t.drag_sem_N is not None and math.isfinite(t.drag_sem_N) and t.drag_sem_N >= 0.0
            for t in feasible
        )

        df_var = (
            torch.tensor(
                [[max(float(t.downforce_sem_N) ** 2, 1e-4)] for t in feasible], **tkwargs  # type: ignore[arg-type]
            )
            if has_df_sem
            else None
        )
        dr_var = (
            torch.tensor(
                [[max(float(t.drag_sem_N) ** 2, 1e-4)] for t in feasible], **tkwargs  # type: ignore[arg-type]
            )
            if has_dr_sem
            else None
        )

        models = [
            SingleTaskGP(x_feas, y_df, train_Yvar=df_var, outcome_transform=Standardize(m=1)),
            SingleTaskGP(x_feas, y_neg_drag, train_Yvar=dr_var, outcome_transform=Standardize(m=1)),
        ]

        # Feasibility GP for black-box CFD hidden constraints (+1 feasible, -1 failed)
        use_feas_gp = len(cfd_failed) > 0
        if use_feas_gp:
            all_cfd = feasible + cfd_failed
            x_all = torch.tensor(np.vstack([codec.encode(t.params) for t in all_cfd]), **tkwargs)
            y_feas = torch.tensor(
                [[1.0 if t.feasible else -1.0] for t in all_cfd], **tkwargs
            )
            models.append(SingleTaskGP(x_all, y_feas, outcome_transform=Standardize(m=1)))
            x_baseline = x_all
            objective = IdentityMCMultiOutputObjective(outcomes=[0, 1])
            constraints = [lambda Z: -Z[..., 2]]  # <= 0 means feasible (feas_gp >= 0)
        else:
            x_baseline = x_feas
            objective = IdentityMCMultiOutputObjective(outcomes=[0, 1])
            constraints = None

        model = ModelListGP(*models)
        mll = SumMarginalLogLikelihood(model.likelihood, model)
        fit_gpytorch_mll(mll)

        ref_df, ref_dr = resolve_ref_point(study, feasible)
        ref_point = [ref_df, -ref_dr]

        x_pending = (
            torch.tensor(np.vstack([codec.encode(t.params) for t in running]), **tkwargs)
            if running
            else None
        )

        acq = qLogNoisyExpectedHypervolumeImprovement(
            model=model,
            ref_point=ref_point,
            X_baseline=x_baseline,
            prune_baseline=True,
            objective=objective,
            constraints=constraints,
            X_pending=x_pending,
        )

        bounds = torch.stack(
            [torch.zeros(codec.dim, **tkwargs), torch.ones(codec.dim, **tkwargs)]
        )
        cands_t, _ = optimize_acqf(
            acq_function=acq,
            bounds=bounds,
            q=n_candidates,
            num_restarts=self.num_restarts,
            raw_samples=self.raw_samples,
        )

        valid_out: list[dict[str, float]] = []
        for row in cands_t.detach().cpu().numpy():
            params = codec.decode(row)
            ok, _r, _m = _check_geometry_valid(study, params)
            if ok:
                valid_out.append(params)

        # Backfill any geometrically invalid BO proposals via Sobol-filtered high-acq candidates
        if len(valid_out) < n_candidates:
            pool_u = self._rng.uniform(0.0, 1.0, size=(256, codec.dim))
            valid_u = [u for u in pool_u if _check_geometry_valid(study, codec.decode(u))[0]]
            if valid_u:
                with torch.no_grad():
                    u_t = torch.tensor(np.vstack(valid_u), **tkwargs).unsqueeze(1)
                    scores = acq(u_t).detach().cpu().numpy()
                for idx in np.argsort(scores)[::-1]:
                    valid_out.append(codec.decode(valid_u[int(idx)]))
                    if len(valid_out) >= n_candidates:
                        break

        return valid_out[:n_candidates]


class OptunaProposer(CandidateProposer):
    """Lightweight pure-Python Optuna proposer (Mode B on-HPC fallback, zero PyTorch)."""

    name = "optuna"

    def __init__(self, seed: int = 42) -> None:
        self.seed = seed

    @staticmethod
    def build_sampler(seed: int) -> Any:
        """Return a sampler that learns from trials rebuilt from the store on every call.

        The Optuna study is recreated from ``history`` each time, so the sampler must be
        stateless. NSGA-II is not: trials added with ``add_trial`` carry no generation, so it
        stays in its random first generation (population 50) and never optimizes. TPE models
        all completed trials directly and handles the small budgets CFD studies have.
        """
        import optuna

        def _constraints_func(trial: Any) -> tuple[float]:
            c = trial.user_attrs.get("cfd_constraint", 0.0)
            return (float(c),)

        with warnings.catch_warnings():
            # Optuna >= 5 deprecates constraints_func in favour of Trial.set_constraint,
            # which frozen trials rebuilt with create_trial cannot use. It still works until v7.
            warnings.simplefilter("ignore", FutureWarning)
            warnings.simplefilter("ignore", getattr(optuna.exceptions, "ExperimentalWarning", Warning))
            return optuna.samplers.TPESampler(
                seed=seed,
                multivariate=True,
                constraints_func=_constraints_func,
            )

    def propose(
        self,
        study: StudyConfig,
        codec: DesignSpaceCodec,
        history: Sequence[TrialRecord],
        running: Sequence[TrialRecord],
        n_candidates: int,
    ) -> list[dict[str, float]]:
        import optuna

        optuna.logging.set_verbosity(optuna.logging.WARNING)
        dists = {
            k: optuna.distributions.FloatDistribution(float(lo), float(hi))
            for k, lo, hi in zip(codec.keys, codec.lo, codec.hi)
        }

        # Running trials count too: ``history`` does not change while the driver fills several
        # slots, and the same seed would propose the same design again.
        sampler = self.build_sampler(seed=self.seed + len(history) + len(running))
        op_study = optuna.create_study(directions=["maximize", "minimize"], sampler=sampler)

        for rec in history:
            if rec.state == "COMPLETE" and rec.feasible and rec.downforce_N is not None and rec.drag_N is not None:
                op_study.add_trial(
                    optuna.trial.create_trial(
                        params={k: rec.params[k] for k in codec.keys},
                        distributions=dists,
                        values=[float(rec.downforce_N), float(rec.drag_N)],
                        user_attrs={"cfd_constraint": -1.0},
                    )
                )
            elif rec.state == "CFD_FAILED":
                # Record hidden-constraint failure with constraint > 0
                op_study.add_trial(
                    optuna.trial.create_trial(
                        params={k: rec.params[k] for k in codec.keys},
                        distributions=dists,
                        values=[0.0, 1e4],
                        user_attrs={"cfd_constraint": 1.0},
                    )
                )

        out: list[dict[str, float]] = []
        for _ in range(n_candidates * 16):
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", FutureWarning)
                trial = op_study.ask(dists)
            params = {k: float(trial.params[k]) for k in codec.keys}
            ok, _r, _m = _check_geometry_valid(study, params)
            if ok:
                out.append(params)
                if len(out) >= n_candidates:
                    break
        return out


class ContainerProposer(CandidateProposer):
    """Run another proposer (BoTorch by default) inside an Apptainer image, one subprocess per call.

    For the cluster, whose glibc 2.17 cannot run current torch/BoTorch (see ``optimize/container.py``).
    Failures raise ``ContainerError`` instead of returning no candidates: an empty answer would make
    the driver fall back to Sobol and the study would quietly stop optimizing. Studies resume after
    a crash, so failing loudly is the safer choice.
    """

    def __init__(self, env: ContainerEnv, inner: str = "qlognehvi", *, seed: int = 42,
                 timeout_s: float = 1800.0) -> None:
        self.env = env
        self.inner = inner
        self.seed = seed
        self.timeout_s = timeout_s
        self.name = f"{inner}@container"

    def propose(
        self,
        study: StudyConfig,
        codec: DesignSpaceCodec,
        history: Sequence[TrialRecord],
        running: Sequence[TrialRecord],
        n_candidates: int,
    ) -> list[dict[str, float]]:
        import json
        import tempfile

        request = {
            "study": study.to_dict(),
            "sampler": self.inner,
            # A fresh process each call: vary the seed with progress, like the in-process proposers.
            "seed": self.seed + len(history),
            "n_candidates": int(n_candidates),
            "history": [record_to_json(r) for r in history],
            "running": [record_to_json(r) for r in running],
        }
        with tempfile.TemporaryDirectory(prefix="rw-propose-") as td:
            req_path = Path(td) / "request.json"
            resp_path = Path(td) / "response.json"
            req_path.write_text(json.dumps(request, default=str), encoding="utf-8")
            self.env.run(
                ["-m", CONTAINER_WORKER, "propose", str(req_path), str(resp_path)],
                binds=[td],
                timeout_s=self.timeout_s,
            )
            response = json.loads(resp_path.read_text(encoding="utf-8"))
        keys = set(codec.keys)
        cands = [{k: float(v) for k, v in c.items() if k in keys} for c in response["candidates"]]
        log.info("%s proposed %d candidate(s) via %s", self.name, len(cands), response.get("proposer"))
        return cands


class SciPySurrogateProposer(CandidateProposer):
    """Built-in pure-NumPy/SciPy RBF surrogate + 2D HVI + feasibility + X_pending proposer."""

    name = "scipy_hvi"

    def __init__(self, seed: int = 42, pool_size: int = 512) -> None:
        self.seed = seed
        self.pool_size = pool_size
        self._rng = np.random.default_rng(seed)

    def propose(
        self,
        study: StudyConfig,
        codec: DesignSpaceCodec,
        history: Sequence[TrialRecord],
        running: Sequence[TrialRecord],
        n_candidates: int,
    ) -> list[dict[str, float]]:
        feasible = [
            t for t in history
            if t.state == "COMPLETE" and t.feasible and t.downforce_N is not None and t.drag_N is not None
        ]
        cfd_failed = [t for t in history if t.state == "CFD_FAILED"]

        if len(feasible) < max(4, codec.dim + 1):
            return SobolProposer(seed=self.seed + len(history)).propose(
                study, codec, history, running, n_candidates
            )

        x_feas = np.vstack([codec.encode(t.params) for t in feasible])
        y_df = np.array([float(t.downforce_N) for t in feasible], dtype=float)  # type: ignore[arg-type]
        y_dr = np.array([float(t.drag_N) for t in feasible], dtype=float)  # type: ignore[arg-type]

        # Scale RBF smoothing with relative observation noise (sem)
        df_scale = max(float(np.std(y_df)), 1.0)
        dr_scale = max(float(np.std(y_dr)), 1.0)
        df_sems = np.array(
            [float(t.downforce_sem_N or 0.0) / df_scale for t in feasible], dtype=float
        )
        dr_sems = np.array(
            [float(t.drag_sem_N or 0.0) / dr_scale for t in feasible], dtype=float
        )
        smooth_df = float(np.clip(np.mean(df_sems**2) + 1e-4, 1e-4, 0.25))
        smooth_dr = float(np.clip(np.mean(dr_sems**2) + 1e-4, 1e-4, 0.25))

        rbf_df = RBFInterpolator(
            x_feas, (y_df - y_df.mean()) / df_scale, kernel="thin_plate_spline", smoothing=smooth_df
        )
        rbf_dr = RBFInterpolator(
            x_feas, (y_dr - y_dr.mean()) / dr_scale, kernel="thin_plate_spline", smoothing=smooth_dr
        )

        rbf_feas: RBFInterpolator | None = None
        if cfd_failed:
            all_cfd = feasible + cfd_failed
            x_all = np.vstack([codec.encode(t.params) for t in all_cfd])
            y_f = np.array([1.0 if t.feasible else -1.0 for t in all_cfd], dtype=float)
            rbf_feas = RBFInterpolator(x_all, y_f, kernel="thin_plate_spline", smoothing=0.05)

        # Build candidate pool: 70% global uniform + 30% local perturbations around current Pareto front
        front = pareto_front(feasible)
        n_global = int(self.pool_size * 0.7)
        n_local = self.pool_size - n_global
        u_global = self._rng.uniform(0.0, 1.0, size=(n_global, codec.dim))
        if front and n_local > 0:
            front_u = np.vstack([codec.encode(t.params) for t in front])
            parents = front_u[self._rng.integers(0, len(front_u), size=n_local)]
            u_local = np.clip(parents + self._rng.normal(0.0, 0.08, size=parents.shape), 0.0, 1.0)
            pool_u = np.vstack([u_global, u_local])
        else:
            pool_u = u_global

        cand_u = pool_u
        pred_df = y_df.mean() + df_scale * rbf_df(cand_u)
        pred_dr = y_dr.mean() + dr_scale * rbf_dr(cand_u)

        if rbf_feas is not None:
            feas_logit = np.clip(rbf_feas(cand_u), -5.0, 5.0)
            p_feas = 1.0 / (1.0 + np.exp(-3.0 * feas_logit))
        else:
            p_feas = np.ones(len(cand_u), dtype=float)

        ref_df, ref_dr = resolve_ref_point(study, feasible)
        base_hv = compute_hypervolume_2d(y_df, y_dr, ref_downforce=ref_df, ref_drag=ref_dr)

        # Exploration bonus proportional to distance from already-evaluated points
        seen_u = np.vstack(
            [codec.encode(t.params) for t in (list(history) + list(running)) if t.state != "GEO_INFEASIBLE"]
        )

        # Precompute HVI for each candidate in pool once
        hvi_arr = np.empty(len(cand_u), dtype=float)
        for i in range(len(cand_u)):
            hv_new = compute_hypervolume_2d(
                np.append(y_df, pred_df[i]),
                np.append(y_dr, pred_dr[i]),
                ref_downforce=ref_df,
                ref_drag=ref_dr,
            )
            hvi_arr[i] = max(0.0, hv_new - base_hv)

        # Select n_candidates lazily validating geometry only on top-ranked candidates
        pending_u = [codec.encode(t.params) for t in running]
        chosen_params: list[dict[str, float]] = []
        excluded_indices: set[int] = set()

        for _ in range(n_candidates):
            ref_block = np.vstack([seen_u] + ([np.vstack(pending_u)] if pending_u else []))
            dists = np.min(
                np.linalg.norm(cand_u[:, None, :] - ref_block[None, :, :], axis=2),
                axis=1,
            )
            explore_bonus = 0.02 * max(base_hv, 1.0) * np.minimum(dists, 0.5)
            pending_repulsion = 1.0 - np.exp(-((dists / 0.08) ** 2))
            scores = (hvi_arr + explore_bonus) * p_feas * pending_repulsion
            for idx in excluded_indices:
                scores[idx] = -1.0

            ranked = np.argsort(scores)[::-1]
            picked = False
            for idx_raw in ranked[:64]:
                idx = int(idx_raw)
                if idx in excluded_indices or scores[idx] < 0.0:
                    continue
                p = codec.decode(cand_u[idx])
                ok, _r, _m = _check_geometry_valid(study, p)
                excluded_indices.add(idx)
                if ok:
                    chosen_params.append(p)
                    pending_u.append(cand_u[idx])
                    picked = True
                    break
            if not picked:
                break

        if not chosen_params:
            return SobolProposer(seed=self.seed + len(history) + 17).propose(
                study, codec, history, running, n_candidates
            )

        return chosen_params


def build_proposer(
    sampler_name: str,
    *,
    seed: int = 42,
    container: ContainerEnv | None = None,
) -> CandidateProposer:
    """Resolve requested sampler ('auto' | 'qlognehvi' | 'optuna' | 'scipy').

    BoTorch runs in-process when installed. Otherwise, with a ``container`` that has torch and
    BoTorch, it runs there (``ContainerProposer``); only then come the fallbacks.
    """
    key = sampler_name.strip().lower()

    def _botorch() -> CandidateProposer | None:
        if botorch_available():
            return BoTorchQLogNEHVIProposer(seed=seed)
        if container is not None and container.has_modules(["torch", "botorch"]):
            return ContainerProposer(container, "qlognehvi", seed=seed)
        return None

    if key == "auto":
        prop = _botorch()
        if prop is not None:
            return prop
        if optuna_available():
            return OptunaProposer(seed=seed)
        return SciPySurrogateProposer(seed=seed)
    if key == "qlognehvi":
        prop = _botorch()
        if prop is not None:
            return prop
        log.warning("BoTorch/PyTorch not available (nor in a container); falling back to SciPySurrogateProposer")
        return SciPySurrogateProposer(seed=seed)
    if key == "optuna":
        if optuna_available():
            return OptunaProposer(seed=seed)
        log.warning("Optuna not installed; falling back to SciPySurrogateProposer")
        return SciPySurrogateProposer(seed=seed)
    if key in ("scipy", "scipy_hvi"):
        return SciPySurrogateProposer(seed=seed)
    raise ValueError(f"Unknown sampler {sampler_name!r}")


SAMPLER_LABELS = {
    "qlognehvi": "BoTorch qLogNEHVI",
    "qlognehvi@container": "BoTorch qLogNEHVI (in the Apptainer image)",
    "optuna": "Optuna TPE",
    "scipy_hvi": "SciPy RBF surrogate",
}


def describe_sampler(sampler_name: str = "auto", *, container: ContainerEnv | None = None) -> dict[str, Any]:
    """Which proposer ``build_proposer`` picks on this machine, and why. Used by the Studio's check.

    ``best`` is true when it is BoTorch qLogNEHVI, the most sample-efficient option for a few
    dozen noisy two-objective CFD trials; otherwise ``hint`` says how to get it.
    """
    prop = build_proposer(sampler_name, container=container)
    best = prop.name.startswith("qlognehvi")
    hint = None
    if not best:
        if container is None:
            hint = ("BoTorch cannot run here. On the cluster, set RAPIDWING_CONTAINER to the unpacked "
                    "Apptainer image (container/README.md).")
        else:
            hint = (f"The container {container.image} could not run BoTorch (see the log for why). "
                    "Check the path and RAPIDWING_APPTAINER.")
    return {
        "requested": sampler_name,
        "proposer": prop.name,
        "label": SAMPLER_LABELS.get(prop.name, prop.name),
        "best": best,
        "botorch_native": botorch_available(),
        "optuna": optuna_available(),
        "container": container.image if container else None,
        "hint": hint,
    }


# Consecutive proposal rounds without a single submitted case before exploration gives up.
# An empty Sobol search doubles its sample each time, so 8 rounds check thousands of designs.
_MAX_FRUITLESS_ROUNDS = 8

# Exploration stops submitting after this many lost jobs in a row (or ``max_concurrent``, if
# larger): the cluster is broken or someone cancelled the study, and lost jobs use no budget.
_MIN_LOST_JOBS_TO_STOP = 3

# Outcomes that say something about the design. Any other status is a run that did not finish.
_VERDICT_STATUSES = frozenset({"converged", "completed", "diverged"})

CaseBuilderFn = Callable[[WingDesign, StudyConfig, Path, str, str], Path]
EvaluatorFn = Callable[[Path, StudyConfig], TrialResult]


def _default_case_builder(
    design: WingDesign,
    study: StudyConfig,
    trial_dir: Path,
    fidelity: str,
    reconstruct: str,
) -> Path:
    geom = build_wing_geometry(design)
    stl_paths, _reps = export_wing_stls(geom, trial_dir / "stl", verify=True)
    case_dir = trial_dir / "case"
    generate_case(
        design,
        study.cfd,
        stl_paths,
        case_dir,
        project_dir=trial_dir,
        fidelity=fidelity,
        reconstruct=reconstruct,
        case_name=design.name,
    )
    return case_dir


def _default_evaluator(case_dir: Path, study: StudyConfig) -> TrialResult:
    return evaluate_trial(
        case_dir,
        max_accept_drift_pct=study.optimization.max_accept_drift_pct,
        max_accept_std_pct=study.optimization.max_accept_std_pct,
    )


class OptimizationDriver:
    """Resumable closed-loop async/sync multi-objective optimization driver with Stage 2 promotion."""

    def __init__(
        self,
        study: StudyConfig,
        work_dir: str | Path,
        runner: CaseRunner,
        *,
        sampler: str | None = None,
        seed: int = 42,
        poll_interval_s: float = 5.0,
        case_builder_fn: CaseBuilderFn | None = None,
        evaluator_fn: EvaluatorFn | None = None,
        container: ContainerEnv | None = None,
    ) -> None:
        study.check_design_space()
        self.study = study
        self.work_dir = Path(work_dir)
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.runner = runner
        self.poll_interval_s = poll_interval_s
        self._lost_in_a_row = 0
        self.codec = DesignSpaceCodec(study.design_space)
        self.warmup_proposer = SobolProposer(seed=seed)
        self.active_proposer = build_proposer(
            sampler or study.optimization.sampler, seed=seed, container=container
        )
        self.case_builder_fn = case_builder_fn or _default_case_builder
        self.evaluator_fn = evaluator_fn or _default_evaluator
        self.rw_sha, self.rf_sha = detect_repo_shas()
        self.store = StudyStore(self.work_dir / "study.db")
        self.store.ensure_study(
            study.study_name,
            {
                "study_name": study.study_name,
                "design_space": study.design_space,
                "cfd": study.cfd.to_dict(),
            },
            rapidwing_sha=self.rw_sha,
            rapidfoam_sha=self.rf_sha,
        )

    def close(self) -> None:
        self.store.close()

    def __enter__(self) -> OptimizationDriver:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _find_existing(
        self,
        design: WingDesign,
        prov_hash: str,
        *,
        stage: str,
        fidelity: str,
    ) -> tuple[TrialRecord | None, str]:
        """Return ``(existing trial or None, setup_hash)`` for a candidate design.

        Exploration matches on the full provenance hash only. Verify and multipoint runs
        are expensive and selected deterministically, so they also match a trial of the same
        design and setup made by another code version (``StudyStore.find_same_setup``):
        restarting the optimizer after a commit must not repeat them.
        """
        setup_hash = compute_setup_hash(design, self.study.cfd, fidelity=fidelity)
        existing = self.store.find_by_provenance(
            self.study.study_name, prov_hash, stage=stage, fidelity=fidelity
        )
        if existing is None and stage != "explore":
            existing = self.store.find_same_setup(
                self.study.study_name,
                stage=stage,
                fidelity=fidelity,
                design_hash=design.content_hash(),
                setup_hash=setup_hash,
            )
        return existing, setup_hash

    def _submit_candidate(
        self,
        params: dict[str, float],
        *,
        stage: str,
        fidelity: str,
        reconstruct: str,
        sampler_name: str,
    ) -> tuple[TrialRecord, RunHandle] | None:
        """Validate, deduplicate, build case, and submit a single trial.

        Returns ``None`` if rejected geometrically or already exists by provenance hash.
        """
        tag_prefix = "exp" if stage == "explore" else "ver"
        tmp_design = self.study.build_design(params, name=f"{tag_prefix}_tmp")
        prov_hash = compute_provenance_hash(
            tmp_design,
            self.study.cfd,
            fidelity=fidelity,
            rapidwing_sha=self.rw_sha,
            rapidfoam_sha=self.rf_sha,
        )

        # Deduplicate across restarts
        existing, setup_hash = self._find_existing(tmp_design, prov_hash, stage=stage, fidelity=fidelity)
        if existing is not None:
            return None

        ok, reason, metrics = _check_geometry_valid(self.study, params)
        if not ok:
            self.store.create_trial(
                study_name=self.study.study_name,
                stage=stage,
                fidelity=fidelity,
                state="GEO_INFEASIBLE",
                sampler=sampler_name,
                params=params,
                design_hash=tmp_design.content_hash(),
                provenance_hash=prov_hash,
                setup_hash=setup_hash,
                feasible=False,
                infeasible_reason=reason,
                metrics=metrics,
            )
            return None

        rec = self.store.create_trial(
            study_name=self.study.study_name,
            stage=stage,
            fidelity=fidelity,
            state="PENDING",
            sampler=sampler_name,
            params=params,
            design_hash=tmp_design.content_hash(),
            provenance_hash=prov_hash,
            setup_hash=setup_hash,
            metrics=metrics,
        )
        trial_name = f"{tag_prefix}_{rec.trial_id:04d}_{fidelity}"
        design = self.study.build_design(params, name=trial_name)
        trial_dir = self.work_dir / "trials" / trial_name
        try:
            case_dir = self.case_builder_fn(design, self.study, trial_dir, fidelity, reconstruct)
        except RuntimeError as exc:
            # e.g. an STL that fails the watertight / triangle-quality gate: reject the
            # design like any other geometry failure instead of stopping the whole study.
            log.warning("Case build failed for %s: %s", trial_name, exc)
            self.store.discard_trial(rec.trial_id)
            self.store.create_trial(
                study_name=self.study.study_name,
                stage=stage,
                fidelity=fidelity,
                state="GEO_INFEASIBLE",
                sampler=sampler_name,
                params=params,
                design_hash=tmp_design.content_hash(),
                provenance_hash=prov_hash,
                setup_hash=setup_hash,
                feasible=False,
                infeasible_reason=f"case_build_error({exc})",
                metrics=metrics,
            )
            return None
        handle = self.runner.submit(case_dir)
        rec = self.store.mark_running(rec.trial_id, case_dir=str(case_dir), job_id=handle.job_id)
        return rec, handle

    def _safe_evaluate(self, case_dir: Path) -> TrialResult:
        try:
            return self.evaluator_fn(case_dir, self.study)
        except Exception as exc:
            return TrialResult(
                case_dir=str(case_dir),
                case_name=case_dir.name,
                status="error",
                usable=False,
                feasible=False,
                infeasible_reason=f"evaluator_error({exc})",
            )

    def _prune_after_eval(self, rec: TrialRecord, result: TrialResult, handle: RunHandle) -> None:
        """Free a finished exploration trial's mesh once its result is in the store.

        Only usable exploration results are pruned: failed cases stay whole for diagnosis and
        verification cases keep their mesh and fields for post-processing. A failure here is
        logged and never stops the study.
        """
        if self.study.optimization.keep_after_eval != "results":
            return
        if rec.stage != "explore" or not result.usable:
            return
        try:
            removed = self.runner.prune(handle)
        except Exception as exc:  # disk housekeeping must not break the optimization
            log.warning("Could not prune trial %d case %s: %s", rec.trial_id, handle.case_dir, exc)
            return
        if removed:
            log.info("Trial %d: removed %s from %s", rec.trial_id, ", ".join(removed), handle.case_dir)

    def _recover_orphans(self, stage: str) -> dict[int, tuple[TrialRecord, RunHandle]]:
        """Re-adopt trials an interrupted earlier process left ``PENDING``/``RUNNING``.

        - ``PENDING`` (never submitted): discarded so the design can be retried.
        - ``RUNNING`` with a re-attachable job (SLURM): polled again like any active trial.
        - ``RUNNING`` without one (local runs): the case is evaluated as it stands. A finished
          or diverged run is recorded; anything else (killed before finishing) is
          discarded, because an interrupted run says nothing about the design and must
          not train the feasibility model or use up the CFD budget.

        Assumes a single optimizer process per ``study.db`` (the store's contract).
        """
        active: dict[int, tuple[TrialRecord, RunHandle]] = {}
        orphans = self.store.list_trials(
            self.study.study_name, stage=stage, states=("PENDING", "RUNNING")
        )
        n_reattached = n_recorded = n_discarded = 0
        for rec in orphans:
            if rec.state == "PENDING" or not rec.case_dir or not rec.job_id:
                self.store.discard_trial(rec.trial_id)
                n_discarded += 1
                continue
            handle = self.runner.reattach(Path(rec.case_dir), rec.job_id)
            if handle is not None:
                active[rec.trial_id] = (rec, handle)
                n_reattached += 1
                continue
            eval_res = self._safe_evaluate(Path(rec.case_dir))
            if eval_res.status in _VERDICT_STATUSES:
                self.store.record_cfd_result(rec.trial_id, eval_res)
                n_recorded += 1
            else:
                self.store.discard_trial(rec.trial_id)
                n_discarded += 1
        if orphans:
            log.info(
                "Recovered %d interrupted %s trial(s): %d re-attached, %d recorded, %d discarded",
                len(orphans), stage, n_reattached, n_recorded, n_discarded,
            )
        return active

    def _collect_finished(
        self,
        active: dict[int, tuple[TrialRecord, RunHandle]],
    ) -> list[TrialRecord]:
        finished: list[TrialRecord] = []
        done_ids: list[int] = []
        for tid, (rec, handle) in list(active.items()):
            run_res = self.runner.poll(handle)
            if handle.job_id != rec.job_id:
                # The runner resubmitted the case (node failure). Store the new job id, or a
                # restarted optimizer would follow the dead job.
                rec = self.store.mark_running(tid, case_dir=str(rec.case_dir), job_id=handle.job_id)
                active[tid] = (rec, handle)
            if run_res is None:
                continue
            done_ids.append(tid)
            lost = job_was_lost(run_res.state, run_res.exit_code)
            if lost or run_res.state in {"COMPLETED", "FAILED"}:
                eval_res = self._safe_evaluate(handle.case_dir)
            else:
                eval_res = TrialResult(
                    case_dir=str(handle.case_dir),
                    case_name=handle.case_dir.name,
                    status=run_res.state.lower(),
                    usable=False,
                    feasible=False,
                    infeasible_reason=f"runner_{run_res.state.lower()}",
                )
            if lost and eval_res.status not in _VERDICT_STATUSES:
                # Stopped before the solver finished: no verdict on the design.
                reason = f"job_{run_res.state.split()[0].lower()}"
                if run_res.state == "FAILED":
                    reason += f"(exit {run_res.exit_code})"
                log.warning("Trial %d: job %s was lost (%s)", tid, handle.job_id, reason)
                finished.append(self.store.record_lost_job(tid, reason))
                self._lost_in_a_row += 1
                continue
            self._lost_in_a_row = 0
            updated = self.store.record_cfd_result(tid, eval_res)
            finished.append(updated)
            self._prune_after_eval(updated, eval_res, handle)

        for tid in done_ids:
            active.pop(tid, None)
        return finished

    def run_exploration(self, *, n_trials: int | None = None) -> list[TrialRecord]:
        """Run Stage 1 3D exploration (Sobol warmup -> qLogNEHVI/Optuna/SciPy)."""
        target_cfd = n_trials if n_trials is not None else self.study.optimization.n_trials
        max_conc = max(1, self.study.optimization.max_concurrent)
        dispatch = self.study.optimization.dispatch
        fidelity = self.study.cfd.explore_fidelity

        active = self._recover_orphans("explore")
        fruitless_rounds = 0
        self._lost_in_a_row = 0
        max_lost = max(_MIN_LOST_JOBS_TO_STOP, max_conc)

        while True:
            if active:
                self._collect_finished(active)

            used_cfd = self.store.count_cfd_trials(self.study.study_name, stage="explore")
            remaining = target_cfd - used_cfd

            if remaining <= 0 and not active:
                break

            # Jobs still running are waited for first; one that finishes lets the study go on.
            too_many_lost = self._lost_in_a_row >= max_lost
            if too_many_lost and not active:
                last = self.store.list_trials(self.study.study_name, stage="explore", states=("JOB_LOST",))[-1]
                raise RuntimeError(
                    f"{self._lost_in_a_row} jobs in a row were cancelled or lost to node failures "
                    f"(last: job {last.job_id}, {last.infeasible_reason}). Nothing is running; "
                    "start the study again in the same folder to continue it."
                )

            can_submit = False
            if remaining > 0 and not too_many_lost:
                if dispatch == "async":
                    can_submit = len(active) < max_conc
                else:
                    # Synchronous batching: only propose next batch when active is empty
                    can_submit = len(active) == 0

            if can_submit:
                history = self.store.list_trials(
                    self.study.study_name,
                    stage="explore",
                    states=("COMPLETE", "CFD_FAILED", "GEO_INFEASIBLE"),
                )

                # In async mode, fill all available slots sequentially with updated X_pending.
                # The proposer and batch size are chosen per iteration below.
                def _remaining() -> int:
                    return target_cfd - self.store.count_cfd_trials(self.study.study_name, stage="explore")

                attempts = 0
                while len(active) < max_conc and _remaining() > 0 and attempts < max_conc * 4:
                    attempts += 1
                    running = [rec for rec, _ in active.values()]
                    curr_used = self.store.count_cfd_trials(self.study.study_name, stage="explore")
                    prop = (
                        self.warmup_proposer
                        if curr_used < self.study.optimization.warmup_sobol_trials
                        else self.active_proposer
                    )
                    batch_q = 1 if dispatch == "async" else min(
                        max_conc - len(active),
                        target_cfd - curr_used,
                    )
                    cands = prop.propose(self.study, self.codec, history, running, batch_q)
                    used = prop
                    if not cands:
                        # Fallback to Sobol if active proposer could not find valid geometry
                        used = self.warmup_proposer
                        log.warning("%s proposed no valid candidate; falling back to %s", prop.name, used.name)
                        cands = used.propose(self.study, self.codec, history, running, batch_q)
                        if not cands:
                            break
                    for params in cands:
                        submitted = self._submit_candidate(
                            params,
                            stage="explore",
                            fidelity=fidelity,
                            reconstruct="none",
                            # Record who actually proposed it, so fallbacks don't pass as optimizer trials.
                            sampler_name=used.name,
                        )
                        if submitted is not None:
                            rec, handle = submitted
                            active[rec.trial_id] = (rec, handle)
                    if dispatch == "sync":
                        break

                fruitless_rounds = 0 if active else fruitless_rounds + 1
                if fruitless_rounds >= _MAX_FRUITLESS_ROUNDS:
                    rejected = self.store.list_trials(
                        self.study.study_name, stage="explore", states=("GEO_INFEASIBLE",)
                    )
                    reason = (
                        rejected[-1].infeasible_reason if rejected
                        else _check_geometry_valid(self.study, {})[1] or "every proposed design was already evaluated"
                    )
                    raise RuntimeError(
                        f"No design could be submitted in {fruitless_rounds} proposal rounds; check the "
                        f"design_space bounds and constraints. Last rejection: {reason}"
                    )

            if active:
                time.sleep(self.poll_interval_s)

        return self.store.list_trials(self.study.study_name, stage="explore")

    def run_verification(
        self,
        *,
        top_k: int | None = None,
        fidelity: str | None = None,
    ) -> tuple[list[TrialRecord], dict[str, float | int | None]]:
        """Promote top-K diverse Pareto candidates to Stage 2 verification fidelity."""
        explore_trials = self.store.list_trials(self.study.study_name, stage="explore")
        k_count = top_k if top_k is not None else self.study.cfd.verify_top_k
        ver_fidelity = fidelity or self.study.cfd.verify_fidelity
        selected = select_top_k_for_verification(
            explore_trials,
            k_count=k_count,
            lap_time_drag_weight_k=self.study.optimization.lap_time_drag_weight_k,
            min_downforce_N=self.study.optimization.min_downforce_N,
        )

        max_conc = max(1, self.study.optimization.max_concurrent)
        active = self._recover_orphans("verify")
        queue = list(selected)

        while queue or active:
            if active:
                self._collect_finished(active)

            while queue and len(active) < max_conc:
                src = queue.pop(0)
                submitted = self._submit_candidate(
                    src.params,
                    stage="verify",
                    fidelity=ver_fidelity,
                    reconstruct="latest",
                    sampler_name="pareto_promotion",
                )
                if submitted is not None:
                    rec, handle = submitted
                    active[rec.trial_id] = (rec, handle)

            if active:
                time.sleep(self.poll_interval_s)

        verify_trials = self.store.list_trials(self.study.study_name, stage="verify")
        corr = fidelity_rank_correlation(explore_trials, verify_trials)
        return verify_trials, corr

    def run_multipoint_verification(
        self,
        *,
        top_k: int | None = None,
        fidelity: str | None = None,
        dive_mm: float = 10.0,
        dive_pitch_deg: float = 1.0,
        drs_open_aoa_deg: float = 6.0,
    ) -> list[dict[str, Any]]:
        """Run Stage 2 off-design checks on top-K winners (DRS-open for rear, braking-dive for front)."""
        from rapidwing.geometry.multipoint import (
            apply_braking_dive,
            apply_drs_open,
            drs_open_constraints,
            summarize_multipoint,
        )

        mode: str = "drs" if self.study.wing_type == "rear" else "dive"
        stage_name = f"multipoint_{mode}"

        # Off-design runs an interrupted earlier process left running are polled with the
        # new ones; their provenance lookup below finds them, so they are not resubmitted.
        max_conc = max(1, self.study.optimization.max_concurrent)
        active = self._recover_orphans(stage_name)

        # Prefer already-verified Stage 2 trials as nominal baseline, else Stage 1 Pareto winners
        verify_trials = [
            t for t in self.store.list_trials(self.study.study_name, stage="verify")
            if t.state == "COMPLETE" and t.feasible
        ]
        if verify_trials:
            nominals = verify_trials[: (top_k or self.study.cfd.verify_top_k)]
        else:
            explore_trials = self.store.list_trials(self.study.study_name, stage="explore")
            nominals = select_top_k_for_verification(
                explore_trials,
                k_count=top_k or self.study.cfd.verify_top_k,
                lap_time_drag_weight_k=self.study.optimization.lap_time_drag_weight_k,
                min_downforce_N=self.study.optimization.min_downforce_N,
            )

        # One off-design case per nominal, run up to ``max_concurrent`` at a time like
        # verification (each standard-fidelity case can take a day on 16 ranks).
        off_trial_ids: list[int | None] = [None] * len(nominals)
        queue: list[int] = list(range(len(nominals)))
        while queue or active:
            if active:
                self._collect_finished(active)

            while queue and len(active) < max_conc:
                idx = queue.pop(0)
                nom = nominals[idx]
                base_design = self.study.build_design(nom.params, name=f"mp_{nom.trial_id:04d}")
                if mode == "drs":
                    off_design = apply_drs_open(base_design, open_aoa_deg=drs_open_aoa_deg)
                    c_cfg = drs_open_constraints(self.study.constraints)
                else:
                    off_design = apply_braking_dive(base_design, dive_mm=dive_mm, pitch_deg=dive_pitch_deg)
                    c_cfg = self.study.constraints
                off_trial_ids[idx], submitted = self._submit_off_design(
                    off_design,
                    c_cfg,
                    nom.params,
                    stage=stage_name,
                    mode=mode,
                    # Same mesh as its nominal, so the difference is aerodynamic, not numerical.
                    fidelity=fidelity or nom.fidelity,
                )
                if submitted is not None:
                    rec, handle = submitted
                    active[rec.trial_id] = (rec, handle)

            if active:
                time.sleep(self.poll_interval_s)

        reports: list[dict[str, Any]] = []
        for nom, off_id in zip(nominals, off_trial_ids):
            if off_id is None:
                continue
            off_rec = self.store.get_trial(off_id)
            nom_res = TrialResult(
                case_dir=nom.case_dir or "",
                case_name=f"trial_{nom.trial_id}",
                status="converged",
                usable=True,
                feasible=bool(nom.feasible),
                downforce_N=nom.downforce_N,
                drag_N=nom.drag_N,
                cop_z=nom.cop_z,
            )
            off_res = TrialResult(
                case_dir=off_rec.case_dir or "",
                case_name=f"trial_{off_rec.trial_id}",
                status=off_rec.state.lower(),
                usable=bool(off_rec.feasible),
                feasible=bool(off_rec.feasible),
                downforce_N=off_rec.downforce_N,
                drag_N=off_rec.drag_N,
                cop_z=off_rec.cop_z,
            )
            mp_rep = summarize_multipoint(nom_res, off_res, mode=mode)  # type: ignore[arg-type]
            reports.append(
                {
                    "nominal_trial_id": nom.trial_id,
                    "off_design_trial_id": off_rec.trial_id,
                    "off_design_state": off_rec.state,
                    **mp_rep.to_dict(),
                }
            )
        return reports

    def _submit_off_design(
        self,
        off_design: WingDesign,
        constraints: Any,
        params: dict[str, float],
        *,
        stage: str,
        mode: str,
        fidelity: str,
    ) -> tuple[int, tuple[TrialRecord, RunHandle] | None]:
        """Create (or find) the off-design trial and submit its case without waiting.

        Returns ``(trial_id, (record, handle))`` for a new submission, or
        ``(trial_id, None)`` when the trial already exists (finished, or re-attached
        and being polled) or was rejected before CFD.
        """
        prov_hash = compute_provenance_hash(
            off_design,
            self.study.cfd,
            fidelity=fidelity,
            rapidwing_sha=self.rw_sha,
            rapidfoam_sha=self.rf_sha,
        )
        existing, setup_hash = self._find_existing(off_design, prov_hash, stage=stage, fidelity=fidelity)
        if existing is not None:
            return existing.trial_id, None

        sampler_name = f"multipoint_{mode}"

        def _reject(reason: str) -> int:
            return self.store.create_trial(
                study_name=self.study.study_name,
                stage=stage,
                fidelity=fidelity,
                state="GEO_INFEASIBLE",
                sampler=sampler_name,
                params=params,
                design_hash=off_design.content_hash(),
                provenance_hash=prov_hash,
                setup_hash=setup_hash,
                feasible=False,
                infeasible_reason=reason,
            ).trial_id

        vres = validate_wing_geometry(build_wing_geometry(off_design), constraints)
        if not vres.valid:
            return _reject(vres.summary), None

        rec = self.store.create_trial(
            study_name=self.study.study_name,
            stage=stage,
            fidelity=fidelity,
            state="PENDING",
            sampler=sampler_name,
            params=params,
            design_hash=off_design.content_hash(),
            provenance_hash=prov_hash,
            setup_hash=setup_hash,
        )
        trial_dir = self.work_dir / "trials" / f"mp_{mode}_{rec.trial_id:04d}_{fidelity}"
        try:
            case_dir = self.case_builder_fn(off_design, self.study, trial_dir, fidelity, "latest")
        except RuntimeError as exc:
            log.warning("Case build failed for off-design trial %d: %s", rec.trial_id, exc)
            self.store.discard_trial(rec.trial_id)
            return _reject(f"case_build_error({exc})"), None
        handle = self.runner.submit(case_dir)
        rec = self.store.mark_running(rec.trial_id, case_dir=str(case_dir), job_id=handle.job_id)
        return rec.trial_id, (rec, handle)
