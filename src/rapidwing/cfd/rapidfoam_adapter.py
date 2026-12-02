"""Single coupling seam between RapidWing and RapidFOAM (zero edits to RapidFOAM)."""

from __future__ import annotations

import copy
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


def resolve_study_domain_box(
    design: WingDesign,
    *,
    ground_mode: str,
    fidelity: str = "fast",
) -> dict[str, list[float]]:
    """Derive a study-constant domain box from ``design.rules_box``.

    Locking ``"auto"`` domain sizing to ``rules_box`` instead of each trial's
    individual STL bounds guarantees identical tunnel blockage and background
    grid alignment across every trial in an optimization study while still
    adapting automatically to any wing geometry/scale.
    """
    rb = design.rules_box
    up_fac, down_fac, lat_fac, top_fac = _FIDELITY_PADDING.get(fidelity, _FIDELITY_PADDING["standard"])
    ex = max(float(rb.max[0]) - float(rb.min[0]), 0.1)
    ey = max(float(rb.max[1]) - float(rb.min[1]), 0.1)
    ez = max(float(rb.max[2]) - float(rb.min[2]), 0.1)

    has_ground = ground_mode == "moving"
    min_x = 0.0
    max_x = round(float(rb.max[0]) + lat_fac * max(0.1, float(rb.max[0]) - min_x), 4)
    min_y = 0.0 if has_ground else round(float(rb.min[1]) - top_fac * ey, 4)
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
) -> float:
    """Derive a study-constant ``base_cell_size`` from ``design.rules_box``."""
    rb = design.rules_box
    max_extent = max(
        float(rb.max[0]) - float(rb.min[0]),
        float(rb.max[1]) - float(rb.min[1]),
        float(rb.max[2]) - float(rb.min[2]),
        0.1,
    )
    cpl = _FIDELITY_CELLS_PER_LENGTH.get(fidelity, _FIDELITY_CELLS_PER_LENGTH["standard"])
    return round(max_extent / cpl, 4)


def build_rapidfoam_config(
    design: WingDesign,
    cfd_cfg: CfdConfig,
    *,
    fidelity: str | None = None,
    reconstruct: str = "none",
    case_name: str | None = None,
) -> dict[str, Any]:
    """Build an in-memory RapidFOAM config dict matching ``rapidfoam.config.DEFAULT_CONFIG``."""
    resolved_fidelity = fidelity or cfd_cfg.explore_fidelity
    ground_mode = cfd_cfg.ground_mode
    if design.wing_type == "front" and ground_mode != "moving":
        ground_mode = "moving"

    mesh_params = copy.deepcopy(cfd_cfg.mesh_params)
    if cfd_cfg.base_cell_size is not None:
        mesh_params["base_cell_size"] = float(cfd_cfg.base_cell_size)
    elif mesh_params.get("base_cell_size") in (None, "auto"):
        mesh_params["base_cell_size"] = resolve_study_base_cell_size(design, fidelity=resolved_fidelity)
    mesh_params.setdefault("auto_gap", True)
    mesh_params.setdefault("auto_size", True)
    mesh_params.setdefault("auto_feature_angle", True)

    snap_cfg = copy.deepcopy(cfd_cfg.snap)
    snap_cfg.setdefault("multiRegionFeatureSnap", True)

    layers_cfg = copy.deepcopy(cfd_cfg.layers)
    layers_cfg.setdefault("n_layers", 4)
    layers_cfg.setdefault("expansion_ratio", 1.15)
    layers_cfg.setdefault("y_plus_target", 30)
    if ground_mode == "moving":
        layers_cfg.setdefault("ground_layers", True)

    # Gap-safe prism stack cap: never let boundary layers from facing airfoil surfaces
    # collide inside tight multi-element slot gaps (<= 25% of min slot gap per wall).
    slot_gaps = [float(el.slot_gap) for el in design.elements[1:] if el.slot_gap is not None and el.slot_gap > 0]
    if slot_gaps and "max_stack_m" not in layers_cfg:
        layers_cfg["max_stack_m"] = round(0.25 * min(slot_gaps), 6)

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

    domain_box_dict = (
        cfd_cfg.domain_box.to_dict()
        if cfd_cfg.domain_box is not None
        else resolve_study_domain_box(design, ground_mode=ground_mode, fidelity=resolved_fidelity)
    )

    slurm_cfg = copy.deepcopy(cfd_cfg.slurm)

    cfg: dict[str, Any] = {
        "case_name": case_name or design.name,
        "fidelity": resolved_fidelity,
        "symmetry_plane": 0.0,
        "domain_box": domain_box_dict,
        "flow": {
            "velocity": float(cfd_cfg.velocity),
            "direction": "-z",
            "ground": ground_mode == "moving",
            "ground_mode": ground_mode,
        },
        "outputs": {
            "drag_axis": "-z",
            "downforce_axis": "-y",
        },
        "turbulence": {
            "model": "kOmegaSST",
            "intensity": float(cfd_cfg.turbulence_intensity),
        },
        "force_refs": force_refs,
        "mesh_params": mesh_params,
        "snap": snap_cfg,
        "parallel": {
            "n_procs": int(cfd_cfg.n_procs),
        },
        "solver": {
            "reconstruct": reconstruct,
        },
        "monitor": {
            "fail_on_divergence": True,
        },
        "field_outputs": {
            "wall_shear_stress": True,
            "y_plus": True,
        },
    }
    if cfd_cfg.domain_box is None and ground_mode == "moving":
        cfg["ground_plane"] = 0.0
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
