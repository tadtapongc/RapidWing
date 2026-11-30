"""Single coupling seam between RapidWing and RapidFOAM (zero edits to RapidFOAM)."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Mapping

from rapidwing.schema import CfdConfig, WingDesign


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
    mesh_params["base_cell_size"] = float(cfd_cfg.base_cell_size)
    mesh_params.setdefault("auto_gap", True)

    snap_cfg = copy.deepcopy(cfd_cfg.snap)
    snap_cfg.setdefault("multiRegionFeatureSnap", True)

    layers_cfg = copy.deepcopy(cfd_cfg.layers)
    if ground_mode == "moving":
        layers_cfg.setdefault("ground_layers", True)

    force_refs = copy.deepcopy(cfd_cfg.force_refs)
    force_refs.setdefault("Aref", 1.0)
    force_refs.setdefault("lRef", 1.0)
    force_refs.setdefault("CofR", [0.0, 0.85, -0.15])

    slurm_cfg = copy.deepcopy(cfd_cfg.slurm)

    cfg: dict[str, Any] = {
        "case_name": case_name or design.name,
        "fidelity": resolved_fidelity,
        "symmetry_plane": 0.0,
        "domain_box": cfd_cfg.domain_box.to_dict(),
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
