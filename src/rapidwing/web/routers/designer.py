"""Wing Designer API: live 2D section geometry, <15 ms rules gate, 3D STLs, STEP & case export."""

from __future__ import annotations

import io
import json
import tempfile
import time
import zipfile
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal

import numpy as np
from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, Field

from rapidwing.cad.step_exporter import build123d_available, export_wing_step
from rapidwing.cad.stl_builder import (
    _format_ascii_stl_region,
    build_wing_meshes,
    check_mesh_watertight,
    export_combined_stl,
    export_wing_stls,
)
from rapidwing.cfd.rapidfoam_adapter import generate_case
from rapidwing.geometry.airfoil import list_airfoils
from rapidwing.geometry.constraints import validate_wing_geometry
from rapidwing.geometry.multipoint import (
    apply_braking_dive,
    apply_drs_open,
    drs_open_constraints,
)
from rapidwing.geometry.wing import build_wing_geometry
from rapidwing.schema import AirfoilSpec, ElementSpec, StudyConfig, WingDesign
from rapidwing.web.state import AIRFOILS_DIR, RUNS_DIR, STUDIES_DIR

router = APIRouter(prefix="/api", tags=["designer"])


class DesignPreviewRequest(BaseModel):
    study_file: str = "rear_wing_3elem.json"
    params: dict[str, float] = Field(default_factory=dict)
    attitude: Literal["nominal", "drs_open", "braking_dive"] = "nominal"
    station_index: int = 0
    airfoil_overrides: dict[str, Any] = Field(default_factory=dict)
    drs_open_aoa_deg: float = 6.0
    dive_mm: float = 10.0
    dive_pitch_deg: float = 1.0


class ExportCaseRequest(DesignPreviewRequest):
    out_name: str = "studio_design"
    fidelity: Literal["fast", "standard", "fine"] = "fast"
    reconstruct: Literal["none", "latest", "all"] = "none"
    build_case: bool = True
    combined_stl: bool = True


def resolve_study_path(study_file: str) -> Path:
    p = Path(study_file)
    if p.is_file():
        return p
    cand = STUDIES_DIR / Path(study_file).name
    if cand.is_file():
        return cand
    raise HTTPException(status_code=404, detail=f"Study config not found: {study_file}")


def _build_design_from_request(req: DesignPreviewRequest) -> tuple[StudyConfig, WingDesign, Any]:
    study = StudyConfig.from_json(resolve_study_path(req.study_file))
    design = study.build_design(req.params, name=f"{study.study_name}_preview")

    if req.airfoil_overrides:
        new_elems: list[ElementSpec] = []
        for elem in design.elements:
            ov = req.airfoil_overrides.get(elem.name)
            if ov is not None:
                af = AirfoilSpec.from_value(ov, te_thickness_mm=elem.te_thickness_mm)
                new_elems.append(replace(elem, airfoil=af))
            else:
                new_elems.append(elem)
        design = replace(design, elements=tuple(new_elems))

    constraints = study.constraints
    if req.attitude == "drs_open":
        design = apply_drs_open(design, open_aoa_deg=req.drs_open_aoa_deg)
        constraints = drs_open_constraints(constraints)
    elif req.attitude == "braking_dive":
        design = apply_braking_dive(design, dive_mm=req.dive_mm, pitch_deg=req.dive_pitch_deg)

    return study, design, constraints


@router.get("/studies")
def list_studies() -> dict[str, Any]:
    """List available study JSON presets in ``studies/`` with their full schema."""
    items: list[dict[str, Any]] = []
    if STUDIES_DIR.is_dir():
        for path in sorted(STUDIES_DIR.glob("*.json")):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                items.append(
                    {
                        "file": path.name,
                        "path": str(path),
                        "study_name": raw.get("study_name", path.stem),
                        "wing_type": raw.get("wing_type", "rear"),
                        "config": raw,
                    }
                )
            except Exception:
                continue
    return {
        "studies": items,
        "airfoils": list_airfoils(AIRFOILS_DIR),
        "capabilities": {
            "build123d": build123d_available(),
        },
    }


