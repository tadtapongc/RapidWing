"""Pareto CSV, iso-lap-time SVG plot, Markdown summary, and top-K CAD/STEP winner bundle."""

from __future__ import annotations

import csv
import json
import logging
from html import escape
from pathlib import Path
from typing import Any, Sequence

from rapidwing.cad.step_exporter import build123d_available, export_wing_step
from rapidwing.cad.stl_builder import export_wing_stls
from rapidwing.geometry.multipoint import summarize_multipoint
from rapidwing.geometry.wing import build_wing_geometry
from rapidwing.optimize.container import ContainerEnv, export_step_in_container
from rapidwing.optimize.objectives import (
    compute_hypervolume_2d,
    fidelity_rank_correlation,
    lap_time_score,
    pareto_front,
    select_top_k_for_verification,
)
from rapidwing.optimize.store import StudyStore, TrialRecord
from rapidwing.schema import StudyConfig

log = logging.getLogger(__name__)


def _write_csv(path: Path, rows: Sequence[dict[str, Any]]) -> None:
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    fieldnames: list[str] = []
    seen: set[str] = set()
    for r in rows:
        for k in r.keys():
            if k not in seen:
                seen.add(k)
                fieldnames.append(k)
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for r in rows:
            writer.writerow(r)


def _render_pareto_svg(
    explore_feasible: Sequence[TrialRecord],
    front: Sequence[TrialRecord],
    verify_feasible: Sequence[TrialRecord],
    *,
    drag_weight_k: float,
    title: str,
) -> str:
    """Render a crisp vector SVG scatter plot of Downforce vs. Drag with iso-lap-time contours."""
    w, h = 820, 520
    pad_l, pad_r, pad_t, pad_b = 80, 40, 55, 65
    pw, ph = w - pad_l - pad_r, h - pad_t - pad_b

    all_pts = list(explore_feasible) + list(verify_feasible)
    if not all_pts:
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}">'
            f'<text x="{w//2}" y="{h//2}" text-anchor="middle" font-family="sans-serif">'
            f"No feasible CFD trials yet</text></svg>"
        )

    drs = [float(t.drag_N) for t in all_pts if t.drag_N is not None]
    dfs = [float(t.downforce_N) for t in all_pts if t.downforce_N is not None]
    dr_lo, dr_hi = min(drs), max(drs)
    df_lo, df_hi = min(dfs), max(dfs)
    dr_pad = max((dr_hi - dr_lo) * 0.12, 2.0)
    df_pad = max((df_hi - df_lo) * 0.12, 5.0)
    x0, x1 = max(0.0, dr_lo - dr_pad), dr_hi + dr_pad
    y0, y1 = df_lo - df_pad, df_hi + df_pad

    def sx(drag: float) -> float:
        return pad_l + (drag - x0) / max(x1 - x0, 1e-9) * pw

    def sy(df: float) -> float:
        return pad_t + ph - (df - y0) / max(y1 - y0, 1e-9) * ph

    elems: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        f'<text x="{w/2:.1f}" y="28" text-anchor="middle" font-family="sans-serif" '
        f'font-size="16" font-weight="bold" fill="#111827">{escape(title)}</text>',
        f'<text x="{w/2:.1f}" y="46" text-anchor="middle" font-family="sans-serif" '
        f'font-size="11" fill="#4b5563">Iso-lap-time contours: J = Downforce - {drag_weight_k:g} * Drag</text>',
        f'<rect x="{pad_l}" y="{pad_t}" width="{pw}" height="{ph}" fill="#f9fafb" stroke="#d1d5db"/>',
    ]

    # Grid lines and ticks (5 divisions)
    for i in range(6):
        frac = i / 5.0
        xv = x0 + frac * (x1 - x0)
        yv = y0 + frac * (y1 - y0)
        gx = sx(xv)
        gy = sy(yv)
        elems.append(f'<line x1="{gx:.1f}" y1="{pad_t}" x2="{gx:.1f}" y2="{pad_t+ph}" stroke="#e5e7eb"/>')
        elems.append(f'<line x1="{pad_l}" y1="{gy:.1f}" x2="{pad_l+pw}" y2="{gy:.1f}" stroke="#e5e7eb"/>')
        elems.append(
            f'<text x="{gx:.1f}" y="{pad_t+ph+20}" text-anchor="middle" '
            f'font-family="sans-serif" font-size="11" fill="#374151">{xv:.1f}</text>'
        )
        elems.append(
            f'<text x="{pad_l-10}" y="{gy+4:.1f}" text-anchor="end" '
            f'font-family="sans-serif" font-size="11" fill="#374151">{yv:.1f}</text>'
        )

    # Iso-lap-time lines J = DF - k * Drag => DF = J + k * Drag
    j_vals = [
        lap_time_score(float(t.downforce_N), float(t.drag_N), drag_weight_k)
        for t in all_pts
        if t.downforce_N is not None and t.drag_N is not None
    ]
    j_min, j_max = min(j_vals), max(j_vals)
    j_span = max(j_max - j_min, 10.0)
    for step_i in range(6):
        jv = j_min + (step_i / 5.0) * j_span
        # Clip segment to plot box [x0, x1] x [y0, y1]
        pts_seg: list[tuple[float, float]] = []
        for xv in (x0, x1):
            yv = jv + drag_weight_k * xv
            if y0 <= yv <= y1:
                pts_seg.append((xv, yv))
        if abs(drag_weight_k) > 1e-9:
            for yv in (y0, y1):
                xv = (yv - jv) / drag_weight_k
                if x0 < xv < x1:
                    pts_seg.append((xv, yv))
        if len(pts_seg) >= 2:
            pts_seg.sort(key=lambda p: p[0])
            p_a, p_b = pts_seg[0], pts_seg[-1]
            elems.append(
                f'<line x1="{sx(p_a[0]):.1f}" y1="{sy(p_a[1]):.1f}" '
                f'x2="{sx(p_b[0]):.1f}" y2="{sy(p_b[1]):.1f}" '
                f'stroke="#9ca3af" stroke-dasharray="5,4" stroke-width="1"/>'
            )
            elems.append(
                f'<text x="{sx(p_b[0])-4:.1f}" y="{sy(p_b[1])-4:.1f}" text-anchor="end" '
                f'font-family="sans-serif" font-size="9" fill="#6b7280">J={jv:.0f}</text>'
            )

    # Explore feasible points
    for t in explore_feasible:
        if t.drag_N is None or t.downforce_N is None:
            continue
        elems.append(
            f'<circle cx="{sx(t.drag_N):.1f}" cy="{sy(t.downforce_N):.1f}" r="4.2" '
            f'fill="#60a5fa" fill-opacity="0.75" stroke="#1d4ed8" stroke-width="1"/>'
        )

    # Pareto frontier polyline + vertices
    if front:
        poly_str = " ".join(
            f"{sx(float(t.drag_N)):.1f},{sy(float(t.downforce_N)):.1f}"  # type: ignore[arg-type]
            for t in front
        )
        elems.append(
            f'<polyline points="{poly_str}" fill="none" stroke="#dc2626" stroke-width="2.2"/>'
        )
        for t in front:
            elems.append(
                f'<circle cx="{sx(float(t.drag_N)):.1f}" cy="{sy(float(t.downforce_N)):.1f}" r="5.5" '  # type: ignore[arg-type]
                f'fill="#ef4444" stroke="#7f1d1d" stroke-width="1.5"/>'
            )

    # Stage 2 verified points (green diamonds)
    for t in verify_feasible:
        if t.drag_N is None or t.downforce_N is None:
            continue
        cx, cy = sx(t.drag_N), sy(t.downforce_N)
        r = 6.5
        dpts = f"{cx:.1f},{cy-r:.1f} {cx+r:.1f},{cy:.1f} {cx:.1f},{cy+r:.1f} {cx-r:.1f},{cy:.1f}"
        elems.append(f'<polygon points="{dpts}" fill="#10b981" stroke="#065f46" stroke-width="1.5"/>')

    # Axis labels
    elems.append(
        f'<text x="{pad_l + pw/2:.1f}" y="{h - 16}" text-anchor="middle" '
        f'font-family="sans-serif" font-size="13" font-weight="bold" fill="#111827">Drag (N) [minimize]</text>'
    )
    elems.append(
        f'<text x="22" y="{pad_t + ph/2:.1f}" text-anchor="middle" '
        f'font-family="sans-serif" font-size="13" font-weight="bold" fill="#111827" '
        f'transform="rotate(-90 22 {pad_t + ph/2:.1f})">Downforce (N) [maximize]</text>'
    )

    # Legend
    lx, ly = pad_l + 14, pad_t + 18
    legend_font = 'font-family="sans-serif" font-size="11" fill="#111827"'
    elems.extend([
        f'<rect x="{lx-8}" y="{ly-12}" width="215" height="62" rx="4" '
        'fill="#ffffff" fill-opacity="0.9" stroke="#d1d5db"/>',
        f'<circle cx="{lx+4}" cy="{ly}" r="4.2" fill="#60a5fa" stroke="#1d4ed8"/>',
        f'<text x="{lx+16}" y="{ly+4}" {legend_font}>Explore Feasible ({len(explore_feasible)})</text>',
        f'<circle cx="{lx+4}" cy="{ly+19}" r="5" fill="#ef4444" stroke="#7f1d1d"/>',
        f'<text x="{lx+16}" y="{ly+23}" {legend_font}>Pareto Frontier ({len(front)})</text>',
        f'<polygon points="{lx+4},{ly+33} {lx+10},{ly+39} {lx+4},{ly+45} {lx-2},{ly+39}" '
        'fill="#10b981" stroke="#065f46"/>',
        f'<text x="{lx+16}" y="{ly+43}" {legend_font}>Stage 2 Verified ({len(verify_feasible)})</text>',
    ])

    elems.append("</svg>\n")
    return "\n".join(elems)


