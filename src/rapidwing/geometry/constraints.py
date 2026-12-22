"""Fast (<10 ms) pre-CFD geometry, FSAE/FSG regulatory, structural, and meshability gate."""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from rapidwing.geometry.section import (
    points_in_polygon,
    polygon_to_polygon_distance,
    polygons_intersect,
)
from rapidwing.schema import Box3D, ConstraintConfig, WingGeometry


@dataclass(frozen=True)
class ConstraintViolation:
    """Single named constraint violation with numeric margin (positive = violated)."""

    code: str
    message: str
    margin: float  # > 0 means violated


@dataclass
class ValidationResult:
    """Aggregate pre-CFD validation verdict with per-check numeric margins."""

    valid: bool
    violations: list[ConstraintViolation] = field(default_factory=list)
    metrics: dict[str, float] = field(default_factory=dict)

    @property
    def summary(self) -> str:
        if self.valid:
            return "VALID"
        return "; ".join(f"[{v.code}] {v.message}" for v in self.violations)


def _point_in_box_zy(pts_zy: np.ndarray, box: Box3D, tol: float = 1e-6) -> bool:
    """True if any vertex lies strictly inside ``box`` in the (z, y) projection."""
    in_z = (pts_zy[:, 0] > box.min[2] + tol) & (pts_zy[:, 0] < box.max[2] - tol)
    in_y = (pts_zy[:, 1] > box.min[1] + tol) & (pts_zy[:, 1] < box.max[1] - tol)
    return bool(np.any(in_z & in_y))


def _box_zy_polygon(box: Box3D) -> np.ndarray:
    return np.array(
        [
            [box.min[2], box.min[1]],
            [box.max[2], box.min[1]],
            [box.max[2], box.max[1]],
            [box.min[2], box.max[1]],
        ],
        dtype=float,
    )


# Largest spanwise step between the lofted sections checked against a keep-out box (m).
_KEEPOUT_STEP_M = 0.01


def _section_hits_box(poly_zy: np.ndarray, box: Box3D) -> bool:
    return _point_in_box_zy(poly_zy, box) or polygons_intersect(poly_zy, _box_zy_polygon(box))


def _parts_in_keepout(geom: WingGeometry, box: Box3D, tol: float = 1e-6) -> list[str]:
    """Names of the wing parts that enter ``box`` anywhere along the span.

    Elements are lofted linearly between stations, so sections are interpolated over the part of
    each span the box covers. Checking only the stations would miss a box lying between them.
    """
    hit: list[str] = []
    for a, b in zip(geom.stations, geom.stations[1:]):
        x0, x1 = max(a.x, box.min[0]), min(b.x, box.max[0])
        if x1 <= x0 + tol:
            continue
        uniform = a.elements is b.elements
        n = 1 if uniform else int(np.ceil((x1 - x0) / _KEEPOUT_STEP_M)) + 1
        for ea, eb in zip(a.elements, b.elements):
            if ea.name in hit:
                continue
            for x in np.linspace(x0, x1, n):
                t = (x - a.x) / (b.x - a.x)
                section = ea.contour_zy if uniform else (1.0 - t) * ea.contour_zy + t * eb.contour_zy
                if _section_hits_box(section, box):
                    hit.append(ea.name)
                    break

    if (
        geom.endplate_outline_zy is not None
        and geom.endplate_x_outer > box.min[0] + tol
        and geom.endplate_x_inner < box.max[0] - tol
        and _section_hits_box(geom.endplate_outline_zy, box)
    ):
        hit.append("endplate")
    fp = geom.footplate_box
    if fp is not None and all(
        fp.max[i] > box.min[i] + tol and fp.min[i] < box.max[i] - tol for i in range(3)
    ):
        hit.append("footplate")
    return hit


def validate_wing_geometry(
    geom: WingGeometry,
    constraints: ConstraintConfig | None = None,
) -> ValidationResult:
    """Run all pre-CFD geometry, meshability, structural, and FSAE rules checks (<10 ms)."""
    cfg = constraints or ConstraintConfig()
    violations: list[ConstraintViolation] = []
    metrics: dict[str, float] = {}

    rb = geom.rules_box
    design = geom.design

    # 0. Spanwise / endplate bounds inside rules_box
    if geom.endplate_x_outer > rb.max[0] + 1e-6:
        margin = geom.endplate_x_outer - rb.max[0]
        violations.append(
            ConstraintViolation(
                "rules_box_span",
                f"half_span {geom.endplate_x_outer:.4f} m exceeds rules_box x_max {rb.max[0]:.4f} m",
                margin,
            )
        )

    if design.endplate.enabled:
        if design.endplate.le_radius_m + 1e-9 < cfg.min_endplate_le_radius_m:
            margin = cfg.min_endplate_le_radius_m - design.endplate.le_radius_m
            violations.append(
                ConstraintViolation(
                    "endplate_le_radius",
                    f"endplate LE radius {design.endplate.le_radius_m*1e3:.2f} mm < "
                    f"FSAE min {cfg.min_endplate_le_radius_m*1e3:.2f} mm",
                    margin,
                )
            )
        if design.endplate.le_radius_m > 0.5 * design.endplate.thickness_m + 1e-9:
            margin = design.endplate.le_radius_m - 0.5 * design.endplate.thickness_m
            violations.append(
                ConstraintViolation(
                    "endplate_thickness_radius",
                    f"endplate LE radius {design.endplate.le_radius_m*1e3:.2f} mm exceeds "
                    f"half thickness {0.5*design.endplate.thickness_m*1e3:.2f} mm",
                    margin,
                )
            )
        if (
            design.endplate.junction_mode == "embed"
            and design.endplate.embed_m >= design.endplate.thickness_m - 1e-4
        ):
            violations.append(
                ConstraintViolation(
                    "endplate_embed",
                    f"embed_m ({design.endplate.embed_m*1e3:.2f} mm) must be strictly less than "
                    f"endplate thickness ({design.endplate.thickness_m*1e3:.2f} mm)",
                    design.endplate.embed_m - (design.endplate.thickness_m - 1e-4),
                )
            )

    # Effective TE thickness floor (validated OpenFOAM v2606 rule)
    min_te_m = cfg.min_te_thickness_mm * 1e-3
    if cfg.finest_edge_cell_m is not None:
        min_te_m = max(min_te_m, 1.5 * cfg.finest_edge_cell_m)
    metrics["min_te_required_mm"] = min_te_m * 1e3

    min_clearance_seen = float("inf")
    min_gap_seen = float("inf")

    for st_idx, st in enumerate(geom.stations):
        elems = st.elements
        spec_by_name = {e.name: e for e in design.elements}

        # 1. Monotonic AoA progression
        for i in range(1, len(elems)):
            delta_aoa = elems[i].aoa_deg - elems[i - 1].aoa_deg
            if delta_aoa < cfg.min_monotone_aoa_deg - 1e-9:
                violations.append(
                    ConstraintViolation(
                        "monotone_aoa",
                        f"station {st_idx}: {elems[i].name} AoA ({elems[i].aoa_deg:.1f} deg) - "
                        f"{elems[i-1].name} AoA ({elems[i-1].aoa_deg:.1f} deg) = {delta_aoa:.1f} deg "
                        f"< min {cfg.min_monotone_aoa_deg:.1f} deg",
                        cfg.min_monotone_aoa_deg - delta_aoa,
                    )
                )

        # 2. Per-element meshability, structural spar, FSAE LE radius, box & endplate containment
        for el in elems:
            if el.te_thickness_m + 1e-9 < min_te_m:
                violations.append(
                    ConstraintViolation(
                        "te_thickness",
                        f"{el.name}: TE thickness {el.te_thickness_m*1e3:.2f} mm < "
                        f"required {min_te_m*1e3:.2f} mm",
                        min_te_m - el.te_thickness_m,
                    )
                )

            # Interior thickness positivity check (upper vs lower at matched s)
            # In world coords, verify polygon area > 0 and max_thickness >= spar floor
            elem_spec = spec_by_name.get(el.name)
            spar_floor_mm = (
                elem_spec.min_spar_thickness_mm
                if (elem_spec is not None and elem_spec.min_spar_thickness_mm is not None)
                else cfg.min_spar_thickness_mm
            )
            if el.max_thickness_m * 1e3 + 1e-6 < spar_floor_mm:
                violations.append(
                    ConstraintViolation(
                        "spar_thickness",
                        f"{el.name}: max thickness {el.max_thickness_m*1e3:.2f} mm < "
                        f"min spar floor {spar_floor_mm:.2f} mm",
                        (spar_floor_mm - el.max_thickness_m * 1e3) * 1e-3,
                    )
                )

            if cfg.min_le_radius_mm > 0.0 and el.le_radius_m * 1e3 + 1e-6 < cfg.min_le_radius_mm:
                violations.append(
                    ConstraintViolation(
                        "le_radius",
                        f"{el.name}: LE radius {el.le_radius_m*1e3:.2f} mm < "
                        f"min {cfg.min_le_radius_mm:.2f} mm",
                        (cfg.min_le_radius_mm - el.le_radius_m * 1e3) * 1e-3,
                    )
                )

            # Slot gap floor
            if el.slot_gap_actual_m is not None:
                min_gap_seen = min(min_gap_seen, el.slot_gap_actual_m)
                if el.slot_gap_actual_m + 1e-6 < cfg.min_slot_gap_m:
                    violations.append(
                        ConstraintViolation(
                            "slot_gap",
                            f"{el.name}: slot_gap {el.slot_gap_actual_m*1e3:.2f} mm < "
                            f"min {cfg.min_slot_gap_m*1e3:.2f} mm",
                            cfg.min_slot_gap_m - el.slot_gap_actual_m,
                        )
                    )

            # FSAE rules_box containment in (z, y)
            z_vals = el.contour_zy[:, 0]
            y_vals = el.contour_zy[:, 1]
            z_under = rb.min[2] - float(np.min(z_vals))
            z_over = float(np.max(z_vals)) - rb.max[2]
            y_under = rb.min[1] - float(np.min(y_vals))
            y_over = float(np.max(y_vals)) - rb.max[1]
            max_out = max(z_under, z_over, y_under, y_over)
            if max_out > 1e-5:
                violations.append(
                    ConstraintViolation(
                        "rules_box",
                        f"{el.name}: protrudes outside rules_box by {max_out*1e3:.2f} mm",
                        max_out,
                    )
                )

            # Endplate containment (Rear Wings)
            if design.wing_type == "rear" and geom.endplate_outline_zy is not None:
                outside_count = int(np.sum(~points_in_polygon(el.contour_zy, geom.endplate_outline_zy)))
                if outside_count > 0:
                    violations.append(
                        ConstraintViolation(
                            "endplate_containment",
                            f"{el.name}: {outside_count} vertices lie outside endplate outline",
                            float(outside_count),
                        )
                    )

        # 3. Pairwise element collision & minimum clearance (skip duplicate uniform-span stations)
        if st_idx > 0 and elems is geom.stations[st_idx - 1].elements:
            continue
        for i in range(len(elems)):
            for j in range(i + 1, len(elems)):
                dist = polygon_to_polygon_distance(elems[i].contour_zy, elems[j].contour_zy)
                min_clearance_seen = min(min_clearance_seen, dist)
                if dist <= 1e-9:
                    violations.append(
                        ConstraintViolation(
                            "element_collision",
                            f"station {st_idx}: {elems[i].name} collides with {elems[j].name}",
                            cfg.min_element_clearance_m,
                        )
                    )
                elif dist + 1e-6 < cfg.min_element_clearance_m:
                    violations.append(
                        ConstraintViolation(
                            "element_clearance",
                            f"station {st_idx}: clearance({elems[i].name}, {elems[j].name}) = "
                            f"{dist*1e3:.2f} mm < min {cfg.min_element_clearance_m*1e3:.2f} mm",
                            cfg.min_element_clearance_m - dist,
                        )
                    )

    # 4. Gurney meshability check (if active)
    if 0.0 < design.gurney_height_mm < cfg.gurney_min_height_mm - 1e-9:
        violations.append(
            ConstraintViolation(
                "gurney_deadband",
                f"gurney height {design.gurney_height_mm:.2f} mm is below meshable deadband "
                f"{cfg.gurney_min_height_mm:.2f} mm (set 0 to disable)",
                (cfg.gurney_min_height_mm - design.gurney_height_mm) * 1e-3,
            )
        )
    if design.gurney_height_mm > 0.0 and design.gurney_thickness_mm < cfg.min_te_thickness_mm - 1e-9:
        violations.append(
            ConstraintViolation(
                "gurney_thickness",
                f"gurney thickness {design.gurney_thickness_mm:.2f} mm < "
                f"min {cfg.min_te_thickness_mm:.2f} mm",
                (cfg.min_te_thickness_mm - design.gurney_thickness_mm) * 1e-3,
            )
        )

    # 5. Endplate rules_box containment
    if geom.endplate_outline_zy is not None:
        ep = geom.endplate_outline_zy
        ep_out = max(
            rb.min[2] - float(np.min(ep[:, 0])),
            float(np.max(ep[:, 0])) - rb.max[2],
            rb.min[1] - float(np.min(ep[:, 1])),
            float(np.max(ep[:, 1])) - rb.max[1],
        )
        if ep_out > 1e-5:
            violations.append(
                ConstraintViolation(
                    "endplate_rules_box",
                    f"endplate protrudes outside rules_box by {ep_out*1e3:.2f} mm",
                    ep_out,
                )
            )

    # 6. Keep-out boxes (e.g., 75 mm tire keep-out zones)
    for k_idx, kbox in enumerate(geom.keepout_boxes):
        for part in _parts_in_keepout(geom, kbox):
            violations.append(
                ConstraintViolation("keepout_box", f"{part}: intersects keepout_box[{k_idx}]", 1.0)
            )

    if min_clearance_seen < float("inf"):
        metrics["min_element_clearance_mm"] = min_clearance_seen * 1e3
    if min_gap_seen < float("inf"):
        metrics["min_slot_gap_mm"] = min_gap_seen * 1e3

    return ValidationResult(valid=not violations, violations=violations, metrics=metrics)
