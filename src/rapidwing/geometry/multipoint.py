"""Multi-point aerodynamic operating-point transforms: Front Wing braking dive, Rear Wing DRS, dirty air."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Literal

from rapidwing.schema import CfdConfig, ConstraintConfig, ElementSpec, StationSpec, WingDesign

if TYPE_CHECKING:
    from rapidwing.cfd.evaluator import TrialResult


def apply_braking_dive(
    design: WingDesign,
    *,
    dive_mm: float = 10.0,
    pitch_deg: float = 1.0,
) -> WingDesign:
    """Transform a Front Wing design into a braking-dive attitude (lower ride height + nose-down pitch).

    Default matches Zerihan & Zhang ground-effect stall guard: ``-10 mm`` ride height, ``+1.0 deg`` pitch.
    """
    dh = float(dive_mm) * 1e-3

    def _pitch_elems(elems: tuple[ElementSpec, ...]) -> tuple[ElementSpec, ...]:
        return tuple(replace(e, aoa_deg=e.aoa_deg + float(pitch_deg)) for e in elems)

    new_elems = _pitch_elems(design.elements)
    new_rh = (design.ride_height_m - dh) if design.ride_height_m is not None else None
    new_ay = design.anchor_y - dh

    new_stations: tuple[StationSpec, ...] | None = None
    if design.stations is not None:
        new_stations = tuple(
            replace(
                st,
                elements=_pitch_elems(st.elements),
                anchor_y=(st.anchor_y - dh) if st.anchor_y is not None else None,
                ride_height_m=(st.ride_height_m - dh) if st.ride_height_m is not None else None,
            )
            for st in design.stations
        )

    return replace(
        design,
        name=f"{design.name}_dive",
        elements=new_elems,
        anchor_y=new_ay,
        ride_height_m=new_rh,
        stations=new_stations,
    )


def apply_drs_open(
    design: WingDesign,
    *,
    flap_indices: tuple[int, ...] = (-1,),
    open_aoa_deg: float = 6.0,
    open_slot_gap_m: float | None = 0.045,
) -> WingDesign:
    """Transform a Rear Wing design into a DRS-open low-drag configuration.

    Pivots the specified flap(s) (default: top flap ``-1``) to ``open_aoa_deg`` and opens the
    DRS slot gap to ``open_slot_gap_m`` (if specified) while keeping rules-box compliance.
    """
    n = len(design.elements)
    resolved_indices = {(idx % n) for idx in flap_indices}

    def _open_elems(elems: tuple[ElementSpec, ...]) -> tuple[ElementSpec, ...]:
        out: list[ElementSpec] = []
        for idx, e in enumerate(elems):
            if idx in resolved_indices:
                new_gap = open_slot_gap_m if (open_slot_gap_m is not None and idx > 0) else e.slot_gap
                out.append(replace(e, aoa_deg=float(open_aoa_deg), slot_gap=new_gap))
            else:
                out.append(e)
        return tuple(out)

    new_stations: tuple[StationSpec, ...] | None = None
    if design.stations is not None:
        new_stations = tuple(replace(st, elements=_open_elems(st.elements)) for st in design.stations)

    return replace(
        design,
        name=f"{design.name}_drs_open",
        elements=_open_elems(design.elements),
        stations=new_stations,
    )


def drs_open_constraints(base: ConstraintConfig) -> ConstraintConfig:
    """Relax monotonic AoA progression for DRS-open validation while keeping safety/box/collision checks."""
    return replace(base, min_monotone_aoa_deg=-90.0)


def apply_dirty_air(
    cfd_cfg: CfdConfig,
    *,
    turbulence_intensity: float = 0.08,
) -> CfdConfig:
    """Return an elevated-turbulence ``CfdConfig`` for Rear Wing wake/dirty-air robustness checks."""
    return replace(cfd_cfg, turbulence_intensity=float(turbulence_intensity))


@dataclass(frozen=True)
class MultipointReport:
    """Comparison metrics between nominal and off-design (DRS-open or braking-dive) CFD results."""

    mode: Literal["drs", "dive"]
    nominal_df_N: float | None
    nominal_drag_N: float | None
    off_design_df_N: float | None
    off_design_drag_N: float | None
    drag_reduction_pct: float | None = None
    df_change_pct: float | None = None
    cop_shift_m: float | None = None
    ground_stall_warning: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "mode": self.mode,
            "nominal_df_N": self.nominal_df_N,
            "nominal_drag_N": self.nominal_drag_N,
            "off_design_df_N": self.off_design_df_N,
            "off_design_drag_N": self.off_design_drag_N,
            "drag_reduction_pct": self.drag_reduction_pct,
            "df_change_pct": self.df_change_pct,
            "cop_shift_m": self.cop_shift_m,
            "ground_stall_warning": self.ground_stall_warning,
        }


def summarize_multipoint(
    nominal: TrialResult,
    off_design: TrialResult,
    *,
    mode: Literal["drs", "dive"],
    stall_drop_threshold_pct: float = -5.0,
) -> MultipointReport:
    """Compute DRS drag-reduction or braking-dive ground-effect stall sensitivity metrics."""
    n_df, n_dr = nominal.downforce_N, nominal.drag_N
    o_df, o_dr = off_design.downforce_N, off_design.drag_N

    drag_red_pct: float | None = None
    df_chg_pct: float | None = None
    cop_shift: float | None = None
    stall_warn = False

    if n_dr is not None and o_dr is not None and abs(n_dr) > 1e-6:
        drag_red_pct = 100.0 * (n_dr - o_dr) / n_dr
    if n_df is not None and o_df is not None and abs(n_df) > 1e-6:
        df_chg_pct = 100.0 * (o_df - n_df) / n_df
        if mode == "dive" and df_chg_pct < stall_drop_threshold_pct:
            stall_warn = True
    if nominal.cop_z is not None and off_design.cop_z is not None:
        cop_shift = off_design.cop_z - nominal.cop_z

    return MultipointReport(
        mode=mode,
        nominal_df_N=n_df,
        nominal_drag_N=n_dr,
        off_design_df_N=o_df,
        off_design_drag_N=o_dr,
        drag_reduction_pct=drag_red_pct,
        df_change_pct=df_chg_pct,
        cop_shift_m=cop_shift,
        ground_stall_warning=stall_warn,
    )
