"""TE-relative 2D multi-element airfoil layout via exact bracketed 1D bisection."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np

from rapidwing.geometry.airfoil import build_airfoil_curve
from rapidwing.schema import AirfoilCurve, Box3D, ElementSection2D, ElementSpec


def polygon_signed_area(poly: np.ndarray) -> float:
    """Signed area of a 2D closed polygon ``(N, 2)`` (positive = CCW)."""
    x = poly[:, 0]
    y = poly[:, 1]
    return 0.5 * float(np.sum(x * np.roll(y, -1) - np.roll(x, -1) * y))


def ensure_ccw(poly: np.ndarray) -> np.ndarray:
    """Return polygon vertices ordered counter-clockwise."""
    return poly if polygon_signed_area(poly) >= 0.0 else poly[::-1].copy()


def point_to_segments_distance(pt: np.ndarray, poly: np.ndarray) -> float:
    """Exact minimum Euclidean distance from 2D point ``pt`` to closed polygon boundary ``poly``."""
    a = poly
    b = np.roll(poly, -1, axis=0)
    ab = b - a
    ap = pt[None, :] - a
    ab_len2 = np.sum(ab * ab, axis=1)
    valid = ab_len2 > 1e-18
    t = np.zeros_like(ab_len2)
    t[valid] = np.clip(np.sum(ap[valid] * ab[valid], axis=1) / ab_len2[valid], 0.0, 1.0)
    proj = a + t[:, None] * ab
    diff = pt[None, :] - proj
    return float(np.sqrt(np.min(np.sum(diff * diff, axis=1))))


def point_in_polygon(pt: np.ndarray, poly: np.ndarray) -> bool:
    """Ray-casting point-in-polygon test for a 2D closed polygon."""
    return bool(points_in_polygon(np.asarray(pt, dtype=float)[None, :], poly)[0])


def points_in_polygon(pts: np.ndarray, poly: np.ndarray) -> np.ndarray:
    """Vectorized ray-casting point-in-polygon test for ``pts`` of shape ``(P, 2)``."""
    px = pts[:, 0][:, None]   # (P, 1)
    py = pts[:, 1][:, None]   # (P, 1)
    x1 = poly[:, 0][None, :]  # (1, E)
    y1 = poly[:, 1][None, :]
    x2 = np.roll(poly[:, 0], -1)[None, :]
    y2 = np.roll(poly[:, 1], -1)[None, :]
    cond = (y1 > py) != (y2 > py)
    # Safe denominator where cond is True (y1 != y2 whenever cond is True)
    dy = np.where(cond, y2 - y1, 1.0)
    x_int = x1 + (py - y1) * (x2 - x1) / dy
    crossings = np.sum(cond & (px < x_int), axis=1)
    return (crossings % 2) == 1


def polygons_intersect(poly_a: np.ndarray, poly_b: np.ndarray) -> bool:
    """Vectorized exact 2D intersection check between two closed polygons."""
    # Fast AABB rejection
    if (
        np.max(poly_a[:, 0]) < np.min(poly_b[:, 0])
        or np.max(poly_b[:, 0]) < np.min(poly_a[:, 0])
        or np.max(poly_a[:, 1]) < np.min(poly_b[:, 1])
        or np.max(poly_b[:, 1]) < np.min(poly_a[:, 1])
    ):
        return False

    a1 = poly_a[:, None, :]               # (A, 1, 2)
    a2 = np.roll(poly_a, -1, axis=0)[:, None, :]
    b1 = poly_b[None, :, :]               # (1, B, 2)
    b2 = np.roll(poly_b, -1, axis=0)[None, :, :]

    d1 = a2 - a1                          # (A, 1, 2)
    d2 = b2 - b1                          # (1, B, 2)
    cross = d1[..., 0] * d2[..., 1] - d1[..., 1] * d2[..., 0]  # (A, B)
    non_par = np.abs(cross) > 1e-14
    if np.any(non_par):
        safe_c = np.where(non_par, cross, 1.0)
        dp = b1 - a1
        t = (dp[..., 0] * d2[..., 1] - dp[..., 1] * d2[..., 0]) / safe_c
        u = (dp[..., 0] * d1[..., 1] - dp[..., 1] * d1[..., 0]) / safe_c
        hit = non_par & (t >= -1e-12) & (t <= 1.0 + 1e-12) & (u >= -1e-12) & (u <= 1.0 + 1e-12)
        if np.any(hit):
            return True

    return point_in_polygon(poly_a[0], poly_b) or point_in_polygon(poly_b[0], poly_a)


def _min_points_to_segments_distance(pts: np.ndarray, poly: np.ndarray) -> float:
    """Vectorized exact min distance from ``pts (P, 2)`` to all edges of ``poly (E, 2)``."""
    a = poly[None, :, :]                      # (1, E, 2)
    b = np.roll(poly, -1, axis=0)[None, :, :]
    ab = b - a                                # (1, E, 2)
    ab_len2 = np.sum(ab * ab, axis=2)         # (1, E)
    safe_len2 = np.where(ab_len2 > 1e-18, ab_len2, 1.0)

    p = pts[:, None, :]                       # (P, 1, 2)
    ap = p - a                                # (P, E, 2)
    t = np.where(ab_len2 > 1e-18, np.sum(ap * ab, axis=2) / safe_len2, 0.0)
    t = np.clip(t, 0.0, 1.0)
    proj = a + t[..., None] * ab
    diff = p - proj
    return float(np.sqrt(np.min(np.sum(diff * diff, axis=2))))


def polygon_to_polygon_distance(poly_a: np.ndarray, poly_b: np.ndarray) -> float:
    """Vectorized exact minimum Euclidean distance between two closed 2D polygons (0.0 if intersecting)."""
    if polygons_intersect(poly_a, poly_b):
        return 0.0
    return min(
        _min_points_to_segments_distance(poly_a, poly_b),
        _min_points_to_segments_distance(poly_b, poly_a),
    )


def transform_airfoil_to_zy(
    pts_sy: np.ndarray,
    *,
    chord: float,
    aoa_deg: float,
    le_z: float,
    le_y: float,
) -> np.ndarray:
    """Map local airfoil ``(s, y_loc)`` to world ``(z, y)`` for an inverted downforce wing.

    Flow is in ``-z``. Positive ``aoa_deg`` pitches the trailing edge UP (``+y``):
      ``e_c = (-cos(a), +sin(a))``, ``e_n = (+sin(a), +cos(a))`` (orthonormal).
    """
    rad = math.radians(aoa_deg)
    ca = math.cos(rad)
    sa = math.sin(rad)
    s = pts_sy[:, 0] * chord
    yl = pts_sy[:, 1] * chord
    z = le_z - s * ca + yl * sa
    y = le_y + s * sa + yl * ca
    return np.column_stack([z, y])


def _attach_gurney_to_contour(
    upper_zy: np.ndarray,
    lower_zy: np.ndarray,
    *,
    aoa_deg: float,
    height_m: float,
    thickness_m: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Seamlessly fuse a pressure-side (``+e_n``) Gurney flap onto the element trailing edge.

    Returns updated ``(upper_zy, contour_zy, gurney_poly_zy)``.
    """
    rad = math.radians(aoa_deg)
    # Chord unit vector (LE -> TE) and outward pressure-side unit normal
    e_c = np.array([-math.cos(rad), math.sin(rad)], dtype=float)
    e_n = np.array([math.sin(rad), math.cos(rad)], dtype=float)

    te_u = upper_zy[-1]
    # Find last upper point strictly upstream of TE by at least thickness_m along e_c
    rel = upper_zy - te_u[None, :]
    dist_from_te = -np.dot(rel, e_c)  # positive going upstream from TE
    keep_mask = dist_from_te > thickness_m + 1e-6
    kept_upper = upper_zy[keep_mask]
    if len(kept_upper) < 3:
        kept_upper = upper_zy[:-2]

    # Interpolate exact base point on upper surface at dist_from_te == thickness_m
    idx_after = int(np.sum(keep_mask))
    if 0 < idx_after < len(upper_zy):
        p0 = upper_zy[idx_after - 1]
        p1 = upper_zy[idx_after]
        d0 = dist_from_te[idx_after - 1]
        d1 = dist_from_te[idx_after]
        frac = (d0 - thickness_m) / max(d0 - d1, 1e-12)
        base_front = p0 + np.clip(frac, 0.0, 1.0) * (p1 - p0)
    else:
        base_front = te_u - thickness_m * e_c

    top_front = base_front + height_m * e_n
    top_back = te_u + height_m * e_n
    gurney_poly = np.vstack([base_front, te_u, top_back, top_front])

    new_upper = np.vstack([kept_upper, base_front, top_front, top_back])
    # Closed contour: upper reversed (top_back -> LE) + lower[1:] (LE -> te_l)
    # Closing edge goes te_l -> top_back (clean vertical/normal aft face)
    contour = ensure_ccw(np.vstack([new_upper[::-1], lower_zy[1:]]))
    return new_upper, contour, gurney_poly


