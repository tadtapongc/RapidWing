"""Multi-objective metrics, exact 2D hypervolume, Pareto selection, and fidelity rank correlation."""

from __future__ import annotations

import math
from typing import Sequence

import numpy as np
from scipy.stats import spearmanr

from rapidwing.optimize.store import TrialRecord


def lap_time_score(downforce_N: float, drag_N: float, drag_weight_k: float = 2.0) -> float:
    """Linearized FSAE lap-time merit function ``J = DF - k * Drag`` (higher is faster)."""
    return float(downforce_N) - float(drag_weight_k) * float(drag_N)


def pareto_front(
    trials: Sequence[TrialRecord],
    *,
    min_downforce_N: float | None = None,
    cop_z_bounds: tuple[float, float] | None = None,
) -> list[TrialRecord]:
    """Return non-dominated feasible trials (maximize ``downforce_N``, minimize ``drag_N``).

    Output is sorted by ascending ``drag_N`` (equivalently ascending ``downforce_N``).
    """
    candidates: list[TrialRecord] = []
    for t in trials:
        if not t.feasible or t.downforce_N is None or t.drag_N is None:
            continue
        if min_downforce_N is not None and t.downforce_N < min_downforce_N:
            continue
        if cop_z_bounds is not None and t.cop_z is not None:
            if not (cop_z_bounds[0] <= t.cop_z <= cop_z_bounds[1]):
                continue
        candidates.append(t)

    if not candidates:
        return []

    # Sort by drag ascending, then downforce descending
    candidates.sort(key=lambda t: (float(t.drag_N), -float(t.downforce_N)))  # type: ignore[arg-type]

    front: list[TrialRecord] = []
    best_df = -float("inf")
    for t in candidates:
        df = float(t.downforce_N)  # type: ignore[arg-type]
        if df > best_df + 1e-9:
            front.append(t)
            best_df = df
    return front


def compute_hypervolume_2d(
    downforce: Sequence[float] | np.ndarray,
    drag: Sequence[float] | np.ndarray,
    *,
    ref_downforce: float,
    ref_drag: float,
) -> float:
    """Exact 2D hypervolume for (maximize ``downforce``, minimize ``drag``) relative to ref point."""
    df_arr = np.asarray(downforce, dtype=float)
    dr_arr = np.asarray(drag, dtype=float)
    mask = (df_arr > ref_downforce) & (dr_arr < ref_drag) & np.isfinite(df_arr) & np.isfinite(dr_arr)
    if not np.any(mask):
        return 0.0

    # Filter to non-dominated points sorted by drag ascending
    pts = sorted(zip(dr_arr[mask].tolist(), df_arr[mask].tolist()), key=lambda p: (p[0], -p[1]))
    nd: list[tuple[float, float]] = []
    best_df = ref_downforce
    for dr, df in pts:
        if df > best_df:
            nd.append((dr, df))
            best_df = df

    # Sum horizontal strips from each Pareto point to the next higher-downforce point
    hv = 0.0
    prev_df = ref_downforce
    for dr, df in nd:
        hv += (ref_drag - dr) * (df - prev_df)
        prev_df = df
    return float(hv)


