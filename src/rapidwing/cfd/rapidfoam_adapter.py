"""Single coupling seam between RapidWing and RapidFOAM (zero edits to RapidFOAM)."""

from __future__ import annotations

import copy
import math
from dataclasses import replace
from pathlib import Path
from typing import Any, Mapping

from rapidwing.schema import CfdConfig, WingDesign

_FIDELITY_PADDING: dict[str, tuple[float, float, float, float]] = {
    # (upstream, downstream, lateral, top/bottom) matching RapidFOAM compute_domain_box
    "fast": (3.0, 6.0, 3.0, 3.0),
    "standard": (4.0, 8.0, 4.0, 4.0),
    "fine": (5.0, 10.0, 5.0, 5.0),
}

_FIDELITY_CELLS_PER_LENGTH: dict[str, float] = {
    "fast": 20.0,
    "standard": 30.0,
    "fine": 37.5,
}


_FIDELITY_RUN_SIZE: dict[str, tuple[int, int]] = {
    # (end_time, maxGlobalCells) matching RapidFOAM FIDELITY_PRESETS
    "fast": (800, 10_000_000),
    "standard": (2500, 20_000_000),
    "fine": (2500, 32_000_000),
}

# Walltime cost model, measured on the CU eScience cluster (16 ranks, 3-element rear wing). A job
# can land on any node, so the constants are for the slowest one, cpu-x3850x6-01: 6M to 20M cells
# solved at 3.5e-5 to 4.5e-5 core-s per cell-iteration and usually meshed at 4.3e-3 to 5.5e-3
# core-s per cell (9.2e-3 once). cpu-sr850-01 is about half that. Cell count is taken as
# snappyHexMesh's maxGlobalCells cap, which standard runs reach.
_SOLVE_CORE_SECONDS_PER_CELL_ITER = 4.5e-5
_MESH_CORE_SECONDS_PER_CELL = 5.5e-3
_WALLTIME_OVERHEAD_S = 1800.0
_WALLTIME_SAFETY = 1.25
_WALLTIME_MIN_S = 4 * 3600
_WALLTIME_MAX_S = 14 * 24 * 3600  # cu_hpc QoS limit