def multipoint_rows(trials: Sequence[TrialRecord]) -> list[dict[str, Any]]:
    """Pair finished off-design trials with their nominal and compute the change between them.

    An off-design trial keeps its nominal's ``params``. The nominal is the verified trial of the
    same design, else the exploration one, and must have the same fidelity: across meshes the
    difference would mix numerical bias with aerodynamics.
    """
    nominals: dict[tuple[str, str], TrialRecord] = {}
    off_design: dict[tuple[str, str, str], TrialRecord] = {}

    def _key(t: TrialRecord) -> tuple[str, str]:
        return json.dumps(t.params, sort_keys=True), t.fidelity

    for stage in ("explore", "verify"):
        nominals.update({_key(t): t for t in trials if t.stage == stage and t.state == "COMPLETE" and t.feasible})
    for t in trials:  # a later run of the same check replaces the earlier one
        if t.stage.startswith("multipoint_") and t.state not in ("PENDING", "RUNNING"):
            off_design[(t.stage, *_key(t))] = t

    rows: list[dict[str, Any]] = []
    for (stage, *key), off in off_design.items():
        nom = nominals.get(tuple(key))  # type: ignore[arg-type]
        if nom is None:
            continue
        mode = stage.removeprefix("multipoint_")
        rows.append(
            {
                "nominal_trial_id": nom.trial_id,
                "off_design_trial_id": off.trial_id,
                "off_design_state": off.state,
                "infeasible_reason": off.infeasible_reason,
                "fidelity": off.fidelity,
                **summarize_multipoint(nom, off, mode=mode).to_dict(),  # type: ignore[arg-type]
            }
        )
    return rows


