"""Tests for exact bracketed 1D bisection slot_gap placement and multi-element layout."""

from __future__ import annotations

import numpy as np
import pytest

from rapidwing.geometry.section import (
    layout_station_elements,
    point_to_segments_distance,
    polygons_intersect,
)
from rapidwing.schema import AirfoilSpec, Box3D, ElementSpec


@pytest.mark.parametrize(
    "overlap,gap,aoa1",
    [
        (0.015, 0.014, 28.0),   # positive overlap
        (0.000, 0.012, 32.0),   # zero overlap
        (-0.004, 0.015, 36.0),  # negative overlap (feasible: |overlap| < gap)
        (0.022, 0.020, 45.0),   # high-AoA positive overlap
    ],
)
def test_exact_bisection_slot_gap_accuracy(overlap: float, gap: float, aoa1: float) -> None:
    elems = (
        ElementSpec("mainplane", AirfoilSpec("s1223", te_thickness_mm=1.8), chord=0.34, aoa_deg=6.0),
        ElementSpec(
            "flap1",
            AirfoilSpec("e423", te_thickness_mm=1.5),
            chord=0.20,
            aoa_deg=aoa1,
            slot_gap=gap,
            slot_overlap=overlap,
        ),
    )
    sections = layout_station_elements(elems, anchor_mode="fixed", anchor_z=0.20, anchor_y=0.65)
    main, flap1 = sections

    assert flap1.le_zy[0] == pytest.approx(main.te_zy[0] + overlap, abs=1e-9)
    # Flap must sit above mainplane TE (suction-side half-space for inverted wing)
    assert flap1.le_zy[1] > main.te_zy[1]
    assert not polygons_intersect(main.contour_zy, flap1.contour_zy)

    measured_gap = point_to_segments_distance(np.asarray(main.te_zy), flap1.contour_zy)
    assert measured_gap == pytest.approx(gap, abs=1e-5)
    assert flap1.slot_gap_actual_m == pytest.approx(gap, abs=1e-5)


def test_infeasible_large_negative_overlap_raises() -> None:
    elems = (
        ElementSpec("mainplane", AirfoilSpec("s1223"), chord=0.34, aoa_deg=6.0),
        ElementSpec(
            "flap1",
            AirfoilSpec("e423"),
            chord=0.20,
            aoa_deg=25.0,
            slot_gap=0.010,
            slot_overlap=-0.025,  # 25 mm behind TE cannot achieve 10 mm Euclidean distance
        ),
    )
    with pytest.raises(ValueError, match="Infeasible slot_gap"):
        layout_station_elements(elems, anchor_mode="fixed")


def test_auto_pack_and_gurney_flap() -> None:
    rb = Box3D(min=(0.0, 0.50, -0.50), max=(0.50, 1.20, 0.25))
    elems = (
        ElementSpec("mainplane", AirfoilSpec("s1223", te_thickness_mm=1.8), chord=0.34, aoa_deg=6.0),
        ElementSpec(
            "flap1",
            AirfoilSpec("e423", te_thickness_mm=1.5),
            chord=0.20,
            aoa_deg=28.0,
            slot_gap=0.016,
            slot_overlap=0.010,
        ),
        ElementSpec(
            "flap2",
            AirfoilSpec("e423", te_thickness_mm=1.5),
            chord=0.14,
            aoa_deg=54.0,
            slot_gap=0.014,
            slot_overlap=0.008,
        ),
    )
    sections = layout_station_elements(
        elems,
        anchor_mode="auto_pack",
        rules_box=rb,
        pack_margin_m=0.005,
        gurney_height_mm=8.0,
        gurney_thickness_mm=1.5,
    )
    assert len(sections) == 3
    assert sections[-1].gurney_zy is not None

    all_pts = np.vstack([s.contour_zy for s in sections])
    assert float(np.min(all_pts[:, 0])) == pytest.approx(rb.min[2] + 0.005, abs=1e-6)
    assert float(np.max(all_pts[:, 1])) == pytest.approx(rb.max[1] - 0.005, abs=1e-6)