def _vertical_slice_y_range(poly: np.ndarray, z_query: float) -> tuple[float, float] | None:
    """Return ``(y_min, y_max)`` where vertical line ``z = z_query`` intersects ``poly``."""
    z1 = poly[:, 0]
    y1 = poly[:, 1]
    z2 = np.roll(z1, -1)
    y2 = np.roll(y1, -1)
    ys: list[float] = []
    for a_z, a_y, b_z, b_y in zip(z1, y1, z2, y2):
        if (a_z <= z_query <= b_z) or (b_z <= z_query <= a_z):
            dz = b_z - a_z
            if abs(dz) < 1e-14:
                ys.extend([float(a_y), float(b_y)])
            else:
                t = (z_query - a_z) / dz
                ys.append(float(a_y + t * (b_y - a_y)))
    if not ys:
        return None
    return min(ys), max(ys)


def solve_flap_y_le(
    upstream_te_zy: tuple[float, float],
    flap_curve: AirfoilCurve,
    *,
    chord: float,
    aoa_deg: float,
    z_le: float,
    slot_gap: float,
    tol: float = 1e-7,
) -> tuple[float, float]:
    """Solve exact ``y_le`` on the ``+y`` (above upstream TE) half-space via bracketed 1D bisection.

    Guarantees exact Euclidean distance from ``upstream_te_zy`` to the flap polygon equals
    ``slot_gap`` (within ``tol``) with the flap strictly above the upstream TE.

    Returns ``(y_le, actual_slot_gap)``.
    """
    if slot_gap <= 0.0:
        raise ValueError(f"slot_gap must be positive, got {slot_gap}")

    te_pt = np.asarray(upstream_te_zy, dtype=float)
    base_poly = ensure_ccw(
        transform_airfoil_to_zy(
            flap_curve.closed_contour,
            chord=chord,
            aoa_deg=aoa_deg,
            le_z=z_le,
            le_y=0.0,
        )
    )

    def signed_distance(y_le: float) -> float:
        shifted = base_poly.copy()
        shifted[:, 1] += y_le
        d = point_to_segments_distance(te_pt, shifted)
        return -d if point_in_polygon(te_pt, shifted) else d

    # Find exact monotone lower reference y_ref on the +y half-space:
    # - If te_z falls inside the flap's z-span, place the flap so te_pt lies at the
    #   vertical midpoint of the slice at z = te_z (strictly inside => signed_dist < 0).
    # - Otherwise (negative overlap), start at the y_le aligning the closest z vertex to te_y.
    slice_range = _vertical_slice_y_range(base_poly, float(te_pt[0]))
    if slice_range is not None:
        y_mid_0 = 0.5 * (slice_range[0] + slice_range[1])
        y_lo = float(te_pt[1]) - y_mid_0
    else:
        closest_idx = int(np.argmin(np.abs(base_poly[:, 0] - te_pt[0])))
        y_lo = float(te_pt[1]) - float(base_poly[closest_idx, 1])

    f_lo = signed_distance(y_lo)
    if f_lo > slot_gap + tol:
        raise ValueError(
            f"Infeasible slot_gap={slot_gap*1e3:.2f} mm at z_le={z_le:.4f} "
            f"(minimum achievable distance is {f_lo*1e3:.2f} mm)"
        )

    # Upper bracket guaranteed >= slot_gap
    y_hi = y_lo + max(slot_gap * 2.0, chord * 0.5, 0.05)
    for _ in range(30):
        if signed_distance(y_hi) >= slot_gap:
            break
        y_hi += max(slot_gap * 2.0, chord * 0.5, 0.05)
    else:
        raise RuntimeError("Failed to bracket upper y_le in solve_flap_y_le")

    # Bracketed 1D bisection (55 iterations => < 1e-15 relative error)
    lo, hi = y_lo, y_hi
    for _ in range(55):
        mid = 0.5 * (lo + hi)
        if signed_distance(mid) < slot_gap:
            lo = mid
        else:
            hi = mid
        if hi - lo < tol * 0.1:
            break

    y_sol = 0.5 * (lo + hi)
    actual_gap = signed_distance(y_sol)
    return y_sol, actual_gap