def _multipoint_markdown(rows: list[dict[str, Any]]) -> list[str]:
    def _num(value: float | None, spec: str) -> str:
        return format(value, spec) if value is not None else "—"

    lines = [
        "",
        "## Off-Design Check (DRS open / braking dive)",
        "",
        "| Nominal | Off-design | Mode | DF (N) | Drag (N) | ΔDF % | Drag cut % | CoP shift (mm) | Note |",
        "| ---: | ---: | :--- | ---: | ---: | ---: | ---: | ---: | :--- |",
    ]
    for r in rows:
        cop = r["cop_shift_m"]
        note = "possible ground stall" if r["ground_stall_warning"] else ""
        if r["off_design_state"] != "COMPLETE":
            note = " ".join(f"{r['off_design_state']}: {r['infeasible_reason'] or 'no result'}".split())
        lines.append(
            f"| {r['nominal_trial_id']} | {r['off_design_trial_id']} | {r['mode']} | "
            f"{_num(r['off_design_df_N'], '.2f')} | {_num(r['off_design_drag_N'], '.2f')} | "
            f"{_num(r['df_change_pct'], '+.1f')} | {_num(r['drag_reduction_pct'], '+.1f')} | "
            f"{_num(cop * 1e3 if cop is not None else None, '+.1f')} | {note.replace('|', '/')} |"
        )
    return lines


