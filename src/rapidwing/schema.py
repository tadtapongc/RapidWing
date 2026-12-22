"""Core dataclasses and JSON schemas for RapidWing designs, geometry, and studies."""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, Iterable, Literal

import numpy as np
from scipy.interpolate import BSpline

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Box3D:
    """Axis-aligned 3D bounding box in RapidWing coordinates (x=span, y=up, z=-flow)."""

    min: tuple[float, float, float]
    max: tuple[float, float, float]

    def __post_init__(self) -> None:
        if len(self.min) != 3 or len(self.max) != 3:
            raise ValueError("Box3D min/max must be 3-tuples (x, y, z)")
        for ax, (lo, hi) in zip(("x", "y", "z"), zip(self.min, self.max)):
            if lo >= hi:
                raise ValueError(f"Box3D invalid {ax} bounds: {lo} >= {hi}")

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Box3D:
        return cls(
            min=tuple(float(v) for v in data["min"]),  # type: ignore[arg-type]
            max=tuple(float(v) for v in data["max"]),  # type: ignore[arg-type]
        )

    def to_dict(self) -> dict[str, list[float]]:
        return {"min": list(self.min), "max": list(self.max)}


@dataclass(frozen=True)
class AirfoilSpec:
    """Airfoil definition: named .dat, camber-thickness morphing, or CST perturbation."""

    name: str | None = "s1223"
    morph_weights: dict[str, float] | None = None
    cst_upper: tuple[float, ...] | None = None
    cst_lower: tuple[float, ...] | None = None
    te_thickness_mm: float = 1.5
    min_le_radius_mm: float = 0.0
    n_points: int = 180

    @classmethod
    def from_value(cls, value: str | dict[str, Any], *, te_thickness_mm: float = 1.5) -> AirfoilSpec:
        if isinstance(value, str):
            return cls(name=value, te_thickness_mm=te_thickness_mm)
        return cls(
            name=value.get("name"),
            morph_weights=(
                {str(k): float(v) for k, v in value["morph_weights"].items()}
                if value.get("morph_weights") is not None
                else None
            ),
            cst_upper=(
                tuple(float(v) for v in value["cst_upper"])
                if value.get("cst_upper") is not None
                else None
            ),
            cst_lower=(
                tuple(float(v) for v in value["cst_lower"])
                if value.get("cst_lower") is not None
                else None
            ),
            te_thickness_mm=float(value.get("te_thickness_mm", te_thickness_mm)),
            min_le_radius_mm=float(value.get("min_le_radius_mm", 0.0)),
            n_points=int(value.get("n_points", 180)),
        )

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": self.name,
            "te_thickness_mm": self.te_thickness_mm,
            "min_le_radius_mm": self.min_le_radius_mm,
            "n_points": self.n_points,
        }
        if self.morph_weights is not None:
            out["morph_weights"] = dict(self.morph_weights)
        if self.cst_upper is not None:
            out["cst_upper"] = list(self.cst_upper)
        if self.cst_lower is not None:
            out["cst_lower"] = list(self.cst_lower)
        return out


@dataclass(frozen=True)
class ElementSpec:
    """Single airfoil element in a multi-element wing stack."""

    name: str
    airfoil: AirfoilSpec
    chord: float
    aoa_deg: float = 0.0
    slot_gap: float | None = None       # required for flap i >= 1 (m)
    slot_overlap: float | None = None   # required for flap i >= 1 (m)
    te_thickness_mm: float = 1.5
    min_spar_thickness_mm: float | None = None
    chord_ratio: float | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, main_chord: float | None = None) -> ElementSpec:
        te_mm = float(data.get("te_thickness_mm", 1.5))
        chord = data.get("chord")
        chord_ratio = data.get("chord_ratio")
        if chord is None:
            if chord_ratio is not None and main_chord is not None:
                chord = float(chord_ratio) * float(main_chord)
            else:
                raise ValueError(f"Element {data.get('name')!r} requires 'chord' or 'chord_ratio'")
        return cls(
            name=str(data["name"]),
            airfoil=AirfoilSpec.from_value(data["airfoil"], te_thickness_mm=te_mm),
            chord=float(chord),
            aoa_deg=float(data.get("aoa_deg", 0.0)),
            slot_gap=float(data["slot_gap"]) if data.get("slot_gap") is not None else None,
            slot_overlap=(
                float(data["slot_overlap"]) if data.get("slot_overlap") is not None else None
            ),
            te_thickness_mm=te_mm,
            min_spar_thickness_mm=(
                float(data["min_spar_thickness_mm"])
                if data.get("min_spar_thickness_mm") is not None
                else None
            ),
            chord_ratio=float(chord_ratio) if chord_ratio is not None else None,
        )

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": self.name,
            "airfoil": self.airfoil.to_dict(),
            "chord": self.chord,
            "aoa_deg": self.aoa_deg,
            "te_thickness_mm": self.te_thickness_mm,
        }
        if self.slot_gap is not None:
            out["slot_gap"] = self.slot_gap
        if self.slot_overlap is not None:
            out["slot_overlap"] = self.slot_overlap
        if self.min_spar_thickness_mm is not None:
            out["min_spar_thickness_mm"] = self.min_spar_thickness_mm
        if self.chord_ratio is not None:
            out["chord_ratio"] = self.chord_ratio
        return out