def _build_element_section(
    elem: ElementSpec,
    curve: AirfoilCurve,
    *,
    le_z: float,
    le_y: float,
    slot_gap_target: float | None = None,
    slot_gap_actual: float | None = None,
    slot_overlap: float | None = None,
    gurney_height_mm: float = 0.0,
    gurney_thickness_mm: float = 1.5,
) -> ElementSection2D:
    upper_zy = transform_airfoil_to_zy(
        curve.upper_pts, chord=elem.chord, aoa_deg=elem.aoa_deg, le_z=le_z, le_y=le_y
    )
    lower_zy = transform_airfoil_to_zy(
        curve.lower_pts, chord=elem.chord, aoa_deg=elem.aoa_deg, le_z=le_z, le_y=le_y
    )
    te_mid = 0.5 * (upper_zy[-1] + lower_zy[-1])

    gurney_zy: np.ndarray | None = None
    if gurney_height_mm > 0.0:
        upper_zy, contour_zy, gurney_zy = _attach_gurney_to_contour(
            upper_zy,
            lower_zy,
            aoa_deg=elem.aoa_deg,
            height_m=gurney_height_mm * 1e-3,
            thickness_m=gurney_thickness_mm * 1e-3,
        )
    else:
        contour_zy = ensure_ccw(
            transform_airfoil_to_zy(
                curve.closed_contour,
                chord=elem.chord,
                aoa_deg=elem.aoa_deg,
                le_z=le_z,
                le_y=le_y,
            )
        )

    return ElementSection2D(
        name=elem.name,
        chord=elem.chord,
        aoa_deg=elem.aoa_deg,
        le_zy=(float(le_z), float(le_y)),
        te_zy=(float(te_mid[0]), float(te_mid[1])),
        upper_zy=upper_zy,
        lower_zy=lower_zy,
        contour_zy=contour_zy,
        te_thickness_m=curve.te_thickness_rel * elem.chord,
        max_thickness_m=curve.max_thickness_rel * elem.chord,
        le_radius_m=curve.le_radius_rel * elem.chord,
        slot_gap_target_m=slot_gap_target,
        slot_gap_actual_m=slot_gap_actual,
        slot_overlap_m=slot_overlap,
        gurney_zy=gurney_zy,
    )