def generate_study_report(
    study: StudyConfig,
    work_dir: str | Path,
    *,
    export_winners: bool = True,
    export_step: bool = False,
    container: ContainerEnv | None = None,
) -> dict[str, Any]:
    """Generate full Pareto report (CSVs, SVG plot, Markdown report, summary JSON, winner CADs).

    STEP export uses build123d in-process when installed, else ``container`` (an Apptainer image).
    """
    wdir = Path(work_dir)
    rep_dir = wdir / "report"
    rep_dir.mkdir(parents=True, exist_ok=True)

    with StudyStore(wdir / "study.db") as store:
        all_trials = store.list_trials(study.study_name)

    explore = [t for t in all_trials if t.stage == "explore"]
    verify = [t for t in all_trials if t.stage == "verify"]
    explore_feas = [t for t in explore if t.state == "COMPLETE" and t.feasible]
    verify_feas = [t for t in verify if t.state == "COMPLETE" and t.feasible]

    k_weight = study.optimization.lap_time_drag_weight_k
    front = pareto_front(explore_feas, min_downforce_N=study.optimization.min_downforce_N)
    if not front:
        front = pareto_front(explore_feas, min_downforce_N=None)

    top_k = select_top_k_for_verification(
        explore_feas,
        k_count=study.cfd.verify_top_k,
        lap_time_drag_weight_k=k_weight,
        min_downforce_N=study.optimization.min_downforce_N,
    )
    corr = fidelity_rank_correlation(explore_feas, verify_feas)

    # Enrich CSV rows with lap-time scores
    def _row(t: TrialRecord) -> dict[str, Any]:
        d = t.to_flat_dict()
        if t.downforce_N is not None and t.drag_N is not None:
            d[f"lap_time_J_k{k_weight:g}"] = lap_time_score(t.downforce_N, t.drag_N, k_weight)
            d["lap_time_J_skidpad_k0.5"] = lap_time_score(t.downforce_N, t.drag_N, 0.5)
            d["lap_time_J_endurance_k3.0"] = lap_time_score(t.downforce_N, t.drag_N, 3.0)
        return d

    _write_csv(rep_dir / "all_trials.csv", [_row(t) for t in all_trials])
    _write_csv(rep_dir / "pareto.csv", [_row(t) for t in front])

    # Render SVG Pareto + iso-lap-time plot
    svg_text = _render_pareto_svg(
        explore_feas,
        front,
        verify_feas,
        drag_weight_k=k_weight,
        title=f"{study.study_name} — Downforce vs. Drag Pareto Front",
    )
    svg_path = rep_dir / "pareto_iso_laptime.svg"
    svg_path.write_text(svg_text, encoding="utf-8")

    # Compute hypervolume progress
    rp = study.optimization.ref_point or {}
    ref_df = float(rp.get("downforce_N", 0.0))
    ref_dr = float(rp.get("drag_N", 200.0))
    hv = compute_hypervolume_2d(
        [float(t.downforce_N) for t in explore_feas if t.downforce_N is not None],
        [float(t.drag_N) for t in explore_feas if t.drag_N is not None],
        ref_downforce=ref_df,
        ref_drag=ref_dr,
    )

    # Export winner CAD bundle (STLs + JSON + optional smooth NURBS STEP)
    winner_entries: list[dict[str, Any]] = []
    if export_winners and top_k:
        winners_dir = rep_dir / "winners"
        winners_dir.mkdir(parents=True, exist_ok=True)
        for rank, rec in enumerate(top_k, start=1):
            w_sub = winners_dir / f"rank{rank:02d}_trial{rec.trial_id:04d}"
            w_sub.mkdir(parents=True, exist_ok=True)
            design = study.build_design(rec.params, name=f"{study.study_name}_rank{rank:02d}")
            geom = build_wing_geometry(design)
            stl_paths, _ = export_wing_stls(geom, w_sub / "stl", verify=True)
            (w_sub / "design.json").write_text(
                json.dumps(
                    {
                        "rank": rank,
                        "trial_id": rec.trial_id,
                        "downforce_N": rec.downforce_N,
                        "drag_N": rec.drag_N,
                        "ld_ratio": rec.ld_ratio,
                        "lap_time_J": (
                            lap_time_score(rec.downforce_N, rec.drag_N, k_weight)
                            if rec.downforce_N is not None and rec.drag_N is not None
                            else None
                        ),
                        "params": rec.params,
                        "design": design.to_dict(),
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            step_file: str | None = None
            if export_step:
                step_path = w_sub / f"{design.name}.step"
                if build123d_available():
                    step_file = str(export_wing_step(geom, step_path))
                elif container is not None:
                    step_file = str(
                        export_step_in_container(container, study, rec.params, design.name, step_path)
                    )
                elif rank == 1:
                    log.warning("STEP export skipped: build123d not installed and no --container given")
            winner_entries.append(
                {
                    "rank": rank,
                    "trial_id": rec.trial_id,
                    "downforce_N": rec.downforce_N,
                    "drag_N": rec.drag_N,
                    "ld_ratio": rec.ld_ratio,
                    "stl_files": {k: str(v) for k, v in stl_paths.items()},
                    "step_file": step_file,
                }
            )

    # Markdown report
    n_geo_rej = sum(1 for t in explore if t.state == "GEO_INFEASIBLE")
    n_cfd_fail = sum(1 for t in explore if t.state == "CFD_FAILED")
    n_lost = sum(1 for t in explore if t.state == "JOB_LOST")
    lost_note = f"; {n_lost} job(s) lost to a cancel or node failure, not counted" if n_lost else ""
    md_lines = [
        f"# RapidWing Optimization Report — `{study.study_name}`",
        "",
        "## Study Summary",
        f"- **Stage 1 Exploration Trials (CFD):** {len(explore_feas) + n_cfd_fail} "
        f"(`{len(explore_feas)}` feasible, `{n_cfd_fail}` hidden-constraint CFD failures, "
        f"`{n_geo_rej}` pre-CFD geometry rejections at 0 CFD cost){lost_note}",
        f"- **Pareto Frontier Size:** {len(front)}",
        f"- **2D Hypervolume** (ref DF={ref_df:g} N, Drag={ref_dr:g} N): `{hv:.2f}`",
        f"- **Stage 2 Verified Trials:** {len(verify_feas)} / {len(verify)}",
        "",
        "## Pareto Frontier (Stage 1)",
        "",
        f"| Trial | DF (N) | Drag (N) | L/D | J (k={k_weight:g}) | CoP z (m) | DF SEM (N) | Drift % |",
        "| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for t in front:
        j_val = lap_time_score(float(t.downforce_N), float(t.drag_N), k_weight)  # type: ignore[arg-type]
        cop_s = f"{t.cop_z:.3f}" if t.cop_z is not None else "—"
        sem_s = f"{t.downforce_sem_N:.2f}" if t.downforce_sem_N is not None else "—"
        drf_s = f"{t.downforce_drift_pct:.2f}" if t.downforce_drift_pct is not None else "—"
        ld_s = f"{t.ld_ratio:.2f}" if t.ld_ratio is not None else "—"
        md_lines.append(
            f"| {t.trial_id} | {t.downforce_N:.2f} | {t.drag_N:.2f} | {ld_s} | "
            f"{j_val:.2f} | {cop_s} | {sem_s} | {drf_s} |"
        )

    if front:
        md_lines.extend(["", "## Discipline Winners (Iso-Lap-Time `J = DF - k * Drag`)", ""])
        disciplines = (
            ("Skidpad (k=0.5)", 0.5),
            (f"Study Target (k={k_weight:g})", k_weight),
            ("Endurance (k=3.0)", 3.0),
        )
        for label, kw in disciplines:
            best = max(front, key=lambda t: lap_time_score(float(t.downforce_N), float(t.drag_N), kw))  # type: ignore[arg-type]
            md_lines.append(
                f"- **{label}:** Trial `{best.trial_id}` — "
                f"DF = **{best.downforce_N:.1f} N**, Drag = **{best.drag_N:.1f} N**, "
                f"L/D = **{best.downforce_N/max(best.drag_N, 1e-6):.2f}**, "
                f"J = **{lap_time_score(best.downforce_N, best.drag_N, kw):.1f}**"
            )

    if corr["n_pairs"] and int(corr["n_pairs"]) >= 2:
        md_lines.extend([
            "",
            "## Stage 1 → Stage 2 Fidelity Correlation",
            f"- Paired designs: `{corr['n_pairs']}`",
            f"- Spearman ρ (Downforce): `{corr['spearman_downforce']}`",
            f"- Spearman ρ (Drag): `{corr['spearman_drag']}`",
            f"- Spearman ρ (L/D): `{corr['spearman_ld']}`",
            f"- Mean DF bias (fast vs verify): `{corr['mean_df_bias_pct']:.2f}%`",
            f"- Mean Drag bias (fast vs verify): `{corr['mean_drag_bias_pct']:.2f}%`",
        ])

    mp_rows = multipoint_rows(all_trials)
    if mp_rows:
        md_lines.extend(_multipoint_markdown(mp_rows))

    report_md_path = rep_dir / "report.md"
    report_md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    summary: dict[str, Any] = {
        "study_name": study.study_name,
        "explore_feasible_count": len(explore_feas),
        "explore_cfd_failed_count": n_cfd_fail,
        "explore_geo_infeasible_count": n_geo_rej,
        "explore_job_lost_count": n_lost,
        "pareto_count": len(front),
        "hypervolume_2d": hv,
        "verify_feasible_count": len(verify_feas),
        "fidelity_correlation": corr,
        "multipoint": mp_rows,
        "winners": winner_entries,
        "files": {
            "all_trials_csv": str(rep_dir / "all_trials.csv"),
            "pareto_csv": str(rep_dir / "pareto.csv"),
            "pareto_svg": str(svg_path),
            "report_md": str(report_md_path),
        },
    }
    (rep_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary
