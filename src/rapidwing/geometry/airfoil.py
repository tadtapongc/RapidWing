"""Curated .dat airfoil loader, smooth tau=sqrt(s) cubic B-spline fit, morphing, CST, TE/LE closure."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Mapping

import numpy as np
from scipy.interpolate import BSpline, make_interp_spline

from rapidwing.schema import AirfoilCurve, AirfoilSpec

# Default curated airfoil directory at <repo_root>/airfoils
DEFAULT_AIRFOIL_DIR = Path(__file__).resolve().parents[3] / "airfoils"


def list_airfoils(airfoil_dir: Path | None = None) -> list[str]:
    """Return sorted stems of available ``.dat`` airfoils in ``airfoil_dir``."""
    base = airfoil_dir or DEFAULT_AIRFOIL_DIR
    if not base.is_dir():
        return []
    return sorted(p.stem.lower() for p in base.glob("*.dat"))


def resolve_airfoil_path(name_or_path: str | Path, airfoil_dir: Path | None = None) -> Path:
    """Resolve an airfoil name (e.g. ``'s1223'``) or file path to a ``.dat`` file."""
    p = Path(name_or_path)
    if p.is_file():
        return p
    base = airfoil_dir or DEFAULT_AIRFOIL_DIR
    stem = p.stem.lower() if p.suffix.lower() == ".dat" else str(name_or_path).strip().lower()
    candidate = base / f"{stem}.dat"
    if candidate.is_file():
        return candidate
    for existing in base.glob("*.dat"):
        if existing.stem.lower() == stem:
            return existing
    raise FileNotFoundError(
        f"Airfoil {name_or_path!r} not found in {base} (available: {list_airfoils(base)})"
    )


def _parse_numeric_pair(line: str) -> tuple[float, float] | None:
    stripped = line.strip()
    if not stripped or stripped.startswith(("#", "!", "//")):
        return None
    parts = stripped.split()
    if len(parts) < 2:
        return None
    try:
        return float(parts[0]), float(parts[1])
    except ValueError:
        return None


def _dedup_monotonic_x(x: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Sort by x ascending and merge near-duplicate x coordinates."""
    order = np.argsort(x, kind="mergesort")
    xs = x[order]
    ys = y[order]
    out_x: list[float] = [float(xs[0])]
    out_y: list[float] = [float(ys[0])]
    for xi, yi in zip(xs[1:], ys[1:]):
        if float(xi) - out_x[-1] > 1e-7:
            out_x.append(float(xi))
            out_y.append(float(yi))
        else:
            out_y[-1] = 0.5 * (out_y[-1] + float(yi))
    return np.asarray(out_x, dtype=float), np.asarray(out_y, dtype=float)