@dataclass(frozen=True)
class FootplateSpec:
    """Horizontal ground-effect footplate flange at the base of a Front Wing endplate."""

    enabled: bool = False
    width_m: float = 0.045       # outboard/inboard horizontal flange width (m)
    thickness_m: float = 0.005   # vertical plate thickness (m)
    inboard_fraction: float = 0.7  # fraction extending inboard toward symmetry plane
    z_margin_m: float = 0.0

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> FootplateSpec:
        if not data:
            return cls()
        return cls(
            enabled=bool(data.get("enabled", True)),
            width_m=float(data.get("width_m", 0.045)),
            thickness_m=float(data.get("thickness_m", 0.005)),
            inboard_fraction=float(data.get("inboard_fraction", 0.7)),
            z_margin_m=float(data.get("z_margin_m", 0.0)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "width_m": self.width_m,
            "thickness_m": self.thickness_m,
            "inboard_fraction": self.inboard_fraction,
            "z_margin_m": self.z_margin_m,
        }


@dataclass(frozen=True)
class StationTransformSpec:
    """Spanwise station variation applied to base elements for multi-station 3D lofting."""

    x: float
    chord_scale: float = 1.0
    aoa_offset_deg: float = 0.0
    z_offset_m: float = 0.0
    y_offset_m: float = 0.0

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> StationTransformSpec:
        return cls(
            x=float(data["x"]),
            chord_scale=float(data.get("chord_scale", 1.0)),
            aoa_offset_deg=float(data.get("aoa_offset_deg", 0.0)),
            z_offset_m=float(data.get("z_offset_m", 0.0)),
            y_offset_m=float(data.get("y_offset_m", 0.0)),
        )

    def to_dict(self) -> dict[str, float]:
        return {
            "x": self.x,
            "chord_scale": self.chord_scale,
            "aoa_offset_deg": self.aoa_offset_deg,
            "z_offset_m": self.z_offset_m,
            "y_offset_m": self.y_offset_m,
        }


@dataclass(frozen=True)
class StationSpec:
    """Spanwise station for multi-station 3D wing lofting."""

    x: float
    elements: tuple[ElementSpec, ...]
    anchor_z: float | None = None
    anchor_y: float | None = None
    ride_height_m: float | None = None


@dataclass(frozen=True)
class EndplateSpec:
    """Endplate sizing, edge-radius, and wing-junction policy."""

    mode: Literal["fixed_box", "auto_envelope"] = "fixed_box"
    thickness_m: float = 0.006
    junction_mode: Literal["embed", "planar_trim"] = "embed"
    embed_m: float = 0.002
    le_radius_m: float = 0.003
    margin_m: float = 0.020
    enabled: bool = True

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> EndplateSpec:
        if not data:
            return cls()
        return cls(
            mode=data.get("mode", "fixed_box"),
            thickness_m=float(data.get("thickness_m", 0.006)),
            junction_mode=data.get("junction_mode", "embed"),
            embed_m=float(data.get("embed_m", 0.002)),
            le_radius_m=float(data.get("le_radius_m", 0.003)),
            margin_m=float(data.get("margin_m", 0.020)),
            enabled=bool(data.get("enabled", True)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "thickness_m": self.thickness_m,
            "junction_mode": self.junction_mode,
            "embed_m": self.embed_m,
            "le_radius_m": self.le_radius_m,
            "margin_m": self.margin_m,
            "enabled": self.enabled,
        }


@dataclass(frozen=True)
class ConstraintConfig:
    """Pre-CFD geometric, structural, FSAE regulatory, and meshability constraints."""

    min_slot_gap_m: float = 0.008
    min_element_clearance_m: float = 0.006
    min_te_thickness_mm: float = 1.5
    min_le_radius_mm: float = 0.0
    min_spar_thickness_mm: float = 10.0
    gurney_min_height_mm: float = 3.0
    gurney_thickness_mm: float = 1.5
    min_monotone_aoa_deg: float = 5.0
    finest_edge_cell_m: float | None = None
    min_endplate_le_radius_m: float = 0.003
    box_margin_m: float = 0.002

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> ConstraintConfig:
        if not data:
            return cls()
        return cls(
            min_slot_gap_m=float(data.get("min_slot_gap_m", 0.008)),
            min_element_clearance_m=float(data.get("min_element_clearance_m", 0.006)),
            min_te_thickness_mm=float(data.get("min_te_thickness_mm", 1.5)),
            min_le_radius_mm=float(data.get("min_le_radius_mm", 0.0)),
            min_spar_thickness_mm=float(data.get("min_spar_thickness_mm", 10.0)),
            gurney_min_height_mm=float(data.get("gurney_min_height_mm", 3.0)),
            gurney_thickness_mm=float(data.get("gurney_thickness_mm", 1.5)),
            min_monotone_aoa_deg=float(data.get("min_monotone_aoa_deg", 5.0)),
            finest_edge_cell_m=(
                float(data["finest_edge_cell_m"])
                if data.get("finest_edge_cell_m") is not None
                else None
            ),
            min_endplate_le_radius_m=float(data.get("min_endplate_le_radius_m", 0.003)),
            box_margin_m=float(data.get("box_margin_m", 0.002)),
        )

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "min_slot_gap_m": self.min_slot_gap_m,
            "min_element_clearance_m": self.min_element_clearance_m,
            "min_te_thickness_mm": self.min_te_thickness_mm,
            "min_le_radius_mm": self.min_le_radius_mm,
            "min_spar_thickness_mm": self.min_spar_thickness_mm,
            "gurney_min_height_mm": self.gurney_min_height_mm,
            "gurney_thickness_mm": self.gurney_thickness_mm,
            "min_monotone_aoa_deg": self.min_monotone_aoa_deg,
            "min_endplate_le_radius_m": self.min_endplate_le_radius_m,
            "box_margin_m": self.box_margin_m,
        }
        if self.finest_edge_cell_m is not None:
            out["finest_edge_cell_m"] = self.finest_edge_cell_m
        return out


@dataclass(frozen=True)
class WingDesign:
    """Complete parametric specification of a single FSAE multi-element wing candidate."""

    name: str
    wing_type: Literal["rear", "front"]
    half_span: float
    elements: tuple[ElementSpec, ...]
    rules_box: Box3D
    endplate: EndplateSpec = field(default_factory=EndplateSpec)
    footplate: FootplateSpec = field(default_factory=FootplateSpec)
    anchor_mode: Literal["auto_pack", "fixed", "ride_height"] = "auto_pack"
    anchor_z: float = 0.15
    anchor_y: float = 0.65
    ride_height_m: float | None = None
    gurney_height_mm: float = 0.0
    gurney_thickness_mm: float = 1.5
    keepout_boxes: tuple[Box3D, ...] = ()
    stations: tuple[StationSpec, ...] | None = None
    pack_margin_m: float = 0.005

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": self.name,
            "wing_type": self.wing_type,
            "half_span": self.half_span,
            "anchor_mode": self.anchor_mode,
            "anchor_z": self.anchor_z,
            "anchor_y": self.anchor_y,
            "ride_height_m": self.ride_height_m,
            "gurney_height_mm": self.gurney_height_mm,
            "gurney_thickness_mm": self.gurney_thickness_mm,
            "pack_margin_m": self.pack_margin_m,
            "endplate": self.endplate.to_dict(),
            "footplate": self.footplate.to_dict(),
            "rules_box": self.rules_box.to_dict(),
            "keepout_boxes": [b.to_dict() for b in self.keepout_boxes],
            "elements": [e.to_dict() for e in self.elements],
        }
        if self.stations is not None:
            out["stations"] = [
                {
                    "x": st.x,
                    "anchor_z": st.anchor_z,
                    "anchor_y": st.anchor_y,
                    "ride_height_m": st.ride_height_m,
                    "elements": [e.to_dict() for e in st.elements],
                }
                for st in self.stations
            ]
        return out

    def content_hash(self) -> str:
        """Deterministic geometry-only hash (excludes cosmetic design ``name``)."""
        d = self.to_dict()
        d.pop("name", None)
        payload = json.dumps(d, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


@dataclass
class AirfoilCurve:
    """Canonical smooth unit-chord airfoil representation (inverted or upright).

    Normalized local airfoil coordinates (s in [0, 1] from LE to TE):
      - ``s``: chordwise parameter (0 at LE, 1 at TE)
      - ``upper_spline`` / ``lower_spline``: cubic BSplines over ``s in [0, 1]``
        where ``y_upper(s) >= y_lower(s)`` for an upright airfoil; for an inverted
        downforce wing, ``y_upper`` is the pressure (top) surface and ``y_lower``
        is the suction (bottom) surface, still maintaining ``y_upper >= y_lower``.
      - ``upper_pts`` / ``lower_pts``: (N_half, 2) arrays ``[s, y]`` from LE to TE.
      - ``closed_contour``: (M, 2) ordered CCW contour starting at TE_upper -> LE -> TE_lower
        (does not repeat first vertex; explicit finite TE segment closes TE_lower -> TE_upper).
    """

    name: str
    upper_spline: BSpline
    lower_spline: BSpline
    upper_pts: np.ndarray
    lower_pts: np.ndarray
    closed_contour: np.ndarray
    te_thickness_rel: float
    max_thickness_rel: float
    le_radius_rel: float
    inverted: bool = True


@dataclass
class ElementSection2D:
    """Positioned 2D wing element in world (z, y) coordinates.

    Convention: flow is in ``-z``, so LE is toward ``+z`` and TE toward ``-z``.
    ``+y`` is vertical up; inverted wing generates force toward ``-y`` (downforce).
    """

    name: str
    chord: float
    aoa_deg: float
    le_zy: tuple[float, float]
    te_zy: tuple[float, float]
    upper_zy: np.ndarray         # (N_half, 2) from LE to TE in world (z, y)
    lower_zy: np.ndarray         # (N_half, 2) from LE to TE in world (z, y)
    contour_zy: np.ndarray       # (M, 2) closed CCW polygon in (z, y), no duplicate endpoint
    te_thickness_m: float
    max_thickness_m: float
    le_radius_m: float
    slot_gap_target_m: float | None = None
    slot_gap_actual_m: float | None = None
    slot_overlap_m: float | None = None
    gurney_zy: np.ndarray | None = None  # optional 4-pt closed polygon if merged/attached


@dataclass
class StationGeometry:
    """Resolved 2D multi-element geometry at a single spanwise coordinate ``x``."""

    x: float
    elements: list[ElementSection2D]


@dataclass
class WingGeometry:
    """Single-source 3D wing geometry shared by both STL and NURBS STEP exporters."""

    design: WingDesign
    stations: list[StationGeometry]
    endplate_outline_zy: np.ndarray | None   # (K, 2) CCW polygon in (z, y)
    endplate_x_inner: float
    endplate_x_outer: float
    rules_box: Box3D
    keepout_boxes: tuple[Box3D, ...] = ()
    footplate_box: Box3D | None = None       # optional horizontal footplate bounding box

    @property
    def element_names(self) -> list[str]:
        return [el.name for el in self.stations[0].elements]


@dataclass(frozen=True)
class CfdConfig:
    """RapidFOAM CFD configuration embedded in a study."""

    explore_fidelity: str = "fast"
    verify_fidelity: str = "standard"
    verify_top_k: int = 5
    velocity: float = 20.0
    ground_mode: Literal["slip", "moving", "fixed"] = "slip"
    turbulence_intensity: float = 0.005
    force_refs: dict[str, Any] = field(
        default_factory=lambda: {"Aref": 1.0, "lRef": 1.0, "CofR": "auto"}
    )
    domain_mode: Literal["rules_box", "stl", "custom"] = "rules_box"
    domain_box: Box3D | None = None
    domain: dict[str, Any] = field(default_factory=dict)
    base_cell_size: float | None = None
    mesh_params: dict[str, Any] = field(
        default_factory=lambda: {
            "auto_gap": True,
            "auto_size": True,
            "auto_feature_angle": True,
            "max_surface_level": 6,
        }
    )
    mesh_regions: dict[str, Any] = field(default_factory=dict)
    snap: dict[str, Any] = field(default_factory=lambda: {"multiRegionFeatureSnap": True})
    layers: dict[str, Any] = field(
        default_factory=lambda: {"n_layers": 4, "expansion_ratio": 1.15, "y_plus_target": 30}
    )
    fluid: dict[str, Any] = field(default_factory=dict)
    turbulence: dict[str, Any] = field(default_factory=dict)
    solver: dict[str, Any] = field(default_factory=dict)
    monitor: dict[str, Any] = field(default_factory=dict)
    field_outputs: dict[str, Any] = field(default_factory=dict)
    parallel: dict[str, Any] = field(default_factory=dict)
    n_procs: int = 16
    slurm: dict[str, Any] = field(
        default_factory=lambda: {
            "exclude": "cpu-dx360m4-[01-02]",
            "openfoam_module": ["GCC/11.3.0", "OpenMPI/4.1.4-GCC-11.3.0"],
            "openfoam_source": "$HOME/OpenFOAM/OpenFOAM-v2606/etc/bashrc",
        }
    )

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> CfdConfig:
        if not data:
            return cls()
        raw_gm = data.get("ground_mode")
        if raw_gm is None:
            raw_gm = "moving" if data.get("ground", False) else "slip"
        raw_db = data.get("domain_box")
        parsed_db = Box3D.from_dict(raw_db) if isinstance(raw_db, dict) else None
        raw_dm = data.get("domain_mode")
        if raw_dm in ("rules_box", "stl", "custom"):
            domain_mode = raw_dm
        else:
            domain_mode = "custom" if parsed_db is not None else "rules_box"
        raw_bc = data.get("base_cell_size")
        parsed_bc = None if raw_bc in (None, "auto", "") else float(raw_bc)
        turb = dict(data.get("turbulence") or {})
        raw_ti = data.get("turbulence_intensity", turb.get("intensity", 0.005))
        return cls(
            explore_fidelity=str(data.get("explore_fidelity", "fast")),
            verify_fidelity=str(data.get("verify_fidelity", "standard")),
            verify_top_k=int(data.get("verify_top_k", 5)),
            velocity=float(data.get("velocity", 20.0)),
            ground_mode=raw_gm,  # type: ignore[arg-type]
            turbulence_intensity=float(raw_ti),
            force_refs=dict(
                data.get("force_refs", {"Aref": 1.0, "lRef": 1.0, "CofR": "auto"})
            ),
            domain_mode=domain_mode,  # type: ignore[arg-type]
            domain_box=parsed_db,
            domain=dict(data.get("domain") or {}),
            base_cell_size=parsed_bc,
            mesh_params=dict(
                data.get(
                    "mesh_params",
                    {"auto_gap": True, "auto_size": True, "auto_feature_angle": True, "max_surface_level": 6},
                )
            ),
            mesh_regions=dict(data.get("mesh_regions") or {}),
            snap=dict(data.get("snap", {"multiRegionFeatureSnap": True})),
            layers=dict(data.get("layers", {"n_layers": 4, "expansion_ratio": 1.15, "y_plus_target": 30})),
            fluid=dict(data.get("fluid") or {}),
            turbulence=turb,
            solver=dict(data.get("solver") or {}),
            monitor=dict(data.get("monitor") or {}),
            field_outputs=dict(data.get("field_outputs") or {}),
            parallel=dict(data.get("parallel") or {}),
            n_procs=int(data.get("n_procs", 16)),
            slurm=dict(data.get("slurm", {"exclude": "cpu-dx360m4-[01-02]"})),
        )

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "explore_fidelity": self.explore_fidelity,
            "verify_fidelity": self.verify_fidelity,
            "verify_top_k": self.verify_top_k,
            "velocity": self.velocity,
            "ground_mode": self.ground_mode,
            "turbulence_intensity": self.turbulence_intensity,
            "force_refs": dict(self.force_refs),
            "domain_box": self.domain_box.to_dict() if self.domain_box is not None else "auto",
            "base_cell_size": self.base_cell_size if self.base_cell_size is not None else "auto",
            "mesh_params": dict(self.mesh_params),
            "snap": dict(self.snap),
            "layers": dict(self.layers),
            "n_procs": self.n_procs,
            "slurm": dict(self.slurm),
        }
        if self.domain_mode != "rules_box":
            out["domain_mode"] = self.domain_mode
        for key in ("domain", "mesh_regions", "fluid", "turbulence", "solver", "monitor", "field_outputs", "parallel"):
            val = getattr(self, key)
            if val:
                out[key] = dict(val)
        return out