def _format_slurm_time(seconds: float) -> str:
    """Format seconds as a SLURM ``D-HH:MM:SS`` limit, rounded up to the whole hour."""
    hours = int(-(-seconds // 3600))
    days, hours = divmod(hours, 24)
    return f"{days}-{hours:02d}:00:00" if days else f"{hours:02d}:00:00"


def estimate_slurm_walltime(
    fidelity: str,
    *,
    n_procs: int,
    end_time: float | None = None,
    max_cells: float | None = None,
) -> str:
    """Estimate a SLURM walltime that fits meshing plus the full ``end_time`` iterations.

    RapidFOAM's presets use a fixed walltime per fidelity (standard: 8 h), which is
    independent of core count; at 16 ranks a 20M-cell standard run needs ~22 h for
    2500 iterations and was killed by TIMEOUT. The convergence monitor usually stops
    earlier, but the limit must cover a run that never meets its criterion.
    """
    preset_end, preset_cells = _FIDELITY_RUN_SIZE.get(fidelity, _FIDELITY_RUN_SIZE["standard"])
    iters = float(end_time) if end_time not in (None, "") else float(preset_end)
    cells = float(max_cells) if max_cells not in (None, "") else float(preset_cells)
    cores = max(int(n_procs), 1)
    seconds = (
        cells * _MESH_CORE_SECONDS_PER_CELL / cores
        + cells * iters * _SOLVE_CORE_SECONDS_PER_CELL_ITER / cores
        + _WALLTIME_OVERHEAD_S
    ) * _WALLTIME_SAFETY
    return _format_slurm_time(min(max(seconds, _WALLTIME_MIN_S), _WALLTIME_MAX_S))


# In a grid study the volume cells grow with ratio^3 and the surface and layer cells with ratio^2.
# For the rear wing's 6.1M-cell fast mesh that adds up to about ratio^2.5.
_GRID_CELL_GROWTH = 2.5


def _scale_memory(size: str, factor: float) -> str:
    """Scale a SLURM memory size such as ``2G``, rounded up to a whole unit."""
    text = size.strip()
    digits = text.rstrip("KMGTkmgt")
    return f"{math.ceil(round(float(digits) * factor, 6))}{text[len(digits):]}"


def resolve_study_domain_box(
    design: WingDesign,
    *,
    ground_mode: str,
    fidelity: str = "fast",
    domain_overrides: Mapping[str, Any] | None = None,
) -> dict[str, list[float]]:
    """Derive a study-constant domain box from ``design.rules_box``.

    Locking ``"auto"`` domain sizing to ``rules_box`` instead of each trial's
    individual STL bounds guarantees identical tunnel blockage and background
    grid alignment across every trial in an optimization study while still
    adapting automatically to any wing geometry/scale.
    """
    rb = design.rules_box
    up_fac, down_fac, lat_fac, top_fac = _FIDELITY_PADDING.get(fidelity, _FIDELITY_PADDING["standard"])
    ov = domain_overrides or {}
    if ov.get("upstream_factor") is not None:
        up_fac = float(ov["upstream_factor"])
    if ov.get("downstream_factor") is not None:
        down_fac = float(ov["downstream_factor"])
    if ov.get("lateral_factor") is not None:
        lat_fac = float(ov["lateral_factor"])
    if ov.get("top_factor") is not None:
        top_fac = float(ov["top_factor"])
    bottom_fac = float(ov["bottom_factor"]) if ov.get("bottom_factor") is not None else top_fac

    ey = max(float(rb.max[1]) - float(rb.min[1]), 0.1)
    ez = max(float(rb.max[2]) - float(rb.min[2]), 0.1)

    has_ground = ground_mode in ("moving", "fixed", "stationary")
    sym_x = float(ov["symmetry_plane"]) if ov.get("symmetry_plane") is not None else 0.0
    min_x = sym_x
    max_x = round(float(rb.max[0]) + lat_fac * max(0.1, float(rb.max[0]) - min_x), 4)
    if ov.get("ground_plane") is not None:
        min_y = round(float(ov["ground_plane"]), 4)
    elif has_ground:
        min_y = 0.0
    else:
        min_y = round(float(rb.min[1]) - bottom_fac * ey, 4)
    max_y = round(float(rb.max[1]) + top_fac * ey, 4)
    # Flow is along -z: downstream is -z, upstream is +z
    min_z = round(float(rb.min[2]) - down_fac * ez, 4)
    max_z = round(float(rb.max[2]) + up_fac * ez, 4)
    return {
        "min": [min_x, min_y, min_z],
        "max": [max_x, max_y, max_z],
    }


def resolve_study_base_cell_size(
    design: WingDesign,
    *,
    fidelity: str = "fast",
    cells_per_length: float | None = None,
) -> float:
    """Derive a study-constant ``base_cell_size`` from ``design.rules_box``."""
    rb = design.rules_box
    max_extent = max(
        float(rb.max[0]) - float(rb.min[0]),
        float(rb.max[1]) - float(rb.min[1]),
        float(rb.max[2]) - float(rb.min[2]),
        0.1,
    )
    cpl = (
        float(cells_per_length)
        if cells_per_length is not None and float(cells_per_length) > 0
        else _FIDELITY_CELLS_PER_LENGTH.get(fidelity, _FIDELITY_CELLS_PER_LENGTH["standard"])
    )
    return round(max_extent / cpl, 4)


def build_rapidfoam_config(
    design: WingDesign,
    cfd_cfg: CfdConfig,
    *,
    fidelity: str | None = None,
    reconstruct: str | None = "none",
    case_name: str | None = None,
) -> dict[str, Any]:
    """Build an in-memory RapidFOAM config dict matching ``rapidfoam.config.DEFAULT_CONFIG``."""
    resolved_fidelity = fidelity or cfd_cfg.explore_fidelity
    ground_mode = cfd_cfg.ground_mode
    if design.wing_type == "front" and ground_mode == "slip":
        ground_mode = "moving"
    has_ground = ground_mode in ("moving", "fixed", "stationary")
    rf_ground_mode = "stationary" if ground_mode == "fixed" else ground_mode

    domain_ov = copy.deepcopy(cfd_cfg.domain) if cfd_cfg.domain else {}
    domain_mode = cfd_cfg.domain_mode
    if cfd_cfg.domain_box is not None and domain_mode != "stl":
        domain_mode = "custom"

    mesh_params = copy.deepcopy(cfd_cfg.mesh_params)
    explicit_cpl = mesh_params.get("cells_per_length")
    if cfd_cfg.base_cell_size is not None:
        mesh_params["base_cell_size"] = float(cfd_cfg.base_cell_size)
    elif mesh_params.get("base_cell_size") in (None, "auto"):
        if domain_mode == "stl":
            mesh_params["base_cell_size"] = "auto"
        else:
            mesh_params["base_cell_size"] = resolve_study_base_cell_size(
                design,
                fidelity=resolved_fidelity,
                cells_per_length=float(explicit_cpl) if explicit_cpl not in (None, "") else None,
            )
    mesh_params.setdefault("auto_gap", True)
    mesh_params.setdefault("auto_size", True)
    mesh_params.setdefault("auto_feature_angle", True)

    snap_cfg = copy.deepcopy(cfd_cfg.snap)
    snap_cfg.setdefault("multiRegionFeatureSnap", True)

    layers_cfg = copy.deepcopy(cfd_cfg.layers)
    layers_cfg.setdefault("n_layers", 4)
    layers_cfg.setdefault("expansion_ratio", 1.15)
    if "y_plus_target" not in layers_cfg and "first_layer_thickness" not in layers_cfg:
        layers_cfg["y_plus_target"] = 30
    if has_ground:
        layers_cfg.setdefault("ground_layers", True)

    # Gap-safe prism stack cap: never let boundary layers from facing airfoil surfaces
    # collide inside tight multi-element slot gaps (<= 25% of min slot gap per wall).
    slot_gaps = [float(el.slot_gap) for el in design.elements[1:] if el.slot_gap is not None and el.slot_gap > 0]
    if slot_gaps and layers_cfg.get("max_stack_m") in (None, "auto", ""):
        layers_cfg["max_stack_m"] = round(0.25 * min(slot_gaps), 6)
    elif layers_cfg.get("max_stack_m") in ("auto", ""):
        layers_cfg.pop("max_stack_m", None)

    force_refs = copy.deepcopy(cfd_cfg.force_refs)
    force_refs.setdefault("Aref", 1.0)
    force_refs.setdefault("lRef", 1.0)
    if force_refs.get("CofR") in (None, "auto"):
        rb = design.rules_box
        force_refs["CofR"] = [
            0.0,
            round(0.5 * (rb.min[1] + rb.max[1]), 4),
            round(0.5 * (rb.min[2] + rb.max[2]), 4),
        ]

    if domain_mode == "custom" and cfd_cfg.domain_box is not None:
        domain_box_val: Any = cfd_cfg.domain_box.to_dict()
    elif domain_mode == "stl":
        domain_box_val = "auto"
    else:
        domain_box_val = resolve_study_domain_box(
            design,
            ground_mode=ground_mode,
            fidelity=resolved_fidelity,
            domain_overrides=domain_ov,
        )

    turb_cfg: dict[str, Any] = {
        "model": "kOmegaSST",
        "intensity": float(cfd_cfg.turbulence_intensity),
    }
    if cfd_cfg.turbulence:
        for k, v in cfd_cfg.turbulence.items():
            if v not in (None, ""):
                turb_cfg[k] = v

    solver_cfg: dict[str, Any] = {}
    if cfd_cfg.solver:
        for k, v in cfd_cfg.solver.items():
            if v not in (None, ""):
                solver_cfg[k] = v
    if reconstruct is not None:
        solver_cfg.setdefault("reconstruct", reconstruct)
    else:
        solver_cfg.setdefault("reconstruct", "latest")
    # Robustness defaults:
    # - Keep only 1 time directory per rank during exploration (reconstruct="none") to halve HPC disk usage.
    # - Give fast trials a 1000-iter ceiling (the early-stop convergence monitor still stops
    #   clean trials at ~450-650 iters).
    if solver_cfg.get("reconstruct") == "none":
        solver_cfg.setdefault("purge_write", 1)
    if resolved_fidelity == "fast":
        solver_cfg.setdefault("end_time", 1000)

    monitor_cfg: dict[str, Any] = {"fail_on_divergence": True}
    if cfd_cfg.monitor:
        for k, v in cfd_cfg.monitor.items():
            if v not in (None, ""):
                monitor_cfg[k] = v

    field_outputs_cfg: dict[str, Any] = {
        "wall_shear_stress": True,
        "y_plus": True,
    }
    if cfd_cfg.field_outputs:
        for k, v in cfd_cfg.field_outputs.items():
            if v is not None:
                field_outputs_cfg[k] = bool(v)

    slurm_cfg = copy.deepcopy(cfd_cfg.slurm)

    parallel_cfg: dict[str, Any] = {"n_procs": int(cfd_cfg.n_procs)}
    if cfd_cfg.parallel:
        for k, v in cfd_cfg.parallel.items():
            if v not in (None, ""):
                parallel_cfg[k] = v
    if slurm_cfg.get("time") in (None, "", "auto"):
        slurm_cfg["time"] = estimate_slurm_walltime(
            resolved_fidelity,
            n_procs=int(parallel_cfg["n_procs"]),
            end_time=solver_cfg.get("end_time"),
            max_cells=mesh_params.get("maxGlobalCells"),
        )

    sym_plane = float(domain_ov["symmetry_plane"]) if domain_ov.get("symmetry_plane") is not None else 0.0
    cfg: dict[str, Any] = {
        "case_name": case_name or design.name,
        "fidelity": resolved_fidelity,
        "symmetry_plane": sym_plane,
        "domain_box": domain_box_val,
        "flow": {
            "velocity": float(cfd_cfg.velocity),
            "direction": "-z",
            "ground_mode": rf_ground_mode,
        },
        "outputs": {
            "drag_axis": "-z",
            "downforce_axis": "-y",
        },
        "turbulence": turb_cfg,
        "force_refs": force_refs,
        "mesh_params": mesh_params,
        "snap": snap_cfg,
        "parallel": parallel_cfg,
        "solver": solver_cfg,
        "monitor": monitor_cfg,
        "field_outputs": field_outputs_cfg,
    }
    # Forward domain padding factors & ground plane/clearance overrides
    padding_keys = ("upstream_factor", "downstream_factor", "lateral_factor", "top_factor", "bottom_factor")
    padding_dict = {k: float(domain_ov[k]) for k in padding_keys if domain_ov.get(k) not in (None, "")}
    if padding_dict:
        cfg["domain"] = padding_dict
    if domain_ov.get("ground_plane") not in (None, ""):
        cfg["ground_plane"] = float(domain_ov["ground_plane"])
    elif domain_mode != "custom" and has_ground:
        cfg["ground_plane"] = 0.0
    if domain_ov.get("ground_clearance") not in (None, ""):
        cfg["ground_clearance"] = float(domain_ov["ground_clearance"])

    if cfd_cfg.fluid:
        fluid_clean = {k: float(v) for k, v in cfd_cfg.fluid.items() if v not in (None, "")}
        if fluid_clean:
            cfg["fluid"] = fluid_clean
    if cfd_cfg.mesh_regions:
        cfg["mesh_regions"] = copy.deepcopy(cfd_cfg.mesh_regions)
    if layers_cfg:
        cfg["layers"] = layers_cfg
    if slurm_cfg:
        cfg["slurm"] = slurm_cfg

    return cfg


def generate_case(
    design: WingDesign,
    cfd_cfg: CfdConfig,
    stl_paths: Mapping[str, Path | str],
    case_dir: str | Path,
    *,
    project_dir: str | Path | None = None,
    fidelity: str | None = None,
    reconstruct: str = "none",
    case_name: str | None = None,
    dry_run: bool = False,
) -> Path | None:
    """Generate an OpenFOAM case via ``rapidfoam.casegen.builder.build_case_from_dict``."""
    from rapidfoam.casegen.builder import build_case_from_dict

    out_case = Path(case_dir)
    proj = Path(project_dir) if project_dir is not None else out_case.parent
    cfg = build_rapidfoam_config(
        design,
        cfd_cfg,
        fidelity=fidelity,
        reconstruct=reconstruct,
        case_name=case_name or out_case.name,
    )
    return build_case_from_dict(
        cfg,
        project_dir=proj,
        stl_paths=stl_paths,
        case_dir=out_case,
        dry_run=dry_run,
    )


def evaluate_rapidfoam_case(
    case_dir: str | Path,
    config_path: str | Path | None = None,
) -> dict[str, Any]:
    """Evaluate a completed RapidFOAM case via ``rapidfoam.postproc.summary.evaluate_case``."""
    from rapidfoam.postproc.summary import evaluate_case

    return evaluate_case(case_dir, config_path=config_path)


def preview_rapidfoam_plan(
    design: WingDesign,
    cfd_cfg: CfdConfig,
    stl_paths: Mapping[str, Path | str],
    *,
    fidelity: str | None = None,
    reconstruct: str | None = None,
) -> dict[str, Any]:
    """Compute RapidFOAM's full resolved mesh/layer/solver plan in memory (zero case writes)."""
    from rapidfoam.config import effective_config, user_set, validate
    from rapidfoam.core.faces import face_assignments
    from rapidfoam.geometry.stl import EdgeStats, FeatureAngleStats, stl_analyze_full
    from rapidfoam.meshing.domain import compute_domain_box
    from rapidfoam.meshing.plan import apply_plan_to_cfg, build_mesh_plan
    from rapidfoam.meshing.presets import FIDELITY_PRESETS, apply_fidelity_preset

    raw_user = build_rapidfoam_config(
        design,
        cfd_cfg,
        fidelity=fidelity,
        reconstruct=reconstruct,
    )
    explicit_stls = {
        (k.rsplit(".", 1)[0] if "." in k else k): Path(v)
        for k, v in stl_paths.items()
    }
    raw_user["stl_files"] = [f"{stem}.stl" for stem in explicit_stls]

    cfg = effective_config(raw_user)
    proj_dir = next(iter(explicit_stls.values())).parent if explicit_stls else Path.cwd()
    errors, warnings = validate(cfg, proj_dir, stl_paths=explicit_stls or None)

    def _is_set(section: str, key: str) -> bool:
        return user_set(raw_user, section, key)

    stl_names = list(explicit_stls.keys())
    cfg["stl_names"] = stl_names
    cfg["domain_faces"] = face_assignments(cfg)

    all_min = [float("inf")] * 3
    all_max = [float("-inf")] * 3
    edge_stats = EdgeStats()
    angle_stats = FeatureAngleStats()
    edge_stats_by_stem: dict[str, EdgeStats] = {}
    extents_by_stem: dict[str, list[float]] = {}
    tri_counts: dict[str, int] = {}

    for stem, path in explicit_stls.items():
        _solid, n_tri, bbox, stats, angles = stl_analyze_full(path)
        tri_counts[stem] = int(n_tri)
        edge_stats_by_stem[stem] = stats
        edge_stats.merge(stats)
        angle_stats.merge(angles)
        smin, smax = bbox
        extents_by_stem[stem] = [smax[i] - smin[i] for i in range(3)]
        for i in range(3):
            all_min[i] = min(all_min[i], smin[i])
            all_max[i] = max(all_max[i], smax[i])

    combined_bounds = (
        (all_min[0], all_min[1], all_min[2]),
        (all_max[0], all_max[1], all_max[2]),
    )
    if cfg.get("domain_box") in ("auto", None) or not isinstance(cfg.get("domain_box"), dict):
        cfg["domain_box"] = compute_domain_box(cfg, combined_bounds)

    apply_fidelity_preset(cfg, _is_set)
    preset = FIDELITY_PRESETS.get(cfg.get("fidelity", "standard"), FIDELITY_PRESETS["standard"])
    base_surface_level = list(cfg.get("mesh_params", {}).get("surface_level", preset["surface_level"]))
    base_edge_level = int(cfg.get("mesh_params", {}).get("edge_level", preset["edge_level"]))

    plan = build_mesh_plan(
        cfg,
        combined_bounds,
        feature_stats=edge_stats,
        angle_stats=angle_stats,
        explicit_feature_angle=_is_set("feature_extract", "includedAngle"),
        explicit_first_layer=_is_set("layers", "first_layer_thickness"),
        explicit_min_thickness=_is_set("layers", "min_thickness"),
        stl_names=stl_names,
        per_surface_stats=edge_stats_by_stem,
        per_surface_extents=extents_by_stem,
        base_surface_level=base_surface_level,
        base_edge_level=base_edge_level,
    )
    apply_plan_to_cfg(cfg, plan)

    mp = cfg.get("mesh_params", {})
    bc = mp.get("block_cells") or [0, 0, 0]
    block_total = int(bc[0]) * int(bc[1]) * int(bc[2]) if len(bc) == 3 else 0
    layer_overrides = mp.get("layer_overrides") or {}
    default_n_layers = int((cfg.get("layers") or {}).get("n_layers", 4))
    surface_levels_raw = mp.get("surface_levels") or {}
    per_surface: list[dict[str, Any]] = []
    for stem in stl_names:
        info = surface_levels_raw.get(stem) or {}
        per_surface.append(
            {
                "name": stem,
                "triangles": tri_counts.get(stem, 0),
                "surface_level": list(info.get("surface_level", mp.get("surface_level", [3, 5]))),
                "edge_level": int(info.get("edge_level", mp.get("edge_level", 5))),
                "n_layers": int(layer_overrides.get(stem, default_n_layers)),
                "overridden": stem in (cfd_cfg.mesh_regions or {}),
            }
        )

    return {
        "valid": len(errors) == 0,
        "errors": list(errors),
        "warnings": list(warnings),
        "fidelity": cfg.get("fidelity", "fast"),
        "geometry_bounds": {
            "min": [round(v, 4) for v in all_min],
            "max": [round(v, 4) for v in all_max],
        },
        "domain_box": cfg["domain_box"],
        "ground_mode": cfg["flow"]["ground_mode"],
        "ground_enabled": cfg["flow"].get("ground_mode", "moving") != "slip",
        "symmetry_plane": float(cfg.get("symmetry_plane", 0.0)),
        "force_refs": cfg.get("force_refs", {}),
        "mesh_params": {
            "base_cell_size": mp.get("base_cell_size"),
            "surface_level": mp.get("surface_level"),
            "edge_level": mp.get("edge_level"),
            "block_cells": list(bc),
            "block_cell_count": block_total,
            "refinement_regions": list(mp.get("refinement_regions") or []),
            "distance_levels": list(mp.get("distance_levels") or []),
            "resolveFeatureAngle": mp.get("resolveFeatureAngle"),
            "auto_gap": bool(mp.get("auto_gap", True)),
            "auto_size": mp.get("auto_size"),
            "grading_info": mp.get("grading_info"),
        },
        "per_surface": per_surface,
        "layers": {
            "n_layers": (cfg.get("layers") or {}).get("n_layers"),
            "expansion_ratio": (cfg.get("layers") or {}).get("expansion_ratio"),
            "y_plus_target": (cfg.get("layers") or {}).get("y_plus_target"),
            "max_stack_m": (cfg.get("layers") or {}).get("max_stack_m"),
            "two_pass": (cfg.get("layers") or {}).get("two_pass"),
            "ground_layers": (cfg.get("layers") or {}).get("ground_layers"),
            "ground_n_layers": (cfg.get("layers") or {}).get("ground_n_layers"),
            "resolved": dict(plan.layer_spec.resolved),
        },
        "solver": dict(cfg.get("solver") or {}),
        "monitor": dict(cfg.get("monitor") or {}),
        "turbulence": dict(cfg.get("turbulence") or {}),
        "fluid": dict(cfg.get("fluid") or {}),
        "rapidfoam_config": raw_user,
    }


def generate_grid_study_cases(
    design: WingDesign,
    cfd_cfg: CfdConfig,
    stl_paths: Mapping[str, Path | str],
    out_root: str | Path,
    *,
    base_name: str,
    base_preset: str = "fast",
    levels: tuple[int, ...] = (20, 26, 34),
) -> list[dict[str, Any]]:
    """Generate a Richardson grid-independence study using RapidFOAM's planner.

    Every mesh keeps the refinement level settings of the coarsest one. Left to ``auto_size``, each
    mesh would choose its own levels and the wing surface could get coarser while the background gets
    finer. Known problem: the background cells shrink by the same ratio, but snappyHexMesh still
    chooses within each surface's level range, so the wing surface does not refine evenly. Don't
    calculate a Richardson estimate from these meshes yet.
    """
    import json

    from rapidfoam.casegen.builder import build_case_from_dict
    from rapidfoam.meshing.presets import FIDELITY_PRESETS
    from rapidfoam.postproc.gridstudy import configure_refinement_study

    root = Path(out_root)
    root.mkdir(parents=True, exist_ok=True)
    cfg_base = build_rapidfoam_config(
        design,
        cfd_cfg,
        fidelity=base_preset,
        reconstruct=None,
        case_name=base_name,
    )
    # Grid study varies cells_per_length; clear pinned base_cell_size so each rung scales cleanly
    cfg_base.setdefault("mesh_params", {}).pop("base_cell_size", None)

    coarsest = min(levels)
    coarse_mesh = {k: v for k, v in cfd_cfg.mesh_params.items() if k != "base_cell_size"}
    coarse_mesh["cells_per_length"] = coarsest
    coarse_plan = preview_rapidfoam_plan(
        design,
        replace(cfd_cfg, base_cell_size=None, mesh_params=coarse_mesh),
        stl_paths,
        fidelity=base_preset,
    )
    regions = cfg_base.setdefault("mesh_regions", {})
    for part in coarse_plan["per_surface"]:
        regions[part["name"]] = {
            **(regions.get(part["name"]) or {}),
            "surface_level": part["surface_level"],
            "edge_level": part["edge_level"],
        }

    base_cfg_path = root / f"{base_name}_base_config.json"
    base_cfg_path.write_text(json.dumps(cfg_base, indent=2), encoding="utf-8")

    preset_block = FIDELITY_PRESETS.get(base_preset, FIDELITY_PRESETS["standard"])
    variants = configure_refinement_study(
        base_cfg_path,
        base_name=base_name,
        levels=levels,
        out_dir=root / "configs",
        co_refine_surface=False,
        preset=preset_block,
    )
    coarse_cap = float(cfd_cfg.mesh_params.get("maxGlobalCells") or preset_block["maxGlobalCells"])
    coarse_mem = str(cfd_cfg.slurm.get("mem_per_cpu") or preset_block["slurm_mem_per_cpu"])

    generated: list[dict[str, Any]] = []
    for var in variants:
        v_cfg_path = Path(var["config_path"])
        v_cfg = json.loads(v_cfg_path.read_text(encoding="utf-8"))
        ratio = var["cells_per_length"] / coarsest
        # Cells grow by at most ratio^3, so a mesh reaches this cap only if the coarsest reached its own.
        cap = math.ceil(coarse_cap * ratio**3)
        v_cfg["overrides"]["mesh_params"]["maxGlobalCells"] = cap
        slurm = v_cfg["overrides"].setdefault("slurm", {})
        slurm["mem_per_cpu"] = _scale_memory(coarse_mem, ratio**_GRID_CELL_GROWTH)
        if cfd_cfg.slurm.get("time") in (None, "", "auto"):
            slurm["time"] = estimate_slurm_walltime(
                base_preset,
                n_procs=int(v_cfg["parallel"]["n_procs"]),
                end_time=v_cfg["overrides"]["solver"]["end_time"],
                max_cells=cap,
            )
        else:
            slurm["time"] = cfd_cfg.slurm["time"]
        v_cfg_path.write_text(json.dumps(v_cfg, indent=4) + "\n", encoding="utf-8")
        v_name = str(var.get("case_name") or v_cfg.get("case_name") or v_cfg_path.stem)
        case_dir = root / v_name
        build_case_from_dict(
            v_cfg,
            project_dir=root,
            stl_paths=stl_paths,
            case_dir=case_dir,
        )
        generated.append(
            {
                "label": str(var.get("label", v_name)),
                "case_name": v_name,
                "cells_per_length": var.get("cells_per_length"),
                "case_dir": str(case_dir),
                "config_path": str(v_cfg_path),
            }
        )
    return generated