def load_dat(
    name_or_path: str | Path,
    airfoil_dir: Path | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Load a Selig or Lednicer ``.dat`` airfoil into normalized ``(xu, yu, xl, yl)``.

    Both surfaces are normalized to unit chord ``x in [0, 1]`` with LE at ``(0, 0)``,
    sorted monotonically from LE (0) to TE (1), with ``yu >= yl`` in upright convention.
    """
    path = resolve_airfoil_path(name_or_path, airfoil_dir=airfoil_dir)
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()

    pairs: list[tuple[float, float]] = []
    for idx, line in enumerate(lines):
        pair = _parse_numeric_pair(line)
        if pair is None:
            continue
        # Detect Lednicer counts line (e.g. "65. 65." on line 1)
        if idx <= 2 and pair[0] > 2.0 and pair[1] > 2.0 and not pairs:
            continue
        pairs.append(pair)

    if len(pairs) < 10:
        raise ValueError(f"Airfoil file {path} has too few coordinate pairs ({len(pairs)})")

    pts = np.asarray(pairs, dtype=float)
    x_raw = pts[:, 0]
    y_raw = pts[:, 1]

    # Detect Lednicer (two LE->TE blocks) vs Selig (TE->LE->TE)
    # In Lednicer format, first point is near x=0 and x jumps back to ~0 mid-array.
    le_idx = int(np.argmin(x_raw))
    if x_raw[0] < 0.15:
        # Lednicer: find second jump back near x=0 after passing x>0.8
        split_idx = None
        passed_te = False
        for i in range(1, len(x_raw)):
            if x_raw[i - 1] > 0.8:
                passed_te = True
            if passed_te and x_raw[i] < 0.15:
                split_idx = i
                break
        if split_idx is None:
            raise ValueError(f"Could not split Lednicer airfoil {path}")
        s1_x, s1_y = x_raw[:split_idx], y_raw[:split_idx]
        s2_x, s2_y = x_raw[split_idx:], y_raw[split_idx:]
    else:
        # Selig: TE -> LE -> TE
        s1_x, s1_y = x_raw[: le_idx + 1][::-1], y_raw[: le_idx + 1][::-1]
        s2_x, s2_y = x_raw[le_idx:], y_raw[le_idx:]

    # Normalize chord to [0, 1] and shift LE to (0, 0)
    x_min = min(float(np.min(s1_x)), float(np.min(s2_x)))
    x_max = max(float(np.max(s1_x)), float(np.max(s2_x)))
    chord = x_max - x_min
    if chord <= 1e-9:
        raise ValueError(f"Degenerate airfoil chord in {path}")

    s1_x = (s1_x - x_min) / chord
    s2_x = (s2_x - x_min) / chord
    s1_y = s1_y / chord
    s2_y = s2_y / chord

    # Align LE y to 0.0
    le_y = 0.5 * (float(s1_y[0]) + float(s2_y[0]))
    s1_y = s1_y - le_y
    s2_y = s2_y - le_y

    s1_x, s1_y = _dedup_monotonic_x(s1_x, s1_y)
    s2_x, s2_y = _dedup_monotonic_x(s2_x, s2_y)

    # Ensure s1 is upper (higher mean y) and s2 is lower
    grid = np.linspace(0.05, 0.95, 50)
    if float(np.mean(np.interp(grid, s1_x, s1_y))) < float(np.mean(np.interp(grid, s2_x, s2_y))):
        s1_x, s1_y, s2_x, s2_y = s2_x, s2_y, s1_x, s1_y

    # Clamp exact endpoints
    s1_x[0], s1_y[0] = 0.0, 0.0
    s2_x[0], s2_y[0] = 0.0, 0.0
    s1_x[-1] = 1.0
    s2_x[-1] = 1.0

    return s1_x, s1_y, s2_x, s2_y


def _fit_surface_bspline_tau(x: np.ndarray, y: np.ndarray) -> BSpline:
    """Fit a smooth cubic BSpline in ``tau = sqrt(x)`` so the LE square-root singularity is C^inf."""
    tau = np.sqrt(np.clip(x, 0.0, 1.0))
    tau[0] = 0.0
    tau[-1] = 1.0
    # Ensure strictly increasing tau
    keep = np.ones(len(tau), dtype=bool)
    for i in range(1, len(tau)):
        if tau[i] - tau[i - 1] < 1e-6:
            keep[i] = False
    tau = tau[keep]
    yv = y[keep]
    if tau[-1] < 1.0:
        tau = np.append(tau, 1.0)
        yv = np.append(yv, float(y[-1]))
    k = min(3, len(tau) - 1)
    return make_interp_spline(tau, yv, k=k, bc_type="not-a-knot" if k == 3 else None)


def _cosine_s_grid(n_half: int) -> np.ndarray:
    """Cosine-clustered chordwise grid ``s in [0, 1]`` dense at LE and TE."""
    theta = np.linspace(0.0, math.pi, n_half)
    s = 0.5 * (1.0 - np.cos(theta))
    s[0] = 0.0
    s[-1] = 1.0
    return s


def _bernstein_basis(s: np.ndarray, weights: tuple[float, ...]) -> np.ndarray:
    """Evaluate Kulfan CST class*shape perturbation ``C(s) * S(s)``."""
    n = len(weights) - 1
    c_s = np.sqrt(np.clip(s, 0.0, 1.0)) * (1.0 - np.clip(s, 0.0, 1.0))
    shape = np.zeros_like(s, dtype=float)
    for i, w in enumerate(weights):
        comb = math.comb(n, i)
        shape += w * comb * (s**i) * ((1.0 - s) ** (n - i))
    return c_s * shape


def build_airfoil_curve(
    spec: AirfoilSpec,
    *,
    chord: float,
    inverted: bool = True,
    airfoil_dir: Path | None = None,
) -> AirfoilCurve:
    """Build a canonical smooth ``AirfoilCurve`` from an ``AirfoilSpec``.

    Supports:
      - Named ``.dat`` airfoil
      - Camber-thickness simplex morphing (``spec.morph_weights``)
      - Optional Kulfan CST upper/lower perturbations (``spec.cst_upper`` / ``spec.cst_lower``)
      - Exact finite trailing edge closure (``spec.te_thickness_mm / chord``)
      - Optional minimum LE radius smoothing (``spec.min_le_radius_mm / chord``)
      - Upright (``inverted=False``) or FSAE downforce (``inverted=True``) orientation
    """
    if chord <= 0.0:
        raise ValueError(f"Airfoil chord must be positive, got {chord}")

    n_half = max(41, spec.n_points // 2 + 1)
    s_grid = _cosine_s_grid(n_half)
    tau_grid = np.sqrt(s_grid)

    if spec.morph_weights:
        weights = {k: float(v) for k, v in spec.morph_weights.items() if float(v) > 0.0}
        total_w = sum(weights.values())
        if total_w <= 0.0:
            raise ValueError("morph_weights must have positive total weight")
        camber = np.zeros_like(s_grid)
        half_thick = np.zeros_like(s_grid)
        for af_name, w in weights.items():
            wn = w / total_w
            xu, yu, xl, yl = load_dat(af_name, airfoil_dir=airfoil_dir)
            su = _fit_surface_bspline_tau(xu, yu)(tau_grid)
            sl = _fit_surface_bspline_tau(xl, yl)(tau_grid)
            camber += wn * 0.5 * (su + sl)
            half_thick += wn * 0.5 * np.maximum(su - sl, 0.0)
        yu_eval = camber + half_thick
        yl_eval = camber - half_thick
        label = "morph(" + "+".join(f"{k}:{v/total_w:.2f}" for k, v in sorted(weights.items())) + ")"
    elif spec.name:
        xu, yu, xl, yl = load_dat(spec.name, airfoil_dir=airfoil_dir)
        yu_eval = _fit_surface_bspline_tau(xu, yu)(tau_grid)
        yl_eval = _fit_surface_bspline_tau(xl, yl)(tau_grid)
        label = spec.name
    else:
        # Pure CST airfoil from scratch
        if not spec.cst_upper or not spec.cst_lower:
            raise ValueError("AirfoilSpec requires name, morph_weights, or cst_upper+cst_lower")
        yu_eval = np.zeros_like(s_grid)
        yl_eval = np.zeros_like(s_grid)
        label = "cst"

    # Apply optional CST perturbations (in upright convention: + on upper, - on lower)
    if spec.cst_upper:
        yu_eval = yu_eval + _bernstein_basis(s_grid, spec.cst_upper)
    if spec.cst_lower:
        yl_eval = yl_eval - _bernstein_basis(s_grid, spec.cst_lower)

    # Pin exact LE at (0, 0)
    yu_eval[0] = 0.0
    yl_eval[0] = 0.0

    # Enforce exact finite trailing-edge thickness via smooth linear wedge
    te_rel_target = max(0.0, (spec.te_thickness_mm * 1e-3) / chord)
    current_te = float(yu_eval[-1] - yl_eval[-1])
    delta_te = te_rel_target - current_te
    yu_eval = yu_eval + 0.5 * delta_te * s_grid
    yl_eval = yl_eval - 0.5 * delta_te * s_grid

    # Enforce vectorized positive interior thickness (prevents aft-section crossover)
    # Smooth floor tapers from 0 at LE to te_rel_target at TE
    camber = 0.5 * (yu_eval + yl_eval)
    half_t = 0.5 * (yu_eval - yl_eval)
    min_half_t = 0.5 * te_rel_target * np.maximum(s_grid, 0.25 * np.sqrt(s_grid))
    min_half_t[0] = 0.0
    half_t = np.maximum(half_t, min_half_t)
    yu_eval = camber + half_t
    yl_eval = camber - half_t

    # Fit smooth tau-BSplines to inspect LE radius
    u_spline = _fit_surface_bspline_tau(s_grid, yu_eval)
    l_spline = _fit_surface_bspline_tau(s_grid, yl_eval)

    # LE radius in tau = sqrt(s): y(tau) = a * tau => R_le = 0.5 * a^2
    a_u = float(u_spline.derivative(1)(0.0))
    a_l = float(l_spline.derivative(1)(0.0))
    a_avg = max(0.0, 0.5 * (a_u - a_l))
    le_radius_rel = 0.5 * a_avg * a_avg

    min_le_rel = max(0.0, (spec.min_le_radius_mm * 1e-3) / chord)
    if min_le_rel > le_radius_rel + 1e-9:
        target_a = math.sqrt(2.0 * min_le_rel)
        da = target_a - a_avg
        # Smooth nose thickening vanishing at TE (and preserving TE thickness)
        bump = da * tau_grid * ((1.0 - tau_grid) ** 3)
        yu_eval = yu_eval + bump
        yl_eval = yl_eval - bump
        u_spline = _fit_surface_bspline_tau(s_grid, yu_eval)
        l_spline = _fit_surface_bspline_tau(s_grid, yl_eval)
        a_u = float(u_spline.derivative(1)(0.0))
        a_l = float(l_spline.derivative(1)(0.0))
        a_avg = max(0.0, 0.5 * (a_u - a_l))
        le_radius_rel = 0.5 * a_avg * a_avg

    # Invert for downforce wing (y -> -y), preserving upper >= lower
    if inverted:
        yu_inv = -yl_eval
        yl_inv = -yu_eval
        yu_eval, yl_eval = yu_inv, yl_inv
        u_spline = _fit_surface_bspline_tau(s_grid, yu_eval)
        l_spline = _fit_surface_bspline_tau(s_grid, yl_eval)

    upper_pts = np.column_stack([s_grid, yu_eval])
    lower_pts = np.column_stack([s_grid, yl_eval])

    # Build CCW closed contour in (s, y): TE_upper -> LE -> TE_lower
    # Closing edge TE_lower -> TE_upper is the finite trailing edge face.
    if te_rel_target > 1e-9:
        closed_contour = np.vstack([upper_pts[::-1], lower_pts[1:]])
    else:
        closed_contour = np.vstack([upper_pts[::-1], lower_pts[1:-1]])

    max_thickness_rel = float(np.max(yu_eval - yl_eval))
    actual_te_rel = float(yu_eval[-1] - yl_eval[-1])

    return AirfoilCurve(
        name=label,
        upper_spline=u_spline,
        lower_spline=l_spline,
        upper_pts=upper_pts,
        lower_pts=lower_pts,
        closed_contour=closed_contour,
        te_thickness_rel=actual_te_rel,
        max_thickness_rel=max_thickness_rel,
        le_radius_rel=le_radius_rel,
        inverted=inverted,
    )


def load_airfoil_library(
    names: list[str] | None = None,
    airfoil_dir: Path | None = None,
) -> Mapping[str, tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]]:
    """Load multiple airfoils from disk as a name -> ``(xu, yu, xl, yl)`` mapping."""
    targets = names if names is not None else list_airfoils(airfoil_dir)
    return {name: load_dat(name, airfoil_dir=airfoil_dir) for name in targets}