def _parse_keep_after_eval(value: Any) -> Literal["results", "all"]:
    text = str(value).strip().lower()
    if text not in ("results", "all"):
        raise ValueError(f"optimization.keep_after_eval must be 'results' or 'all', not {value!r}")
    return text  # type: ignore[return-value]


@dataclass(frozen=True)
class OptimizationConfig:
    """Multi-objective optimization hyperparameters."""

    sampler: Literal["qlognehvi", "optuna"] = "qlognehvi"
    dispatch: Literal["async", "sync"] = "async"
    max_concurrent: int = 4
    warmup_sobol_trials: int = 16
    n_trials: int = 48
    min_downforce_N: float | None = 80.0
    ref_point: dict[str, float] | None = None
    lap_time_drag_weight_k: float = 2.0
    max_accept_drift_pct: float = 1.5
    max_accept_std_pct: float = 5.0
    # What a finished exploration trial keeps on disk: "results" deletes its mesh once the
    # result is recorded (failed trials and verification runs are always kept whole); "all"
    # keeps everything. Housekeeping only, so it is not part of any provenance hash.
    keep_after_eval: Literal["results", "all"] = "results"
    objectives: tuple[dict[str, str], ...] = (
        {"metric": "downforce_N", "direction": "maximize"},
        {"metric": "drag_N", "direction": "minimize"},
    )

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> OptimizationConfig:
        if not data:
            return cls()
        return cls(
            sampler=data.get("sampler", "qlognehvi"),
            dispatch=data.get("dispatch", "async"),
            max_concurrent=int(data.get("max_concurrent", data.get("batch_size", 4))),
            warmup_sobol_trials=int(data.get("warmup_sobol_trials", 16)),
            n_trials=int(data.get("n_trials", 48)),
            min_downforce_N=(
                float(data["min_downforce_N"])
                if data.get("min_downforce_N") is not None
                else None
            ),
            ref_point=(
                {str(k): float(v) for k, v in data["ref_point"].items()}
                if data.get("ref_point") is not None
                else None
            ),
            lap_time_drag_weight_k=float(data.get("lap_time_drag_weight_k", 2.0)),
            max_accept_drift_pct=float(data.get("max_accept_drift_pct", 1.5)),
            max_accept_std_pct=float(data.get("max_accept_std_pct", 5.0)),
            keep_after_eval=_parse_keep_after_eval(data.get("keep_after_eval", "results")),
            objectives=tuple(
                dict(o)
                for o in data.get(
                    "objectives",
                    [
                        {"metric": "downforce_N", "direction": "maximize"},
                        {"metric": "drag_N", "direction": "minimize"},
                    ],
                )
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "sampler": self.sampler,
            "dispatch": self.dispatch,
            "max_concurrent": self.max_concurrent,
            "warmup_sobol_trials": self.warmup_sobol_trials,
            "n_trials": self.n_trials,
            "min_downforce_N": self.min_downforce_N,
            "ref_point": dict(self.ref_point) if self.ref_point is not None else None,
            "lap_time_drag_weight_k": self.lap_time_drag_weight_k,
            "max_accept_drift_pct": self.max_accept_drift_pct,
            "max_accept_std_pct": self.max_accept_std_pct,
            "keep_after_eval": self.keep_after_eval,
            "objectives": [dict(o) for o in self.objectives],
        }


def unknown_study_keys(data: dict[str, Any]) -> list[str]:
    """Keys of a raw study that ``StudyConfig.from_dict`` ignores, such as a misspelt option.

    Keys starting with ``_`` are comments. The free-form dicts passed on to RapidFOAM
    (``cfd.mesh_params``, ``cfd.solver``, ...) are not checked here.
    """
    found: list[str] = []

    def _check(label: str, raw: Any, cls: type, *aliases: str) -> None:
        if isinstance(raw, dict):
            known = {f.name for f in fields(cls)} | set(aliases)
            found.extend(f"{label}{k}" for k in raw if k not in known and not str(k).startswith("_"))

    _check("", {k: v for k, v in data.items() if k != "station_transforms"}, StudyConfig, "stations")
    if "station_transforms" in data:
        found.append("station_transforms")
    _check("endplate.", data.get("endplate"), EndplateSpec)
    _check("footplate.", data.get("footplate"), FootplateSpec)
    _check("constraints.", data.get("constraints"), ConstraintConfig)
    _check("cfd.", data.get("cfd"), CfdConfig, "ground")
    _check("optimization.", data.get("optimization"), OptimizationConfig, "batch_size")
    for i, elem in enumerate(data.get("elements") or []):
        _check(f"elements[{i}].", elem, ElementSpec)
    for i, st in enumerate(data.get("stations") or []):
        _check(f"stations[{i}].", st, StationTransformSpec)
    return found


@dataclass(frozen=True)
class StudyConfig:
    """Top-level RapidWing study configuration loaded from ``study.json``."""

    study_name: str
    wing_type: Literal["rear", "front"]
    half_span: float
    rules_box: Box3D
    elements: tuple[ElementSpec, ...]
    design_space: dict[str, tuple[float, float]]
    endplate: EndplateSpec = field(default_factory=EndplateSpec)
    footplate: FootplateSpec = field(default_factory=FootplateSpec)
    station_transforms: tuple[StationTransformSpec, ...] = ()
    anchor_mode: Literal["auto_pack", "fixed", "ride_height"] = "auto_pack"
    anchor_z: float = 0.15
    anchor_y: float = 0.65
    ride_height_m: float | None = None
    keepout_boxes: tuple[Box3D, ...] = ()
    constraints: ConstraintConfig = field(default_factory=ConstraintConfig)
    cfd: CfdConfig = field(default_factory=CfdConfig)
    optimization: OptimizationConfig = field(default_factory=OptimizationConfig)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> StudyConfig:
        raw_elems = data["elements"]
        if not raw_elems:
            raise ValueError("StudyConfig requires at least one element")
        main_chord = float(raw_elems[0]["chord"])
        elements = tuple(
            ElementSpec.from_dict(e, main_chord=main_chord) for e in raw_elems
        )
        design_space = {
            str(k): (float(v[0]), float(v[1]))
            for k, v in data.get("design_space", {}).items()
        }
        station_transforms = tuple(
            StationTransformSpec.from_dict(s) for s in data.get("stations", [])
        )
        return cls(
            study_name=str(data["study_name"]),
            wing_type=data.get("wing_type", "rear"),
            half_span=float(data["half_span"]),
            rules_box=Box3D.from_dict(data["rules_box"]),
            elements=elements,
            design_space=design_space,
            endplate=EndplateSpec.from_dict(data.get("endplate")),
            footplate=FootplateSpec.from_dict(data.get("footplate")),
            station_transforms=station_transforms,
            anchor_mode=data.get("anchor_mode", "auto_pack"),
            anchor_z=float(data.get("anchor_z", 0.15)),
            anchor_y=float(data.get("anchor_y", 0.65)),
            ride_height_m=(
                float(data["ride_height_m"]) if data.get("ride_height_m") is not None else None
            ),
            keepout_boxes=tuple(Box3D.from_dict(b) for b in data.get("keepout_boxes", [])),
            constraints=ConstraintConfig.from_dict(data.get("constraints")),
            cfd=CfdConfig.from_dict(data.get("cfd")),
            optimization=OptimizationConfig.from_dict(data.get("optimization")),
        )

    @classmethod
    def from_json(cls, path: str | Path) -> StudyConfig:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        study = cls.from_dict(data)
        unknown = unknown_study_keys(data)
        if unknown:
            log.warning("%s: ignored unknown study key(s): %s", Path(path).name, ", ".join(unknown))
        return study

    def to_dict(self) -> dict[str, Any]:
        """Serialize so that ``StudyConfig.from_dict(s.to_dict()) == s`` (e.g. to hand a study to a container)."""
        out: dict[str, Any] = {
            "study_name": self.study_name,
            "wing_type": self.wing_type,
            "half_span": self.half_span,
            "rules_box": self.rules_box.to_dict(),
            "elements": [e.to_dict() for e in self.elements],
            "design_space": {k: [lo, hi] for k, (lo, hi) in self.design_space.items()},
            "endplate": self.endplate.to_dict(),
            "footplate": self.footplate.to_dict(),
            "stations": [s.to_dict() for s in self.station_transforms],
            "anchor_mode": self.anchor_mode,
            "anchor_z": self.anchor_z,
            "anchor_y": self.anchor_y,
            "keepout_boxes": [b.to_dict() for b in self.keepout_boxes],
            "constraints": self.constraints.to_dict(),
            "cfd": self.cfd.to_dict(),
            "optimization": self.optimization.to_dict(),
        }
        if self.ride_height_m is not None:
            out["ride_height_m"] = self.ride_height_m
        return out

    def check_param_names(self, names: Iterable[str]) -> None:
        """Raise ``ValueError`` for parameter names ``build_design`` would not apply.

        A misspelt name (``flap2.aoa`` for ``flap2.aoa_deg``) would otherwise leave the wing
        unchanged while the caller, or the optimizer, believes it is varying it.
        """
        known = {"gurney.height_mm", "anchor_z", "anchor_y", "ride_height_m"}
        for idx, elem in enumerate(self.elements):
            fields = ("aoa_deg", "chord") if idx == 0 else (
                "aoa_deg", "chord", "chord_ratio", "slot_gap", "slot_overlap"
            )
            known.update(f"{elem.name}.{f}" for f in fields)
        for idx in range(len(self.station_transforms)):
            known.update(
                f"station{idx}.{f}" for f in ("aoa_offset_deg", "chord_scale", "z_offset_m", "y_offset_m")
            )
        unknown = sorted(set(names) - known)
        if unknown:
            raise ValueError(f"Unknown design parameter(s): {', '.join(unknown)}. Valid: {', '.join(sorted(known))}")

    def check_design_space(self) -> None:
        """Raise ``ValueError`` if ``design_space`` has an unknown parameter or reversed bounds."""
        self.check_param_names(self.design_space)
        for key, (lo, hi) in self.design_space.items():
            if not lo <= hi:
                raise ValueError(f"design_space {key!r}: lower bound {lo:g} is above upper bound {hi:g}")

    def build_design(
        self,
        params: dict[str, float] | None = None,
        *,
        name: str | None = None,
    ) -> WingDesign:
        """Instantiate a ``WingDesign`` by applying parameter overrides to study defaults.

        Missing design_space parameters default to the midpoint of their bounds.
        Unknown names in ``params`` raise ``ValueError``.
        """
        resolved: dict[str, float] = {
            k: 0.5 * (lo + hi) for k, (lo, hi) in self.design_space.items()
        }
        if params:
            self.check_param_names(params)
            resolved.update({k: float(v) for k, v in params.items()})

        built_elements: list[ElementSpec] = []
        main_chord = resolved.get(f"{self.elements[0].name}.chord", self.elements[0].chord)
        for idx, elem in enumerate(self.elements):
            prefix = f"{elem.name}."
            chord = resolved.get(f"{prefix}chord", elem.chord)
            if f"{prefix}chord_ratio" in resolved and idx > 0:
                chord = resolved[f"{prefix}chord_ratio"] * main_chord
            elif idx > 0 and elem.chord_ratio is not None and f"{prefix}chord" not in resolved:
                # A flap sized by ratio follows a mainplane chord that differs from the study's.
                chord = elem.chord * (main_chord / self.elements[0].chord)
            aoa = resolved.get(f"{prefix}aoa_deg", elem.aoa_deg)
            slot_gap = resolved.get(f"{prefix}slot_gap", elem.slot_gap)
            slot_overlap = resolved.get(f"{prefix}slot_overlap", elem.slot_overlap)
            built_elements.append(
                ElementSpec(
                    name=elem.name,
                    airfoil=elem.airfoil,
                    chord=chord,
                    aoa_deg=aoa,
                    slot_gap=slot_gap,
                    slot_overlap=slot_overlap,
                    te_thickness_mm=elem.te_thickness_mm,
                    min_spar_thickness_mm=elem.min_spar_thickness_mm,
                    chord_ratio=elem.chord_ratio,
                )
            )

        gurney_h = resolved.get("gurney.height_mm", 0.0)
        if gurney_h < self.constraints.gurney_min_height_mm:
            gurney_h = 0.0

        anchor_z = resolved.get("anchor_z", self.anchor_z)
        anchor_y = resolved.get("anchor_y", self.anchor_y)
        ride_height = resolved.get("ride_height_m", self.ride_height_m)

        # Build explicit multi-station specs when station_transforms are defined
        stations: tuple[StationSpec, ...] | None = None
        if self.station_transforms:
            built_stations: list[StationSpec] = []
            for st_idx, st in enumerate(self.station_transforms):
                st_prefix = f"station{st_idx}."
                aoa_off = resolved.get(f"{st_prefix}aoa_offset_deg", st.aoa_offset_deg)
                c_scale = resolved.get(f"{st_prefix}chord_scale", st.chord_scale)
                z_off = resolved.get(f"{st_prefix}z_offset_m", st.z_offset_m)
                y_off = resolved.get(f"{st_prefix}y_offset_m", st.y_offset_m)
                st_elems = tuple(
                    ElementSpec(
                        name=e.name,
                        airfoil=e.airfoil,
                        chord=e.chord * c_scale,
                        aoa_deg=e.aoa_deg + aoa_off,
                        slot_gap=e.slot_gap,
                        slot_overlap=e.slot_overlap,
                        te_thickness_mm=e.te_thickness_mm,
                        min_spar_thickness_mm=e.min_spar_thickness_mm,
                        chord_ratio=e.chord_ratio,
                    )
                    for e in built_elements
                )
                built_stations.append(
                    StationSpec(
                        x=st.x,
                        elements=st_elems,
                        anchor_z=anchor_z + z_off,
                        anchor_y=anchor_y + y_off,
                        ride_height_m=(ride_height + y_off) if ride_height is not None else None,
                    )
                )
            stations = tuple(built_stations)

        return WingDesign(
            name=name or f"{self.study_name}_candidate",
            wing_type=self.wing_type,
            half_span=self.half_span,
            elements=tuple(built_elements),
            rules_box=self.rules_box,
            endplate=self.endplate,
            footplate=self.footplate,
            anchor_mode=self.anchor_mode,
            anchor_z=anchor_z,
            anchor_y=anchor_y,
            ride_height_m=ride_height,
            gurney_height_mm=gurney_h,
            gurney_thickness_mm=self.constraints.gurney_thickness_mm,
            keepout_boxes=self.keepout_boxes,
            stations=stations,
        )
