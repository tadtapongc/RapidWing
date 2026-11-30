"""Parametric wing geometry engine: airfoils, 2D multi-element sections, 3D wing, constraints."""

from __future__ import annotations

from rapidwing.geometry.airfoil import (
    DEFAULT_AIRFOIL_DIR,
    build_airfoil_curve,
    list_airfoils,
    load_dat,
)
from rapidwing.geometry.constraints import (
    ConstraintViolation,
    ValidationResult,
    validate_wing_geometry,
)
from rapidwing.geometry.multipoint import (
    MultipointReport,
    apply_braking_dive,
    apply_dirty_air,
    apply_drs_open,
    drs_open_constraints,
    summarize_multipoint,
)
from rapidwing.geometry.section import layout_station_elements
from rapidwing.geometry.wing import build_wing_geometry

__all__ = [
    "DEFAULT_AIRFOIL_DIR",
    "ConstraintViolation",
    "MultipointReport",
    "ValidationResult",
    "apply_braking_dive",
    "apply_dirty_air",
    "apply_drs_open",
    "build_airfoil_curve",
    "build_wing_geometry",
    "drs_open_constraints",
    "layout_station_elements",
    "list_airfoils",
    "load_dat",
    "summarize_multipoint",
    "validate_wing_geometry",
]