@router.post("/design/preview")
def preview_design(req: DesignPreviewRequest) -> dict[str, Any]:
    """Build WingGeometry + run <15 ms rules gate and return 2D contours, gaps, and box data."""
    t0 = time.perf_counter()
    study, design, constraints = _build_design_from_request(req)
    try:
        geom = build_wing_geometry(design, airfoil_dir=AIRFOILS_DIR)
        vres = validate_wing_geometry(geom, constraints)
    except Exception as exc:
        return {
            "valid": False,
            "elapsed_ms": round((time.perf_counter() - t0) * 1e3, 2),
            "design_hash": design.content_hash(),
            "wing_type": design.wing_type,
            "attitude": req.attitude,
            "rules_box": design.rules_box.to_dict(),
            "keepout_boxes": [b.to_dict() for b in design.keepout_boxes],
            "error": str(exc),
            "violations": [{"code": "geometry_error", "message": str(exc), "margin": 1.0}],
            "metrics": {},
            "elements": [],
        }

    st_idx = max(0, min(req.station_index, len(geom.stations) - 1))
    st = geom.stations[st_idx]

    elems_out: list[dict[str, Any]] = []
    for idx, el in enumerate(st.elements):
        slot_arrow = None
        if idx > 0 and el.slot_gap_actual_m is not None:
            up_te = np.asarray(st.elements[idx - 1].te_zy, dtype=float)
            dists = np.linalg.norm(el.contour_zy - up_te[None, :], axis=1)
            j = int(np.argmin(dists))
            slot_arrow = {
                "from_zy": [float(up_te[0]), float(up_te[1])],
                "to_zy": [float(el.contour_zy[j, 0]), float(el.contour_zy[j, 1])],
                "gap_mm": round(float(el.slot_gap_actual_m * 1e3), 2),
            }
        elems_out.append(
            {
                "name": el.name,
                "chord": el.chord,
                "aoa_deg": el.aoa_deg,
                "le_zy": [round(el.le_zy[0], 5), round(el.le_zy[1], 5)],
                "te_zy": [round(el.te_zy[0], 5), round(el.te_zy[1], 5)],
                "te_thickness_mm": round(el.te_thickness_m * 1e3, 2),
                "max_thickness_mm": round(el.max_thickness_m * 1e3, 2),
                "le_radius_mm": round(el.le_radius_m * 1e3, 2),
                "slot_gap_mm": round(el.slot_gap_actual_m * 1e3, 2) if el.slot_gap_actual_m is not None else None,
                "slot_overlap_mm": round(el.slot_overlap_m * 1e3, 2) if el.slot_overlap_m is not None else None,
                "slot_arrow": slot_arrow,
                "contour_zy": [[round(float(z), 5), round(float(y), 5)] for z, y in el.contour_zy],
                "has_gurney": el.gurney_zy is not None,
            }
        )

    ep_zy = (
        [[round(float(z), 5), round(float(y), 5)] for z, y in geom.endplate_outline_zy]
        if geom.endplate_outline_zy is not None
        else None
    )

    return {
        "valid": vres.valid,
        "elapsed_ms": round((time.perf_counter() - t0) * 1e3, 2),
        "design_hash": design.content_hash(),
        "wing_type": design.wing_type,
        "attitude": req.attitude,
        "station_count": len(geom.stations),
        "station_xs": [round(s.x, 4) for s in geom.stations],
        "station_index": st_idx,
        "rules_box": geom.rules_box.to_dict(),
        "keepout_boxes": [b.to_dict() for b in geom.keepout_boxes],
        "domain_box": study.cfd.domain_box.to_dict(),
        "ground_mode": study.cfd.ground_mode,
        "endplate_zy": ep_zy,
        "footplate_box": geom.footplate_box.to_dict() if geom.footplate_box is not None else None,
        "elements": elems_out,
        "metrics": {k: round(float(v), 3) for k, v in vres.metrics.items()},
        "violations": [
            {"code": v.code, "message": v.message, "margin": round(float(v.margin), 5)}
            for v in vres.violations
        ],
    }


