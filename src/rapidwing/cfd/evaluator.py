"""Post-processing evaluator: forces, Cm/CoP, drift/std/sem noise gate, and feasibility verdict."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from rapidwing.cfd.rapidfoam_adapter import evaluate_rapidfoam_case


@dataclass
class TrialResult:
    """Structured CFD evaluation for a single RapidWing trial."""

    case_dir: str
    case_name: str
    status: str
    usable: bool
    feasible: bool
    infeasible_reason: str | None = None

    # Primary aerodynamic metrics (full-model scaled)
    downforce_N: float | None = None
    drag_N: float | None = None
    ld_ratio: float | None = None
    cl_a: float | None = None       # Cl * Aref (when Aref = 1.0)
    cd_a: float | None = None       # Cd * Aref (when Aref = 1.0)
    cm: float | None = None
    cop_z: float | None = None

    # Windowed convergence & observation-noise stats (for BoTorch train_Yvar = sem**2)
    downforce_std_pct: float | None = None
    drag_std_pct: float | None = None
    downforce_drift_pct: float | None = None
    drag_drift_pct: float | None = None
    downforce_sem_N: float | None = None
    drag_sem_N: float | None = None

    # Per-element breakdown
    parts: dict[str, dict[str, float | None]] = field(default_factory=dict)

    # Mesh / y+ / diagnostic metadata
    cell_count: int | None = None
    max_non_ortho: float | None = None
    max_skewness: float | None = None
    yplus_mean: float | None = None
    yplus_max: float | None = None
    raw_summary: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_dir": self.case_dir,
            "case_name": self.case_name,
            "status": self.status,
            "usable": self.usable,
            "feasible": self.feasible,
            "infeasible_reason": self.infeasible_reason,
            "downforce_N": self.downforce_N,
            "drag_N": self.drag_N,
            "ld_ratio": self.ld_ratio,
            "cl_a": self.cl_a,
            "cd_a": self.cd_a,
            "cm": self.cm,
            "cop_z": self.cop_z,
            "downforce_std_pct": self.downforce_std_pct,
            "drag_std_pct": self.drag_std_pct,
            "downforce_drift_pct": self.downforce_drift_pct,
            "drag_drift_pct": self.drag_drift_pct,
            "downforce_sem_N": self.downforce_sem_N,
            "drag_sem_N": self.drag_sem_N,
            "parts": self.parts,
            "cell_count": self.cell_count,
            "max_non_ortho": self.max_non_ortho,
            "max_skewness": self.max_skewness,
            "yplus_mean": self.yplus_mean,
            "yplus_max": self.yplus_max,
        }


def compute_series_stats(
    values: list[float] | np.ndarray,
    *,
    window: int = 200,
    scale: float = 1.0,
) -> tuple[float | None, float | None, float | None, float | None]:
    """Compute ``(mean, std_pct, drift_pct, sem)`` over the trailing ``window`` samples.

    Uses lag-1 autocorrelation effective sample size ``N_eff = N * (1 - r1) / (1 + r1)``
    so steady-RANS correlated oscillations do not artificially understate ``sem``.
    """
    arr = np.asarray(values, dtype=float)
    arr = arr[np.isfinite(arr)]
    if len(arr) < 4:
        return None, None, None, None

    tail = arr[-window:] * float(scale)
    n = len(tail)
    mean_val = float(np.mean(tail))
    std_val = float(np.std(tail, ddof=1)) if n > 1 else 0.0

    denom = max(abs(mean_val), 1e-6)
    std_pct = 100.0 * std_val / denom

    # Half-window mean drift (%)
    half = max(1, n // 2)
    first_half = float(np.mean(tail[:half]))
    second_half = float(np.mean(tail[half:]))
    drift_pct = 100.0 * abs(second_half - first_half) / denom

    # Autocorrelation-adjusted SEM for GP observation noise
    if std_val <= 1e-12 or n < 6:
        sem = std_val / math.sqrt(max(n, 1))
    else:
        centered = tail - mean_val
        var_sum = float(np.dot(centered[:-1], centered[:-1]))
        if var_sum > 1e-18:
            r1 = float(np.dot(centered[:-1], centered[1:]) / var_sum)
            r1 = min(max(r1, -0.95), 0.95)
        else:
            r1 = 0.0
        n_eff = max(1.0, min(float(n), float(n) * (1.0 - r1) / (1.0 + r1)))
        sem = std_val / math.sqrt(n_eff)

    return mean_val, std_pct, drift_pct, sem


def _read_cm_and_cop_z(
    case_dir: Path,
    *,
    sym_factor: float,
    downforce_N: float | None,
    cofr_z: float,
    window: int,
) -> tuple[float | None, float | None]:
    """Read ``Cm`` from ``forceCoeffs`` and ``cop_z`` from ``moment.dat`` if present."""
    from rapidfoam.postproc.forces import (
        find_coefficient_files,
        find_moment_files,
        normalize_coefficient_columns,
        normalize_component_columns,
        parse_tabular_dat,
    )

    cm_val: float | None = None
    coeff_files = find_coefficient_files(case_dir)
    if coeff_files:
        segs = []
        for p in coeff_files:
            try:
                segs.append(p.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                pass
        if segs:
            _t, rows, header = parse_tabular_dat(segs)
            cols = normalize_coefficient_columns(rows, header)
            for key in ("CmPitch", "Cm", "Cm_x", "CmRoll"):
                if key in cols and cols[key]:
                    arr = np.asarray(cols[key], dtype=float)
                    arr = arr[np.isfinite(arr)]
                    if len(arr) > 0:
                        cm_val = float(np.mean(arr[-window:])) * sym_factor
                        break

    cop_z: float | None = None
    moment_files = find_moment_files(case_dir)
    if moment_files and downforce_N is not None and abs(downforce_N) > 1e-6:
        segs = []
        for p in moment_files:
            try:
                segs.append(p.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                pass
        if segs:
            _t, rows, header = parse_tabular_dat(segs)
            cols = normalize_component_columns(rows, header)
            mx_series = cols.get("x") or cols.get("total_x")
            if mx_series:
                arr = np.asarray(mx_series, dtype=float)
                arr = arr[np.isfinite(arr)]
                if len(arr) > 0:
                    mx_full = float(np.mean(arr[-window:])) * sym_factor
                    # M_x = -(z - z0) * F_y = +(z - z0) * downforce_N  (since F_y = -downforce_N)
                    cop_z = cofr_z + (mx_full / downforce_N)

    return cm_val, cop_z


def _unusable_reason(summary: dict[str, Any], status: str) -> str:
    """Say why RapidFOAM rated a case unusable, e.g. ``unusable_case(status=converged): surface: ...``.

    RapidFOAM's ``usable`` flag folds together missing forces, fatal mesh defects and a failed
    surface check. A converged case rejected for its geometry must not read like a solver problem.
    """
    causes: list[str] = []
    if status == "diverged":
        causes.append("solver diverged")
    forces = summary.get("forces") or {}
    if not forces.get("available") or forces.get("drag_N") is None or forces.get("downforce_N") is None:
        causes.append("no force data")
    mesh = summary.get("mesh") or {}
    fatal = [str(x) for x in (mesh.get("fatal_issues") or [])]
    if fatal:
        causes.append("mesh: " + "; ".join(fatal))
    surface = summary.get("surface") or {}
    if surface.get("available") and not surface.get("ok"):
        issues = [str(x) for x in (surface.get("issues") or [])]
        causes.append("surface: " + ("; ".join(issues) if issues else f"verdict {surface.get('verdict', 'bad')}"))
    base = f"unusable_case(status={status})"
    return f"{base}: {' | '.join(causes)}" if causes else base


def evaluate_trial(
    case_dir: str | Path,
    *,
    config_path: str | Path | None = None,
    max_accept_drift_pct: float = 1.5,
    max_accept_std_pct: float = 5.0,
    window: int = 200,
) -> TrialResult:
    """Evaluate a RapidFOAM case and apply RapidWing's drift/std/sem feasibility gate."""
    from rapidfoam.core import caseconfig
    from rapidfoam.postproc.forces import axis_config_from_dict, find_force_files, read_forces

    base = Path(case_dir)
    summary = evaluate_rapidfoam_case(base, config_path=config_path)

    status = str(summary.get("status", "no_data"))
    usable = bool(summary.get("usable", False))
    sym_factor = float(summary.get("symmetry_factor", 1.0))
    forces = summary.get("forces", {}) or {}
    mesh = summary.get("mesh", {}) or {}
    mesh_stats = mesh.get("stats", {}) or {}
    yplus = summary.get("yplus", {}) or {}

    df_N = forces.get("downforce_N")
    drag_N = forces.get("drag_N")
    ld_ratio = forces.get("ld_ratio")
    cl_a = forces.get("cl")
    cd_a = forces.get("cd")

    # Compute rolling std_pct, drift_pct, and autocorrelation-adjusted sem from force.dat
    cfg = caseconfig.read_case_config(
        config_path=str(config_path) if config_path is not None else None,
        case_dir=base,
    )
    drag_idx, drag_sign, df_idx, df_sign, _, _ = axis_config_from_dict(cfg)
    mon_window = int((cfg.get("monitor") or {}).get("window", window)) if isinstance(cfg, dict) else window

    df_std_pct = drag_std_pct = df_drift_pct = drag_drift_pct = df_sem = drag_sem = None
    force_files = find_force_files(base)
    if force_files:
        _times, raw_drags, raw_dfs = read_forces(force_files, drag_idx, drag_sign, df_idx, df_sign)
        if raw_drags and raw_dfs:
            _dm, drag_std_pct, drag_drift_pct, drag_sem = compute_series_stats(
                raw_drags, window=mon_window, scale=sym_factor
            )
            _fm, df_std_pct, df_drift_pct, df_sem = compute_series_stats(
                raw_dfs, window=mon_window, scale=sym_factor
            )

    cofr = (cfg.get("force_refs") or {}).get("CofR", [0.0, 0.0, 0.0]) if isinstance(cfg, dict) else [0.0, 0.0, 0.0]
    cofr_z = float(cofr[2]) if len(cofr) >= 3 else 0.0
    cm_val, cop_z = _read_cm_and_cop_z(
        base,
        sym_factor=sym_factor,
        downforce_N=df_N,
        cofr_z=cofr_z,
        window=mon_window,
    )

    # Apply convergence & observation-noise feasibility policy
    feasible = False
    reason: str | None = None
    if not usable:
        reason = _unusable_reason(summary, status)
    elif status == "diverged":
        reason = "solver_diverged"
    elif status == "converged":
        feasible = True
    elif status == "completed":
        max_drift = max(
            df_drift_pct if df_drift_pct is not None else float("inf"),
            drag_drift_pct if drag_drift_pct is not None else float("inf"),
        )
        max_std = max(
            df_std_pct if df_std_pct is not None else float("inf"),
            drag_std_pct if drag_std_pct is not None else float("inf"),
        )
        if max_drift < max_accept_drift_pct and max_std < max_accept_std_pct:
            feasible = True
        elif max_drift >= max_accept_drift_pct:
            reason = f"high_drift({max_drift:.2f}% >= {max_accept_drift_pct:.2f}%)"
        else:
            reason = f"high_oscillation({max_std:.2f}% >= {max_accept_std_pct:.2f}%)"
    else:
        reason = f"incomplete_run(status={status})"

    # Extract y+ summary across patches if available (RapidFOAM returns {"available": True, "patches": {...}})
    yp_mean: float | None = None
    yp_max: float | None = None
    if isinstance(yplus, dict) and yplus.get("available"):
        overall = yplus.get("overall")
        if isinstance(overall, dict):
            if isinstance(overall.get("avg"), (int, float)):
                yp_mean = float(overall["avg"])
            elif isinstance(overall.get("mean"), (int, float)):
                yp_mean = float(overall["mean"])
            if isinstance(overall.get("max"), (int, float)):
                yp_max = float(overall["max"])
        patches = yplus.get("patches")
        if yp_mean is None and isinstance(patches, dict) and patches:
            avgs = [
                float(p["average"])
                for p in patches.values()
                if isinstance(p, dict) and isinstance(p.get("average"), (int, float)) and math.isfinite(p["average"])
            ]
            maxs = [
                float(p["max"])
                for p in patches.values()
                if isinstance(p, dict) and isinstance(p.get("max"), (int, float)) and math.isfinite(p["max"])
            ]
            if avgs:
                yp_mean = round(sum(avgs) / len(avgs), 2)
            if maxs:
                yp_max = round(max(maxs), 2)

    return TrialResult(
        case_dir=str(base),
        case_name=str(summary.get("case_name", base.name)),
        status=status,
        usable=usable,
        feasible=feasible,
        infeasible_reason=reason,
        downforce_N=df_N,
        drag_N=drag_N,
        ld_ratio=ld_ratio,
        cl_a=cl_a,
        cd_a=cd_a,
        cm=cm_val,
        cop_z=cop_z,
        downforce_std_pct=df_std_pct,
        drag_std_pct=drag_std_pct,
        downforce_drift_pct=df_drift_pct,
        drag_drift_pct=drag_drift_pct,
        downforce_sem_N=df_sem,
        drag_sem_N=drag_sem,
        parts=dict(forces.get("parts") or {}),
        cell_count=mesh_stats.get("cells"),
        max_non_ortho=mesh_stats.get("max_non_ortho"),
        max_skewness=mesh_stats.get("max_skewness"),
        yplus_mean=yp_mean,
        yplus_max=yp_max,
        raw_summary=summary,
    )


def _num(val: Any) -> float | None:
    """``val`` as a finite float, else ``None``."""
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    f = float(val)
    return f if math.isfinite(f) else None


def convergence_summary(ev: TrialResult) -> dict[str, Any]:
    """Convergence detail for the Studio trial inspector, from an evaluated trial.

    Combines RapidFOAM's ``±%`` variation (the convergence monitor's own measure over its
    trailing window, total and per element), the monitor's stop verdict when it stopped the
    run, solver progress against ``end_time``, and RapidWing's drift / std / SEM noise gate
    for both downforce and drag. Display only: nothing here feeds feasibility.
    """
    from rapidfoam.core import caseconfig

    summary = ev.raw_summary or {}
    forces = summary.get("forces") or {}
    monitor = summary.get("monitor") if isinstance(summary.get("monitor"), dict) else None

    try:
        cfg = caseconfig.read_case_config(case_dir=Path(ev.case_dir))
    except Exception:  # unreadable case_config.json: show what the forces give
        cfg = {}
    mon_cfg = cfg.get("monitor") if isinstance(cfg, dict) and isinstance(cfg.get("monitor"), dict) else {}
    end_time = caseconfig.solver_end_time(cfg) if isinstance(cfg, dict) else None

    parts: dict[str, dict[str, float | None]] = {}
    for name, part in (forces.get("parts") or {}).items():
        if isinstance(part, dict):
            parts[str(name)] = {
                "downforce_variation_pct": _num(part.get("downforce_variation_pct")),
                "drag_variation_pct": _num(part.get("drag_variation_pct")),
            }

    return {
        "status": ev.status,
        "feasible": ev.feasible,
        "infeasible_reason": ev.infeasible_reason,
        "iterations": int(forces.get("iterations") or 0),
        "latest_time": _num(forces.get("latest_time")),
        "end_time": end_time,
        "window": int(mon_cfg.get("window", 200)),
        "threshold_pct": _num(mon_cfg.get("threshold", 0.5)),
        "monitor": monitor,
        "downforce_variation_pct": _num(forces.get("downforce_variation_pct")),
        "drag_variation_pct": _num(forces.get("drag_variation_pct")),
        "downforce_drift_pct": ev.downforce_drift_pct,
        "drag_drift_pct": ev.drag_drift_pct,
        "downforce_std_pct": ev.downforce_std_pct,
        "drag_std_pct": ev.drag_std_pct,
        "downforce_sem_N": ev.downforce_sem_N,
        "drag_sem_N": ev.drag_sem_N,
        "parts": parts,
    }
