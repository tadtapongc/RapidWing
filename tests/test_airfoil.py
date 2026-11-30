"""Tests for .dat loading, smooth tau=sqrt(s) B-spline fit, morphing, CST, TE & LE closure."""

from __future__ import annotations

import numpy as np
import pytest

from rapidwing.geometry.airfoil import build_airfoil_curve, list_airfoils, load_dat
from rapidwing.geometry.section import polygon_signed_area
from rapidwing.schema import AirfoilSpec


def test_curated_airfoil_library_loads() -> None:
    names = list_airfoils()
    for expected in ("s1223", "e423", "ch10", "fx74cl5140", "goe417a", "naca0012"):
        assert expected in names
        xu, yu, xl, yl = load_dat(expected)
        assert xu[0] == pytest.approx(0.0)
        assert xu[-1] == pytest.approx(1.0)
        assert xl[0] == pytest.approx(0.0)
        assert xl[-1] == pytest.approx(1.0)
        assert np.all(np.diff(xu) > 0)
        assert np.all(np.diff(xl) > 0)


def test_finite_te_closure_and_positive_thickness() -> None:
    chord = 0.34
    spec = AirfoilSpec(name="s1223", te_thickness_mm=1.8, n_points=180)
    curve = build_airfoil_curve(spec, chord=chord, inverted=True)

    assert curve.te_thickness_rel * chord == pytest.approx(0.0018, abs=1e-6)
    # Upper must remain strictly >= lower across the entire chord (zero crossover on S1223)
    thickness = curve.upper_pts[:, 1] - curve.lower_pts[:, 1]
    assert np.all(thickness[1:] > 0.0)
    assert curve.max_thickness_rel > 0.10
    assert polygon_signed_area(curve.closed_contour) > 0.0


def test_camber_thickness_morphing_prevents_crossover() -> None:
    spec = AirfoilSpec(
        name=None,
        morph_weights={"s1223": 0.5, "e423": 0.3, "ch10": 0.2},
        te_thickness_mm=1.5,
    )
    curve = build_airfoil_curve(spec, chord=0.25, inverted=True)
    thickness = curve.upper_pts[:, 1] - curve.lower_pts[:, 1]
    assert np.all(thickness[1:] > 0.0)
    assert curve.te_thickness_rel * 0.25 == pytest.approx(0.0015, abs=1e-6)


def test_cst_perturbation_modifies_shape_cleanly() -> None:
    base = build_airfoil_curve(AirfoilSpec(name="e423", te_thickness_mm=1.5), chord=0.20)
    mod = build_airfoil_curve(
        AirfoilSpec(
            name="e423",
            cst_upper=(0.02, 0.03, 0.01),
            cst_lower=(0.01, 0.02, 0.01),
            te_thickness_mm=1.5,
        ),
        chord=0.20,
    )
    assert mod.max_thickness_rel > base.max_thickness_rel
    assert np.all((mod.upper_pts[:, 1] - mod.lower_pts[:, 1])[1:] > 0.0)


def test_min_le_radius_enforcement() -> None:
    chord = 0.14
    spec = AirfoilSpec(name="e423", te_thickness_mm=1.5, min_le_radius_mm=5.0)
    curve = build_airfoil_curve(spec, chord=chord, inverted=True)
    assert curve.le_radius_rel * chord * 1e3 >= 4.95
    assert curve.te_thickness_rel * chord * 1e3 == pytest.approx(1.5, abs=1e-3)
