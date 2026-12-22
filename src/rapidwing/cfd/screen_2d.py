"""Stage 0: Fast 2D Gmsh hybrid quad-BL + OpenFOAM simpleFoam pre-screener & 2D->3D bound lifter."""

from __future__ import annotations

import json
import math
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

import numpy as np

from rapidwing.geometry.section import layout_station_elements
from rapidwing.schema import ElementSection2D, StudyConfig


def gmsh_available() -> bool:
    """Return True if optional ``gmsh`` Python API is importable."""
    try:
        import gmsh  # noqa: F401
        return True
    except ImportError:
        return False


@dataclass(frozen=True)
class Screen2DResult:
    """Single 2D pre-screening evaluation result."""

    index: int
    params: dict[str, float]
    cl_2d: float | None
    cd_2d: float | None
    ld_2d: float | None
    converged: bool
    stalled: bool = False
    case_dir: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "params": self.params,
            "cl_2d": self.cl_2d,
            "cd_2d": self.cd_2d,
            "ld_2d": self.ld_2d,
            "converged": self.converged,
            "stalled": self.stalled,
            "case_dir": self.case_dir,
        }


def build_2d_gmsh_mesh(
    sections: Sequence[ElementSection2D],
    output_msh: str | Path,
    *,
    ground_y: float | None = None,
    upstream_m: float = 3.5,
    downstream_m: float = 7.0,
    top_m: float = 3.5,
    bottom_m: float = 3.5,
    first_layer_m: float = 6e-5,
    bl_ratio: float = 1.2,
    bl_thickness_m: float = 0.004,
    farfield_lc: float = 0.20,
    airfoil_lc: float = 0.004,
    span_thickness_m: float = 0.05,
) -> Path:
    """Generate a 1-cell-extruded 2D hybrid quad-BL Gmsh MSH 2.2 mesh for OpenFOAM ``gmshToFoam``.

    Requires ``pip install -e ".[2d]"`` (``gmsh``).
    """
    try:
        import gmsh
    except ImportError as exc:
        raise ImportError(
            "gmsh is required for Stage 0 2D meshing. Install with: pip install -e \".[2d]\""
        ) from exc

    all_pts = np.vstack([s.contour_zy for s in sections])
    z_min_w, z_max_w = float(np.min(all_pts[:, 0])), float(np.max(all_pts[:, 0]))
    y_min_w, y_max_w = float(np.min(all_pts[:, 1])), float(np.max(all_pts[:, 1]))

    z_inlet = z_max_w + upstream_m
    z_outlet = z_min_w - downstream_m
    y_top = y_max_w + top_m
    y_bot = float(ground_y) if ground_y is not None else (y_min_w - bottom_m)

    out_path = Path(output_msh)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("rapidwing_2d")
        geo = gmsh.model.geo

        # Outer wind-tunnel box in (x=0, y, z)
        p1 = geo.addPoint(0.0, y_bot, z_inlet, farfield_lc)
        p2 = geo.addPoint(0.0, y_top, z_inlet, farfield_lc)
        p3 = geo.addPoint(0.0, y_top, z_outlet, farfield_lc)
        p4 = geo.addPoint(0.0, y_bot, z_outlet, farfield_lc)

        l_inlet = geo.addLine(p1, p2)
        l_top = geo.addLine(p2, p3)
        l_outlet = geo.addLine(p3, p4)
        l_bottom = geo.addLine(p4, p1)
        outer_loop = geo.addCurveLoop([l_inlet, l_top, l_outlet, l_bottom])

        # Airfoil holes in (x=0, y, z)
        hole_loops: list[int] = []
        elem_curves: dict[str, list[int]] = {}
        all_af_curves: list[int] = []
        for sec in sections:
            c_zy = sec.contour_zy
            pt_tags = [geo.addPoint(0.0, float(p[1]), float(p[0]), airfoil_lc) for p in c_zy]
            curves = [
                geo.addLine(pt_tags[i], pt_tags[(i + 1) % len(pt_tags)])
                for i in range(len(pt_tags))
            ]
            loop = geo.addCurveLoop(curves)
            hole_loops.append(loop)
            elem_curves[sec.name] = curves
            all_af_curves.extend(curves)

        surf = geo.addPlaneSurface([outer_loop, *hole_loops])
        geo.synchronize()

        # Hybrid quad boundary layer around all airfoil walls
        bl = gmsh.model.mesh.field.add("BoundaryLayer")
        gmsh.model.mesh.field.setNumbers(bl, "CurvesList", all_af_curves)
        gmsh.model.mesh.field.setNumber(bl, "Size", first_layer_m)
        gmsh.model.mesh.field.setNumber(bl, "Ratio", bl_ratio)
        gmsh.model.mesh.field.setNumber(bl, "Thickness", bl_thickness_m)
        gmsh.model.mesh.field.setNumber(bl, "Quads", 1)
        gmsh.model.mesh.field.setAsBoundaryLayer(bl)

        # Extrude 1 cell thick in +x for OpenFOAM 2D empty patches
        ext = geo.extrude([(2, surf)], span_thickness_m, 0.0, 0.0, numElements=[1], recombine=True)
        geo.synchronize()

        top_face = ext[0][1]
        vol_tag = ext[1][1]
        side_surfs = [tag for dim, tag in ext[2:] if dim == 2]

        gmsh.model.addPhysicalGroup(3, [vol_tag], name="internal")
        gmsh.model.addPhysicalGroup(2, [surf, top_face], name="frontAndBack")
        # First 4 side surfaces correspond to outer loop [inlet, top, outlet, bottom]
        if len(side_surfs) >= 4:
            gmsh.model.addPhysicalGroup(2, [side_surfs[0]], name="inlet")
            gmsh.model.addPhysicalGroup(2, [side_surfs[1]], name="top")
            gmsh.model.addPhysicalGroup(2, [side_surfs[2]], name="outlet")
            gmsh.model.addPhysicalGroup(2, [side_surfs[3]], name="ground")
            cursor = 4
            for sec in sections:
                n_c = len(elem_curves[sec.name])
                gmsh.model.addPhysicalGroup(2, side_surfs[cursor : cursor + n_c], name=sec.name)
                cursor += n_c

        gmsh.option.setNumber("Mesh.MshFileVersion", 2.2)
        gmsh.model.mesh.generate(3)
        gmsh.write(str(out_path))
    finally:
        gmsh.finalize()

    return out_path


def write_2d_openfoam_case(
    case_dir: str | Path,
    sections: Sequence[ElementSection2D],
    *,
    velocity: float = 20.0,
    ground_mode: str = "slip",
    turbulence_intensity: float = 0.005,
    end_time: int = 600,
    span_thickness_m: float = 0.05,
    msh_filename: str = "wing2d.msh",
    openfoam_source: str = "$HOME/OpenFOAM/OpenFOAM-v2606/etc/bashrc",
) -> Path:
    """Write a lightweight, self-contained 2D OpenFOAM v2606 ``simpleFoam`` case directory.

    ``ground_mode`` sets the lower boundary, patch ``ground`` in ``build_2d_gmsh_mesh``: the
    track for a front wing (``moving`` or ``fixed``), or a far boundary (``slip``).
    """
    base = Path(case_dir)
    for sub in ("0", "constant", "system"):
        (base / sub).mkdir(parents=True, exist_ok=True)

    elem_names = [s.name for s in sections]
    total_chord = sum(s.chord for s in sections)
    a_ref = max(total_chord * span_thickness_m, 1e-4)

    # Turbulence inlet values (kOmegaSST)
    k_val = 1.5 * (velocity * turbulence_intensity) ** 2
    nu = 1.516e-5
    omega_val = max(k_val / (10.0 * nu), 1.0)
    # The ground is a wall (wall functions, wall distance) unless it is a slip boundary.
    wall_names = [*elem_names, "ground"] if ground_mode in ("moving", "fixed") else elem_names
    slip_ground = "" if "ground" in wall_names else "    ground       { type slip; }\n"
    wall_u = {name: "type noSlip;" for name in wall_names}
    if ground_mode == "moving":
        wall_u["ground"] = f"type fixedValue; value uniform (0 0 {-velocity:.6g});"

    elem_u_block = slip_ground + "\n".join(f"    {n} {{ {bc} }}" for n, bc in wall_u.items())
    elem_p_block = slip_ground + "\n".join(f"    {n} {{ type zeroGradient; }}" for n in wall_names)
    elem_k_block = slip_ground + "\n".join(
        f"    {n} {{ type kqRWallFunction; value uniform {k_val:.6e}; }}" for n in wall_names
    )
    elem_w_block = slip_ground + "\n".join(
        f"    {n} {{ type omegaWallFunction; value uniform {omega_val:.6e}; }}" for n in wall_names
    )
    elem_nut_block = slip_ground + "\n".join(
        f"    {n} {{ type nutUSpaldingWallFunction; value uniform 0; }}" for n in wall_names
    )

    (base / "0" / "U").write_text(
        f"""FoamFile {{ version 2.0; format ascii; class volVectorField; object U; }}
dimensions [0 1 -1 0 0 0 0];
internalField uniform (0 0 {-velocity:.6g});
boundaryField
{{
    inlet        {{ type fixedValue; value uniform (0 0 {-velocity:.6g}); }}
    outlet       {{ type inletOutlet; inletValue uniform (0 0 {-velocity:.6g}); value uniform (0 0 {-velocity:.6g}); }}
    top          {{ type slip; }}
    frontAndBack {{ type empty; }}
{elem_u_block}
}}
""",
        encoding="utf-8",
    )

    (base / "0" / "p").write_text(
        f"""FoamFile {{ version 2.0; format ascii; class volScalarField; object p; }}
dimensions [0 2 -2 0 0 0 0];
internalField uniform 0;
boundaryField
{{
    inlet        {{ type zeroGradient; }}
    outlet       {{ type fixedValue; value uniform 0; }}
    top          {{ type slip; }}
    frontAndBack {{ type empty; }}
{elem_p_block}
}}
""",
        encoding="utf-8",
    )

    (base / "0" / "k").write_text(
        f"""FoamFile {{ version 2.0; format ascii; class volScalarField; object k; }}
dimensions [0 2 -2 0 0 0 0];
internalField uniform {k_val:.6e};
boundaryField
{{
    inlet        {{ type fixedValue; value uniform {k_val:.6e}; }}
    outlet       {{ type zeroGradient; }}
    top          {{ type slip; }}
    frontAndBack {{ type empty; }}
{elem_k_block}
}}
""",
        encoding="utf-8",
    )

    (base / "0" / "omega").write_text(
        f"""FoamFile {{ version 2.0; format ascii; class volScalarField; object omega; }}
dimensions [0 0 -1 0 0 0 0];
internalField uniform {omega_val:.6e};
boundaryField
{{
    inlet        {{ type fixedValue; value uniform {omega_val:.6e}; }}
    outlet       {{ type zeroGradient; }}
    top          {{ type slip; }}
    frontAndBack {{ type empty; }}
{elem_w_block}
}}
""",
        encoding="utf-8",
    )

    (base / "0" / "nut").write_text(
        f"""FoamFile {{ version 2.0; format ascii; class volScalarField; object nut; }}
dimensions [0 2 -1 0 0 0 0];
internalField uniform 0;
boundaryField
{{
    inlet        {{ type calculated; value uniform 0; }}
    outlet       {{ type calculated; value uniform 0; }}
    top          {{ type slip; }}
    frontAndBack {{ type empty; }}
{elem_nut_block}
}}
""",
        encoding="utf-8",
    )

    (base / "constant" / "transportProperties").write_text(
        f"""FoamFile {{ version 2.0; format ascii; class dictionary; object transportProperties; }}
transportModel Newtonian;
nu [0 2 -1 0 0 0 0] {nu};
""",
        encoding="utf-8",
    )

    (base / "constant" / "turbulenceProperties").write_text(
        """FoamFile { version 2.0; format ascii; class dictionary; object turbulenceProperties; }
simulationType RAS;
RAS
{
    RASModel        kOmegaSST;
    turbulence      on;
    printCoeffs     on;
}
""",
        encoding="utf-8",
    )

    patch_list = " ".join(elem_names)
    (base / "system" / "controlDict").write_text(
        f"""FoamFile {{ version 2.0; format ascii; class dictionary; object controlDict; }}
application     simpleFoam;
startFrom       startTime;
startTime       0;
stopAt          endTime;
endTime         {end_time};
deltaT          1;
writeControl    timeStep;
writeInterval   {end_time};
purgeWrite      1;
writeFormat     ascii;
writePrecision  8;
functions
{{
    forceCoeffs
    {{
        type            forceCoeffs;
        libs            (forces);
        writeControl    timeStep;
        writeInterval   1;
        patches         ({patch_list});
        rho             rhoInf;
        rhoInf          1.225;
        liftDir         (0 -1 0);
        dragDir         (0 0 -1);
        CofR            (0 0 0);
        pitchAxis       (1 0 0);
        magUInf         {velocity:.6g};
        lRef            {total_chord:.6g};
        Aref            {a_ref:.6g};
    }}
}}
""",
        encoding="utf-8",
    )

    (base / "system" / "fvSchemes").write_text(
        """FoamFile { version 2.0; format ascii; class dictionary; object fvSchemes; }
ddtSchemes       { default steadyState; }
gradSchemes      { default cellLimited Gauss linear 1; }
divSchemes
{
    default                     none;
    div(phi,U)                  bounded Gauss linearUpwind grad(U);
    div(phi,k)                  bounded Gauss upwind;
    div(phi,omega)              bounded Gauss upwind;
    div((nuEff*dev2(T(grad(U))))) Gauss linear;
}
laplacianSchemes { default Gauss linear limited corrected 0.5; }
interpolationSchemes { default linear; }
snGradSchemes    { default limited corrected 0.5; }
wallDist         { method meshWave; }
""",
        encoding="utf-8",
    )

    (base / "system" / "fvSolution").write_text(
        """FoamFile { version 2.0; format ascii; class dictionary; object fvSolution; }
solvers
{
    p { solver GAMG; smoother GaussSeidel; tolerance 1e-7; relTol 0.01; }
    "(U|k|omega)" { solver smoothSolver; smoother symGaussSeidel; tolerance 1e-7; relTol 0.01; }
}
SIMPLE
{
    nNonOrthogonalCorrectors 1;
    consistent yes;
    residualControl { p 1e-4; U 1e-4; "(k|omega)" 1e-4; }
}
relaxationFactors
{
    fields { p 0.7; }
    equations { U 0.7; k 0.5; omega 0.5; }
}
""",
        encoding="utf-8",
    )

    # gmshToFoam makes every patch type "patch"; wall functions and meshWave need "wall".
    wall_types = "\n".join(f"    {n} {{ type wall; }}" for n in wall_names)
    (base / "system" / "changeDictionaryDict").write_text(
        f"""FoamFile {{ version 2.0; format ascii; class dictionary; object changeDictionaryDict; }}
boundary
{{
    frontAndBack {{ type empty; }}
{wall_types}
}}
""",
        encoding="utf-8",
    )

    allrun = base / "Allrun"
    allrun.write_text(
        f"""#!/bin/bash
set -eo pipefail  # no -u: the OpenFOAM bashrc reads unset variables
source {openfoam_source}
gmshToFoam {msh_filename} > log.gmshToFoam 2>&1
changeDictionary > log.changeDictionary 2>&1
simpleFoam > log.simpleFoam 2>&1
""",
        encoding="utf-8",
    )
    allrun.chmod(0o755)
    return base


def lift_2d_bounds_to_3d(
    results: Sequence[Screen2DResult],
    base_design_space: dict[str, tuple[float, float]],
    *,
    top_fraction: float = 0.35,
    aoa_upper_margin_deg: float = 8.0,
    aoa_lower_margin_deg: float = 2.0,
    slot_margin_fraction: float = 0.15,
) -> dict[str, tuple[float, float]]:
    """Narrow Stage 1 3D design bounds from non-stalled Stage 0 2D screening results.

    **Low-AR 3D Downwash Rule (Audited):** FSAE wings (AR ~ 1.5) stall 5-15 deg LATER in 3D
    than in 2D due to induced downwash and tip-vortex stabilization. Therefore, for every
    ``*.aoa_deg`` variable, this lifter explicitly adds ``+aoa_upper_margin_deg`` (default +8 deg)
    above the best 2D upper AoA (clamped to ``base_design_space``) so 3D optima are never clipped.
    """
    viable = [
        r for r in results
        if r.converged and not r.stalled and r.cl_2d is not None and r.cd_2d is not None and r.cd_2d > 0.0
    ]
    if len(viable) < 3:
        return dict(base_design_space)

    # Rank viable 2D candidates by composite Cl + L/D quality
    cls = np.array([float(r.cl_2d) for r in viable])  # type: ignore[arg-type]
    lds = np.array([float(r.cl_2d) / max(float(r.cd_2d), 1e-6) for r in viable])  # type: ignore[arg-type]
    cl_n = (cls - cls.min()) / max(float(np.ptp(cls)), 1e-6)
    ld_n = (lds - lds.min()) / max(float(np.ptp(lds)), 1e-6)
    scores = 0.6 * cl_n + 0.4 * ld_n

    n_keep = max(3, int(math.ceil(len(viable) * top_fraction)))
    top_idx = np.argsort(scores)[::-1][:n_keep]
    elite = [viable[int(i)] for i in top_idx]

    lifted: dict[str, tuple[float, float]] = {}
    for key, (base_lo, base_hi) in base_design_space.items():
        vals = [float(r.params[key]) for r in elite if key in r.params]
        if not vals:
            lifted[key] = (base_lo, base_hi)
            continue

        vmin, vmax = min(vals), max(vals)
        span = max(base_hi - base_lo, 1e-9)

        if key.endswith(".aoa_deg") or key == "aoa_deg":
            # Explicitly expand upper AoA bound for 3D low-AR induced downwash delay
            new_lo = max(base_lo, vmin - aoa_lower_margin_deg)
            new_hi = min(base_hi, vmax + aoa_upper_margin_deg)
        else:
            pad = slot_margin_fraction * span
            new_lo = max(base_lo, vmin - pad)
            new_hi = min(base_hi, vmax + pad)

        if new_hi - new_lo < 0.1 * span:
            mid = 0.5 * (new_lo + new_hi)
            new_lo = max(base_lo, mid - 0.1 * span)
            new_hi = min(base_hi, mid + 0.1 * span)
        lifted[key] = (float(new_lo), float(new_hi))

    return lifted