@router.post("/design/stl-bundle")
def preview_stl_bundle(req: DesignPreviewRequest) -> dict[str, Any]:
    """Generate watertight per-part ASCII STLs in memory for live Three.js 3D rendering."""
    t0 = time.perf_counter()
    study, design, _constraints = _build_design_from_request(req)
    try:
        geom = build_wing_geometry(design, airfoil_dir=AIRFOILS_DIR)
        meshes = build_wing_meshes(geom, verify=True)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"STL build failed: {exc}") from exc

    parts_out: dict[str, dict[str, Any]] = {}
    for name, mesh in meshes.items():
        rep = check_mesh_watertight(mesh)
        parts_out[name] = {
            "stl": _format_ascii_stl_region(mesh),
            "triangles": rep.n_triangles,
            "open_edges": rep.open_edges,
            "volume_cm3": round(rep.signed_volume * 1e6, 2),
            "watertight": rep.watertight,
            "bbox_min": list(rep.bbox_min),
            "bbox_max": list(rep.bbox_max),
        }

    return {
        "design_hash": design.content_hash(),
        "elapsed_ms": round((time.perf_counter() - t0) * 1e3, 1),
        "domain_box": study.cfd.domain_box.to_dict(),
        "rules_box": geom.rules_box.to_dict(),
        "ground_mode": study.cfd.ground_mode,
        "parts": parts_out,
    }


@router.post("/design/build-case")
def build_rapidfoam_case_endpoint(req: ExportCaseRequest) -> dict[str, Any]:
    """Export watertight STLs and generate a ready-to-run RapidFOAM case under ``runs/``."""
    study, design, constraints = _build_design_from_request(req)
    geom = build_wing_geometry(design, airfoil_dir=AIRFOILS_DIR)
    vres = validate_wing_geometry(geom, constraints)
    if not vres.valid:
        raise HTTPException(status_code=400, detail=f"Validation failed: {vres.summary}")

    safe_name = "".join(c if (c.isalnum() or c in "-_") else "_" for c in req.out_name).strip("_") or "studio_design"
    out_dir = RUNS_DIR / safe_name
    stl_paths, reports = export_wing_stls(geom, out_dir / "stl", verify=True)

    comb_path = None
    if req.combined_stl:
        cp, _ = export_combined_stl(geom, out_dir / f"{safe_name}_combined.stl", verify=True)
        comb_path = str(cp)

    case_dir = None
    if req.build_case:
        cdir = generate_case(
            design,
            study.cfd,
            stl_paths,
            out_dir / "case",
            project_dir=out_dir,
            fidelity=req.fidelity,
            reconstruct=req.reconstruct,
            case_name=safe_name,
        )
        case_dir = str(cdir) if cdir else None

    return {
        "ok": True,
        "out_dir": str(out_dir),
        "case_dir": case_dir,
        "combined_stl": comb_path,
        "parts": {k: {"path": str(v), "triangles": reports[k].n_triangles} for k, v in stl_paths.items()},
    }


@router.post("/design/download-zip")
def download_design_zip(req: DesignPreviewRequest) -> Response:
    """Download a manufacturing/scrutineering .zip (watertight STLs, design.json, optional .step)."""
    study, design, constraints = _build_design_from_request(req)
    geom = build_wing_geometry(design, airfoil_dir=AIRFOILS_DIR)
    vres = validate_wing_geometry(geom, constraints)
    meshes = build_wing_meshes(geom, verify=True)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for part_name, mesh in meshes.items():
            zf.writestr(f"stl/{part_name}.stl", _format_ascii_stl_region(mesh))
        zf.writestr(
            "design.json",
            json.dumps(
                {
                    "design_hash": design.content_hash(),
                    "valid": vres.valid,
                    "metrics": vres.metrics,
                    "violations": [v.message for v in vres.violations],
                    "design": design.to_dict(),
                },
                indent=2,
            ),
        )
        if build123d_available():
            with tempfile.TemporaryDirectory() as td:
                sp = export_wing_step(geom, Path(td) / f"{design.name}.step")
                zf.writestr(f"{design.name}.step", sp.read_bytes())

    fname = f"{design.name}_{design.content_hash()[:8]}.zip"
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )
