"""CFD coupling layer: RapidFOAM adapter, evaluation/noise gate, and local/SLURM runners."""

from __future__ import annotations

from rapidwing.cfd.evaluator import TrialResult, evaluate_trial
from rapidwing.cfd.rapidfoam_adapter import (
    build_rapidfoam_config,
    evaluate_rapidfoam_case,
    generate_case,
)
from rapidwing.cfd.runner import (
    CaseRunner,
    LocalRunner,
    RunHandle,
    RunResult,
    SlurmRunner,
    SshSlurmRunner,
)
from rapidwing.cfd.screen_2d import (
    Screen2DResult,
    build_2d_gmsh_mesh,
    gmsh_available,
    lift_2d_bounds_to_3d,
    run_2d_screen,
    write_2d_openfoam_case,
)

__all__ = [
    "CaseRunner",
    "LocalRunner",
    "RunHandle",
    "RunResult",
    "Screen2DResult",
    "SlurmRunner",
    "SshSlurmRunner",
    "TrialResult",
    "build_2d_gmsh_mesh",
    "build_rapidfoam_config",
    "evaluate_rapidfoam_case",
    "evaluate_trial",
    "generate_case",
    "gmsh_available",
    "lift_2d_bounds_to_3d",
    "run_2d_screen",
    "write_2d_openfoam_case",
]