def select_top_k_for_verification(
    trials: Sequence[TrialRecord],
    *,
    k_count: int = 5,
    lap_time_drag_weight_k: float = 2.0,
    min_downforce_N: float | None = None,
) -> list[TrialRecord]:
    """Select up to ``k_count`` diverse Stage 2 verification candidates from the Pareto frontier.

    Always prioritizes:
      1. Best lap-time merit ``J = DF - k * Drag`` winner,
      2. Max-downforce Pareto extreme (Skidpad / high-DF corner),
      3. Max L/D Pareto point (efficiency knee),
      4. Remaining slots filled by furthest-point spacing along normalized Pareto arc length.
    """
    front = pareto_front(trials, min_downforce_N=min_downforce_N)
    if not front:
        # Fallback if min_downforce_N filtered everything out
        front = pareto_front(trials, min_downforce_N=None)
    if len(front) <= k_count:
        return list(front)

    selected_ids: list[int] = []
    selected: list[TrialRecord] = []

    def _add(rec: TrialRecord) -> None:
        if rec.trial_id not in selected_ids and len(selected) < k_count:
            selected_ids.append(rec.trial_id)
            selected.append(rec)

    # 1. Best lap-time score J
    best_j = max(
        front,
        key=lambda t: lap_time_score(float(t.downforce_N), float(t.drag_N), lap_time_drag_weight_k),  # type: ignore[arg-type]
    )
    _add(best_j)

    # 2. Max downforce extreme
    _add(front[-1])

    # 3. Max L/D point
    best_ld = max(
        front,
        key=lambda t: (float(t.downforce_N) / max(float(t.drag_N), 1e-6)),  # type: ignore[arg-type]
    )
    _add(best_ld)

    # 4. Furthest-point sampling in normalized (DF, Drag) space for remaining slots
    dfs = np.array([float(t.downforce_N) for t in front], dtype=float)  # type: ignore[arg-type]
    drs = np.array([float(t.drag_N) for t in front], dtype=float)  # type: ignore[arg-type]
    df_span = max(float(np.ptp(dfs)), 1e-6)
    dr_span = max(float(np.ptp(drs)), 1e-6)
    norm_pts = np.column_stack([(dfs - dfs.min()) / df_span, (drs - drs.min()) / dr_span])

    while len(selected) < k_count:
        sel_indices = [i for i, t in enumerate(front) if t.trial_id in selected_ids]
        best_idx = None
        best_min_dist = -1.0
        for i, t in enumerate(front):
            if t.trial_id in selected_ids:
                continue
            dmin = min(float(np.linalg.norm(norm_pts[i] - norm_pts[j])) for j in sel_indices)
            if dmin > best_min_dist:
                best_min_dist = dmin
                best_idx = i
        if best_idx is None:
            break
        _add(front[best_idx])

    return selected


def fidelity_rank_correlation(
    fast_trials: Sequence[TrialRecord],
    verify_trials: Sequence[TrialRecord],
) -> dict[str, float | int | None]:
    """Compute Spearman rank correlation between paired ``fast`` and ``standard/fine`` trials."""
    fast_by_hash = {
        t.design_hash: t
        for t in fast_trials
        if t.feasible and t.downforce_N is not None and t.drag_N is not None
    }
    pairs: list[tuple[TrialRecord, TrialRecord]] = []
    for vt in verify_trials:
        if vt.feasible and vt.downforce_N is not None and vt.drag_N is not None:
            ft = fast_by_hash.get(vt.design_hash)
            if ft is not None:
                pairs.append((ft, vt))

    if len(pairs) < 2:
        return {
            "n_pairs": len(pairs),
            "spearman_downforce": None,
            "spearman_drag": None,
            "spearman_ld": None,
            "mean_df_bias_pct": None,
            "mean_drag_bias_pct": None,
        }

    f_df = np.array([float(a.downforce_N) for a, _ in pairs])  # type: ignore[arg-type]
    v_df = np.array([float(b.downforce_N) for _, b in pairs])  # type: ignore[arg-type]
    f_dr = np.array([float(a.drag_N) for a, _ in pairs])  # type: ignore[arg-type]
    v_dr = np.array([float(b.drag_N) for _, b in pairs])  # type: ignore[arg-type]
    f_ld = f_df / np.maximum(f_dr, 1e-6)
    v_ld = v_df / np.maximum(v_dr, 1e-6)

    def _rho(x: np.ndarray, y: np.ndarray) -> float | None:
        if np.std(x) < 1e-12 or np.std(y) < 1e-12:
            return None
        val = float(spearmanr(x, y).statistic)
        return val if math.isfinite(val) else None

    df_bias = float(np.mean(100.0 * (f_df - v_df) / np.maximum(np.abs(v_df), 1e-6)))
    dr_bias = float(np.mean(100.0 * (f_dr - v_dr) / np.maximum(np.abs(v_dr), 1e-6)))

    return {
        "n_pairs": len(pairs),
        "spearman_downforce": _rho(f_df, v_df),
        "spearman_drag": _rho(f_dr, v_dr),
        "spearman_ld": _rho(f_ld, v_ld),
        "mean_df_bias_pct": df_bias,
        "mean_drag_bias_pct": dr_bias,
    }