def _read_2d_coefficients(path: Path, window: int = 50) -> tuple[float, float] | None:
    """Mean ``(Cl, Cd)`` of the last ``window`` iterations of an OpenFOAM ``coefficient.dat``.

    Columns are found by name: v2606 writes ``Time Cd Cd(f) Cd(r) Cl ...``, other versions differ.
    """
    names: list[str] = []
    rows: list[list[str]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        cols = line.lstrip("# \t").split()
        if line.lstrip().startswith("#"):
            if "Cd" in cols and "Cl" in cols:
                names = cols
        elif cols and len(cols) == len(names):
            rows.append(cols)
    if not rows:
        return None
    i_cl, i_cd = names.index("Cl"), names.index("Cd")
    tail = np.array([[float(r[i_cl]), float(r[i_cd])] for r in rows[-window:]])
    cl, cd = tail.mean(axis=0)
    return float(cl), float(cd)


Eval2DFn = Callable[[int, dict[str, float], list[ElementSection2D], Path], Screen2DResult]


def run_2d_screen(
    study: StudyConfig,
    out_dir: str | Path,
    *,
    n_samples: int = 32,
    seed: int = 42,
    run_local: bool = False,
    aoa_upper_margin_deg: float = 8.0,
    eval_2d_fn: Eval2DFn | None = None,
) -> tuple[list[Screen2DResult], dict[str, tuple[float, float]]]:
    """Run Stage 0 2D Sobol pre-screening and return ``(results, lifted_3d_design_space)``."""
    from rapidwing.optimize.driver import DesignSpaceCodec, SobolProposer

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    codec = DesignSpaceCodec(study.design_space)
    proposer = SobolProposer(seed=seed)
    cands = proposer.propose(study, codec, [], [], n_samples)

    openfoam_source = study.cfd.slurm.get("openfoam_source")
    source_kw = {"openfoam_source": str(openfoam_source)} if openfoam_source else {}
    results: list[Screen2DResult] = []
    for idx, params in enumerate(cands):
        design = study.build_design(params, name=f"s2d_{idx:04d}")
        sections = layout_station_elements(
            design.elements,
            anchor_mode=design.anchor_mode,
            anchor_z=design.anchor_z,
            anchor_y=design.anchor_y,
            ride_height_m=design.ride_height_m,
            rules_box=design.rules_box,
            gurney_height_mm=design.gurney_height_mm,
            gurney_thickness_mm=design.gurney_thickness_mm,
        )
        cdir = out / f"s2d_{idx:04d}"

        if eval_2d_fn is not None:
            res = eval_2d_fn(idx, params, sections, cdir)
        else:
            ground_y = 0.0 if study.wing_type == "front" else None
            write_2d_openfoam_case(
                cdir,
                sections,
                velocity=study.cfd.velocity,
                # Without a ground (rear wing) the lower boundary is far away, whatever the 3D setup.
                ground_mode=study.cfd.ground_mode if ground_y is not None else "slip",
                turbulence_intensity=study.cfd.turbulence_intensity,
                **source_kw,
            )
            if gmsh_available():
                build_2d_gmsh_mesh(sections, cdir / "wing2d.msh", ground_y=ground_y)
            cl_2d = cd_2d = ld_2d = None
            converged = False
            if run_local and (cdir / "wing2d.msh").is_file():
                proc = subprocess.run(["bash", "Allrun"], cwd=str(cdir), capture_output=True, text=True, check=False)
                converged = proc.returncode == 0
                coeff_files = sorted((cdir / "postProcessing" / "forceCoeffs").glob("*/coefficient.dat"))
                if converged and coeff_files:
                    coeffs = _read_2d_coefficients(coeff_files[-1])
                    if coeffs is not None:
                        cl_2d, cd_2d = coeffs
                        ld_2d = cl_2d / max(abs(cd_2d), 1e-6)
            res = Screen2DResult(
                index=idx,
                params=params,
                cl_2d=cl_2d,
                cd_2d=cd_2d,
                ld_2d=ld_2d,
                converged=converged,
                stalled=(ld_2d is not None and ld_2d < 2.0),
                case_dir=str(cdir),
            )
        results.append(res)

    lifted = lift_2d_bounds_to_3d(
        results,
        study.design_space,
        aoa_upper_margin_deg=aoa_upper_margin_deg,
    )
    (out / "screen2d_summary.json").write_text(
        json.dumps(
            {
                "study_name": study.study_name,
                "n_samples": len(results),
                "aoa_upper_margin_deg": aoa_upper_margin_deg,
                "lifted_design_space": {k: list(v) for k, v in lifted.items()},
                "results": [r.to_dict() for r in results],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return results, lifted
