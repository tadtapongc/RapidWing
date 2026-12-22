"""Build and submit the Studio's single cases and grid studies on the cluster.

``python -m rapidwing.cfd.launch SPEC.json`` runs on the login node with the code the Studio synced
there. The last line it prints is the result as JSON. Sweeps and optimizations use the CLI instead.
"""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

from rapidwing.cad.stl_builder import export_wing_stls
from rapidwing.cfd.rapidfoam_adapter import generate_case, generate_grid_study_cases
from rapidwing.cfd.runner import CaseRunner, SlurmRunner
from rapidwing.geometry.constraints import validate_wing_geometry
from rapidwing.geometry.multipoint import apply_braking_dive, apply_drs_open, drs_open_constraints
from rapidwing.geometry.wing import build_wing_geometry
from rapidwing.schema import AirfoilSpec, ConstraintConfig, ElementSpec, StudyConfig, WingDesign


def resolve_design(
    study: StudyConfig,
    *,
    params: dict[str, float],
    airfoil_overrides: dict[str, Any],
    attitude: str,
    drs_open_aoa_deg: float,
    dive_mm: float,
    dive_pitch_deg: float,
) -> tuple[WingDesign, ConstraintConfig]:
    """The wing as set up in the designer: parameters, swapped airfoils and attitude."""
    design = study.build_design(params, name=f"{study.study_name}_preview")

    if airfoil_overrides:

        def _override(elems: tuple[ElementSpec, ...]) -> tuple[ElementSpec, ...]:
            return tuple(
                replace(e, airfoil=AirfoilSpec.from_value(ov, te_thickness_mm=e.te_thickness_mm))
                if (ov := airfoil_overrides.get(e.name)) is not None
                else e
                for e in elems
            )

        # Multi-station wings are lofted from the station copies, not from ``elements``.
        stations = design.stations and tuple(replace(st, elements=_override(st.elements)) for st in design.stations)
        design = replace(design, elements=_override(design.elements), stations=stations)

    constraints = study.constraints
    if attitude == "drs_open":
        design = apply_drs_open(design, open_aoa_deg=drs_open_aoa_deg)
        constraints = drs_open_constraints(constraints)
    elif attitude == "braking_dive":
        design = apply_braking_dive(design, dive_mm=dive_mm, pitch_deg=dive_pitch_deg)
    return design, constraints


def launch(spec: dict[str, Any], runner: CaseRunner | None = None) -> list[dict[str, Any]]:
    """Build the case(s) of ``spec`` in its ``out_dir``, submit them, and return one entry per case."""
    study = StudyConfig.from_dict(spec["study"])
    design, constraints = resolve_design(study, **spec["design"])
    if design.content_hash() != spec["design_hash"]:
        raise RuntimeError("The cluster built a different wing than the Studio shows; nothing was submitted")
    geom = build_wing_geometry(design)
    check = validate_wing_geometry(geom, constraints)
    if not check.valid:
        raise RuntimeError(f"Geometry validation failed: {check.summary}")

    out_dir = Path(spec["out_dir"])
    stl_paths, _reports = export_wing_stls(geom, out_dir / "stl", verify=True)
    if spec["kind"] == "grid":
        cases = generate_grid_study_cases(
            design,
            study.cfd,
            stl_paths,
            out_dir,
            base_name=spec["name"],
            base_preset=spec["base_preset"],
            levels=tuple(spec["levels"]),
            co_refine_surface=spec["co_refine_surface"],
        )
    else:
        case_dir = out_dir / "case"
        generate_case(
            design,
            study.cfd,
            stl_paths,
            case_dir,
            project_dir=out_dir,
            fidelity=spec["fidelity"],
            reconstruct=study.cfd.solver.get("reconstruct", "latest"),
            case_name=spec["name"],
        )
        cases = [{"case_name": spec["name"], "case_dir": str(case_dir)}]

    runner = runner or SlurmRunner(exclude=study.cfd.slurm.get("exclude"))
    for i, case in enumerate(cases):
        try:
            job_id = runner.submit(case["case_dir"]).job_id
        except Exception as exc:
            done = ", ".join(c["job_id"] for c in cases[:i]) or "none"
            raise RuntimeError(f"{exc} (jobs already submitted: {done})") from exc
        case.update(submitted=True, job_id=job_id, remote_case_dir=case["case_dir"])
    return cases


def main() -> int:
    spec = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    try:
        cases = launch(spec)
    except Exception as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(cases))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
