"""Unified single-source 3D WingGeometry builder (stations + rounded endplate)."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np

from rapidwing.geometry.section import ensure_ccw, layout_station_elements
from rapidwing.schema import Box3D, StationGeometry, WingDesign, WingGeometry


def _rounded_rect_ccw(
    z_min: float,
    z_max: float,
    y_min: float,
    y_max: float,
    *,
    le_radius: float = 0.003,
    te_radius: float = 0.003,
    n_arc: int = 8,
) -> np.ndarray:
    """Build a CCW 2D rounded rectangle in ``(z, y)`` (LE at ``z_max``, TE at ``z_min``)."""
    width = z_max - z_min
    height = y_max - y_min
    r_le = min(max(0.0, le_radius), 0.45 * width, 0.45 * height)
    r_te = min(max(0.0, te_radius), 0.45 * width, 0.45 * height)

    pts: list[tuple[float, float]] = []

    def _add_arc(cx: float, cy: float, r: float, a0: float, a1: float) -> None:
        if r <= 1e-9:
            pts.append((cx, cy))
            return
        for a in np.linspace(a0, a1, n_arc):
            pts.append((cx + r * math.cos(float(a)), cy + r * math.sin(float(a))))

    # CCW around (z, y):
    # 1. Top-right (z_max, y_max) [LE top]: 0 -> pi/2
    _add_arc(z_max - r_le, y_max - r_le, r_le, 0.0, 0.5 * math.pi)
    # 2. Top-left (z_min, y_max) [TE top]: pi/2 -> pi
    _add_arc(z_min + r_te, y_max - r_te, r_te, 0.5 * math.pi, math.pi)
    # 3. Bottom-left (z_min, y_min) [TE bottom]: pi -> 3pi/2
    _add_arc(z_min + r_te, y_min + r_te, r_te, math.pi, 1.5 * math.pi)
    # 4. Bottom-right (z_max, y_min) [LE bottom]: 3pi/2 -> 2pi
    _add_arc(z_max - r_le, y_min + r_le, r_le, 1.5 * math.pi, 2.0 * math.pi)

    arr = np.asarray(pts, dtype=float)
    # Deduplicate consecutive identical points
    diffs = np.linalg.norm(arr - np.roll(arr, 1, axis=0), axis=1)
    arr = arr[diffs > 1e-9]
    return ensure_ccw(arr)


def build_wing_geometry(
    design: WingDesign,
    *,
    airfoil_dir: Path | None = None,
) -> WingGeometry:
    """Build single-source ``WingGeometry`` shared by STL and STEP exporters."""
    endplate_x_outer = float(design.half_span)
    if design.endplate.enabled:
        endplate_x_inner = endplate_x_outer - float(design.endplate.thickness_m)
    else:
        endplate_x_inner = endplate_x_outer

    if endplate_x_inner <= 0.0:
        raise ValueError(
            f"Endplate thickness ({design.endplate.thickness_m} m) exceeds half_span ({design.half_span} m)"
        )

    stations: list[StationGeometry] = []
    if design.stations:
        for st_idx, st in enumerate(design.stations):
            x_val = float(st.x)
            # Snap outermost station cleanly to endplate_x_inner if it sits at half_span
            if st_idx == len(design.stations) - 1 and x_val > endplate_x_inner:
                x_val = endplate_x_inner
            elems = layout_station_elements(
                st.elements,
                anchor_mode=design.anchor_mode,
                anchor_z=st.anchor_z if st.anchor_z is not None else design.anchor_z,
                anchor_y=st.anchor_y if st.anchor_y is not None else design.anchor_y,
                ride_height_m=st.ride_height_m if st.ride_height_m is not None else design.ride_height_m,
                rules_box=design.rules_box,
                pack_margin_m=design.pack_margin_m,
                gurney_height_mm=design.gurney_height_mm,
                gurney_thickness_mm=design.gurney_thickness_mm,
                airfoil_dir=airfoil_dir,
            )
            stations.append(StationGeometry(x=x_val, elements=elems))
    else:
        # Uniform-span extrusion: identical stations at x=0 and x=endplate_x_inner
        root_elems = layout_station_elements(
            design.elements,
            anchor_mode=design.anchor_mode,
            anchor_z=design.anchor_z,
            anchor_y=design.anchor_y,
            ride_height_m=design.ride_height_m,
            rules_box=design.rules_box,
            pack_margin_m=design.pack_margin_m,
            gurney_height_mm=design.gurney_height_mm,
            gurney_thickness_mm=design.gurney_thickness_mm,
            airfoil_dir=airfoil_dir,
        )
        stations.append(StationGeometry(x=0.0, elements=root_elems))
        stations.append(StationGeometry(x=endplate_x_inner, elements=root_elems))

    endplate_outline: np.ndarray | None = None
    footplate_box: Box3D | None = None
    if design.endplate.enabled:
        rb = design.rules_box
        if design.endplate.mode == "fixed_box":
            z_min, z_max = rb.min[2], rb.max[2]
            y_min, y_max = rb.min[1], rb.max[1]
        else:
            all_zy = np.vstack([el.contour_zy for st in stations for el in st.elements])
            m = design.endplate.margin_m
            z_min = max(rb.min[2], float(np.min(all_zy[:, 0])) - m)
            z_max = min(rb.max[2], float(np.max(all_zy[:, 0])) + m)
            y_min = max(rb.min[1], float(np.min(all_zy[:, 1])) - m)
            y_max = min(rb.max[1], float(np.max(all_zy[:, 1])) + m)

        # Rounded corner radius in (z, y) planform (keeps smooth manufacturable corners)
        corner_r = max(0.015, design.endplate.le_radius_m)
        endplate_outline = _rounded_rect_ccw(
            z_min,
            z_max,
            y_min,
            y_max,
            le_radius=corner_r,
            te_radius=corner_r,
            n_arc=8,
        )

        # Ground-effect horizontal footplate flange at the base of the Front Wing endplate
        if design.footplate.enabled:
            fp = design.footplate
            x_in_ext = fp.width_m * fp.inboard_fraction
            x_out_ext = fp.width_m * (1.0 - fp.inboard_fraction)
            fp_x_min = max(0.01, endplate_x_inner - x_in_ext)
            fp_x_max = min(rb.max[0], endplate_x_outer + x_out_ext)
            fp_y_min = max(0.005, y_min)
            fp_y_max = fp_y_min + fp.thickness_m
            fp_z_min = z_min + fp.z_margin_m
            fp_z_max = z_max - fp.z_margin_m
            if fp_x_max > fp_x_min + 1e-4 and fp_z_max > fp_z_min + 1e-4:
                footplate_box = Box3D(
                    min=(fp_x_min, fp_y_min, fp_z_min),
                    max=(fp_x_max, fp_y_max, fp_z_max),
                )

    return WingGeometry(
        design=design,
        stations=stations,
        endplate_outline_zy=endplate_outline,
        endplate_x_inner=endplate_x_inner,
        endplate_x_outer=endplate_x_outer,
        rules_box=design.rules_box,
        keepout_boxes=design.keepout_boxes,
        footplate_box=footplate_box,
    )
