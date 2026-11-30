"""CAD exporters: pure-NumPy watertight STL builder and optional build123d NURBS STEP exporter."""

from __future__ import annotations

from rapidwing.cad.step_exporter import build123d_available, export_wing_step
from rapidwing.cad.stl_builder import (
    MeshQualityReport,
    TriMesh,
    build_wing_meshes,
    check_mesh_watertight,
    export_combined_stl,
    export_wing_stls,
)

__all__ = [
    "MeshQualityReport",
    "TriMesh",
    "build123d_available",
    "build_wing_meshes",
    "check_mesh_watertight",
    "export_combined_stl",
    "export_wing_step",
    "export_wing_stls",
]