def _translate_section(sec: ElementSection2D, dz: float, dy: float) -> ElementSection2D:
    shift = np.array([dz, dy], dtype=float)
    return ElementSection2D(
        name=sec.name,
        chord=sec.chord,
        aoa_deg=sec.aoa_deg,
        le_zy=(sec.le_zy[0] + dz, sec.le_zy[1] + dy),
        te_zy=(sec.te_zy[0] + dz, sec.te_zy[1] + dy),
        upper_zy=sec.upper_zy + shift,
        lower_zy=sec.lower_zy + shift,
        contour_zy=sec.contour_zy + shift,
        te_thickness_m=sec.te_thickness_m,
        max_thickness_m=sec.max_thickness_m,
        le_radius_m=sec.le_radius_m,
        slot_gap_target_m=sec.slot_gap_target_m,
        slot_gap_actual_m=sec.slot_gap_actual_m,
        slot_overlap_m=sec.slot_overlap_m,
        gurney_zy=(sec.gurney_zy + shift) if sec.gurney_zy is not None else None,
    )


def layout_station_elements(
    elements: tuple[ElementSpec, ...] | list[ElementSpec],
    *,
    anchor_mode: str = "auto_pack",
    anchor_z: float = 0.15,
    anchor_y: float = 0.65,
    ride_height_m: float | None = None,
    rules_box: Box3D | None = None,
    pack_margin_m: float = 0.005,
    gurney_height_mm: float = 0.0,
    gurney_thickness_mm: float = 1.5,
    inverted: bool = True,
    airfoil_dir: Path | None = None,
) -> list[ElementSection2D]:
    """Place a multi-element airfoil stack in world ``(z, y)`` using exact TE-relative bisection."""
    if not elements:
        raise ValueError("At least one element is required")

    sections: list[ElementSection2D] = []
    n_elems = len(elements)

    for idx, elem in enumerate(elements):
        curve = build_airfoil_curve(
            elem.airfoil,
            chord=elem.chord,
            inverted=inverted,
            airfoil_dir=airfoil_dir,
        )
        is_last = idx == n_elems - 1
        gh = gurney_height_mm if is_last else 0.0

        if idx == 0:
            sec = _build_element_section(
                elem,
                curve,
                le_z=anchor_z,
                le_y=anchor_y,
                gurney_height_mm=gh,
                gurney_thickness_mm=gurney_thickness_mm,
            )
        else:
            prev = sections[-1]
            if elem.slot_gap is None or elem.slot_overlap is None:
                raise ValueError(
                    f"Downstream element {elem.name!r} requires both slot_gap and slot_overlap"
                )
            z_le = prev.te_zy[0] + elem.slot_overlap
            y_le, actual_gap = solve_flap_y_le(
                prev.te_zy,
                curve,
                chord=elem.chord,
                aoa_deg=elem.aoa_deg,
                z_le=z_le,
                slot_gap=elem.slot_gap,
            )
            sec = _build_element_section(
                elem,
                curve,
                le_z=z_le,
                le_y=y_le,
                slot_gap_target=elem.slot_gap,
                slot_gap_actual=actual_gap,
                slot_overlap=elem.slot_overlap,
                gurney_height_mm=gh,
                gurney_thickness_mm=gurney_thickness_mm,
            )
        sections.append(sec)

    # Auto-pack stack against the top-rear corner of rules_box so high flap AoAs
    # stay cleanly inside regulation bounds without manual anchor tuning.
    if anchor_mode == "auto_pack" and rules_box is not None:
        all_pts = np.vstack([s.contour_zy for s in sections])
        z_min_stack = float(np.min(all_pts[:, 0]))
        y_max_stack = float(np.max(all_pts[:, 1]))
        # Rearmost legal z is rules_box.min[2]; topmost legal y is rules_box.max[1]
        dz = (rules_box.min[2] + pack_margin_m) - z_min_stack
        dy = (rules_box.max[1] - pack_margin_m) - y_max_stack
        sections = [_translate_section(s, dz, dy) for s in sections]
    elif anchor_mode == "ride_height" and ride_height_m is not None:
        # Shift vertically so the lowest airfoil point sits at exact ground clearance ride_height_m
        all_pts = np.vstack([s.contour_zy for s in sections])
        y_min_stack = float(np.min(all_pts[:, 1]))
        dy = float(ride_height_m) - y_min_stack
        sections = [_translate_section(s, 0.0, dy) for s in sections]

    return sections
