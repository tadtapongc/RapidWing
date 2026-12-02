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
from rapidwing.geometry.airfoil import build_airfoil_curve, list_airfoils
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
    study_config: dict[str, Any] | None = None
    params: dict[str, float] = Field(default_factory=dict)
    attitude: Literal["nominal", "drs_open", "braking_dive"] = "nominal"
    station_index: int = 0
    airfoil_overrides: dict[str, Any] = Field(default_factory=dict)
    drs_open_aoa_deg: float = 6.0
    dive_mm: float = 10.0
    dive_pitch_deg: float = 1.0


class AirfoilUploadRequest(BaseModel):
    name: str
    content: str


class ExportCaseRequest(DesignPreviewRequest):
    out_name: str = "studio_design"
    fidelity: Literal["fast", "standard", "fine"] = "fast"
    reconstruct: Literal["none", "latest", "all"] = "none"
    build_case: bool = True
    combined_stl: bool = True


class StudyJsonRequest(BaseModel):
    raw_json: str


class StudySaveRequest(BaseModel):
    filename: str
    raw_json: str
    overwrite: bool = True


class StudySyncHpcRequest(BaseModel):
    filename: str


_PROTECTED_STUDIES = {"rear_wing_3elem.json", "front_wing_ground.json"}


def _safe_study_filename(raw: str) -> str:
    stem = Path(raw.strip()).name
    if not stem:
        raise HTTPException(status_code=400, detail="Study filename cannot be empty")
    if not stem.lower().endswith(".json"):
        stem = f"{stem}.json"
    safe = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in stem)
    if safe.startswith(".") or ".." in safe or "/" in safe or "\\" in safe:
        raise HTTPException(status_code=400, detail=f"Invalid study filename: {raw!r}")
    return safe


def _parse_and_validate_study_json(raw_json: str) -> tuple[dict[str, Any], StudyConfig]:
    try:
        parsed = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"JSON syntax error at line {exc.lineno}, col {exc.colno}: {exc.msg}",
        ) from exc
    if not isinstance(parsed, dict):
        raise HTTPException(status_code=400, detail="Study JSON root must be an object {...}")
    try:
        study = StudyConfig.from_dict(parsed)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"StudyConfig schema error: {exc}") from exc
    for idx, el in enumerate(study.elements):
        if idx > 0:
            has_gap = el.slot_gap is not None or f"{el.name}.slot_gap" in study.design_space
            has_ov = el.slot_overlap is not None or f"{el.name}.slot_overlap" in study.design_space
            if not (has_gap and has_ov):
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Downstream element {el.name!r} requires slot_gap and slot_overlap "
                        f"(set them on the element or in design_space, or use '+ Add Flap' in Wing Builder)"
                    ),
                )
    return parsed, study


def resolve_study_path(study_file: str) -> Path:
    p = Path(study_file)
    if p.is_file():
        return p
    cand = STUDIES_DIR / Path(study_file).name
    if cand.is_file():
        return cand
    raise HTTPException(status_code=404, detail=f"Study config not found: {study_file}")


def _build_design_from_request(req: DesignPreviewRequest) -> tuple[StudyConfig, WingDesign, Any]:
    if req.study_config is not None:
        try:
            study = StudyConfig.from_dict(req.study_config)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Invalid wing configuration: {exc}") from exc
    else:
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


@router.post("/studies/validate")
def validate_study_json(req: StudyJsonRequest) -> dict[str, Any]:
    """Validate raw JSON syntax, StudyConfig schema, and midpoint WingGeometry constraints."""
    parsed, study = _parse_and_validate_study_json(req.raw_json)
    formatted = json.dumps(parsed, indent=2) + "\n"
    try:
        design = study.build_design()
        geom = build_wing_geometry(design, airfoil_dir=AIRFOILS_DIR)
        vres = validate_wing_geometry(geom, study.constraints)
        return {
            "schema_valid": True,
            "geometry_valid": vres.valid,
            "study_name": study.study_name,
            "wing_type": study.wing_type,
            "n_elements": len(study.elements),
            "n_design_vars": len(study.design_space),
            "metrics": {k: round(float(v), 3) for k, v in vres.metrics.items()},
            "violations": [
                {"code": v.code, "message": v.message} for v in vres.violations
            ],
            "formatted_json": formatted,
        }
    except Exception as exc:
        return {
            "schema_valid": True,
            "geometry_valid": False,
            "study_name": study.study_name,
            "wing_type": study.wing_type,
            "n_elements": len(study.elements),
            "n_design_vars": len(study.design_space),
            "metrics": {},
            "violations": [{"code": "geometry_error", "message": str(exc)}],
            "formatted_json": formatted,
        }


@router.post("/studies/save")
def save_study_json(req: StudySaveRequest) -> dict[str, Any]:
    """Validate and save a study JSON into ``studies/<filename>``."""
    fname = _safe_study_filename(req.filename)
    parsed, study = _parse_and_validate_study_json(req.raw_json)
    STUDIES_DIR.mkdir(parents=True, exist_ok=True)
    target = STUDIES_DIR / fname
    if target.exists() and not req.overwrite:
        raise HTTPException(status_code=409, detail=f"Study {fname!r} already exists")
    formatted = json.dumps(parsed, indent=2) + "\n"
    target.write_text(formatted, encoding="utf-8")
    return {
        "ok": True,
        "file": fname,
        "path": str(target),
        "study_name": study.study_name,
        "wing_type": study.wing_type,
        "formatted_json": formatted,
    }


@router.delete("/studies/{filename}")
def delete_study_json(filename: str) -> dict[str, Any]:
    """Delete a custom study JSON from ``studies/`` (built-in presets are protected)."""
    fname = _safe_study_filename(filename)
    if fname in _PROTECTED_STUDIES:
        raise HTTPException(status_code=400, detail=f"Built-in preset {fname!r} cannot be deleted")
    target = STUDIES_DIR / fname
    if not target.is_file():
        raise HTTPException(status_code=404, detail=f"Study not found: {fname}")
    target.unlink()
    return {"ok": True, "deleted": fname}


@router.post("/studies/sync-hpc")
def sync_study_to_hpc(req: StudySyncHpcRequest) -> dict[str, Any]:
    """Upload a local ``studies/<filename>`` directly to the connected HPC cluster."""
    from rapidwing.web.state import studio_state

    if not studio_state.ssh_connected:
        raise HTTPException(status_code=400, detail="Connect to Cluster SSH before syncing study JSON")
    fname = _safe_study_filename(req.filename)
    local_path = STUDIES_DIR / fname
    if not local_path.is_file():
        raise HTTPException(status_code=404, detail=f"Local study not found: {fname}")

    ssh = studio_state.get_ssh_client()
    root = studio_state.remote_rapidwing_root.rstrip("/")
    remote_studies = f"{root}/studies"
    remote_path = f"{remote_studies}/{fname}"
    ssh.ensure_remote_dir(remote_studies)
    ssh.upload_file(local_path, remote_path)
    return {"ok": True, "local": str(local_path), "remote": remote_path}


@router.post("/airfoils/upload")
def upload_airfoil_dat(req: AirfoilUploadRequest) -> dict[str, Any]:
    """Validate and save a custom Selig/Lednicer .dat airfoil into ``airfoils/``."""
    stem = Path(req.name.strip()).stem
    safe = "".join(c if (c.isalnum() or c in "-_") else "_" for c in stem).strip("_").lower()
    if not safe:
        raise HTTPException(status_code=400, detail="Airfoil name cannot be empty")
    text = req.content.strip() + "\n"
    if len(text) < 20:
        raise HTTPException(status_code=400, detail="Airfoil .dat content is too short")

    AIRFOILS_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        tmp_path = Path(td) / f"{safe}.dat"
        tmp_path.write_text(text, encoding="utf-8")
        try:
            curve = build_airfoil_curve(AirfoilSpec(name=str(tmp_path)), chord=0.25, airfoil_dir=Path(td))
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Invalid airfoil .dat format: {exc}") from exc

    target = AIRFOILS_DIR / f"{safe}.dat"
    target.write_text(text, encoding="utf-8")
    return {
        "ok": True,
        "name": safe,
        "path": str(target),
        "max_thickness_pct": round(curve.max_thickness_rel * 100.0, 2),
        "airfoils": list_airfoils(AIRFOILS_DIR),
    }


def _preview_domain_box(study: StudyConfig, geom: Any) -> dict[str, list[float]]:
    if study.cfd.domain_box is not None:
        return study.cfd.domain_box.to_dict()
    rb = geom.rules_box
    ex = max(rb.max[0] - rb.min[0], 0.2)
    ey = max(rb.max[1] - rb.min[1], 0.2)
    ez = max(rb.max[2] - rb.min[2], 0.2)
    is_ground = study.cfd.ground_mode == "moving" or study.wing_type == "front"
    y_min = 0.0 if is_ground else round(rb.min[1] - 3.0 * ey, 3)
    return {
        "min": [0.0, y_min, round(rb.min[2] - 6.0 * ez, 3)],
        "max": [round(rb.max[0] + 3.0 * ex, 3), round(rb.max[1] + 3.0 * ey, 3), round(rb.max[2] + 3.0 * ez, 3)],
    }


@router.post("/design/preview")
def preview_design(req: DesignPreviewRequest) -> dict[str, Any]:
    """Build WingGeometry + run <15 ms rules gate and return 2D contours, gaps, and box data."""
    t0 = time.perf_counter()
    try:
        study, design, constraints = _build_design_from_request(req)
    except HTTPException as exc:
        rb = (req.study_config or {}).get("rules_box") if req.study_config else None
        return {
            "valid": False,
            "elapsed_ms": round((time.perf_counter() - t0) * 1e3, 2),
            "design_hash": "invalid0",
            "wing_type": (req.study_config or {}).get("wing_type", "rear"),
            "attitude": req.attitude,
            "rules_box": rb,
            "keepout_boxes": [],
            "constraints": {},
            "error": str(exc.detail),
            "violations": [{"code": "config_error", "message": str(exc.detail), "margin": 1.0}],
            "metrics": {},
            "elements": [],
        }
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
            "constraints": constraints.to_dict(),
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
        overlap_seg = None
        if idx > 0 and el.slot_gap_actual_m is not None:
            up_te = np.asarray(st.elements[idx - 1].te_zy, dtype=float)
            dists = np.linalg.norm(el.contour_zy - up_te[None, :], axis=1)
            j = int(np.argmin(dists))
            slot_arrow = {
                "from_zy": [float(up_te[0]), float(up_te[1])],
                "to_zy": [float(el.contour_zy[j, 0]), float(el.contour_zy[j, 1])],
                "gap_mm": round(float(el.slot_gap_actual_m * 1e3), 2),
            }
            if el.slot_overlap_m is not None:
                overlap_seg = {
                    "up_te_z": float(up_te[0]),
                    "le_z": float(el.le_zy[0]),
                    "y_ref": float(min(up_te[1], el.le_zy[1]) - 0.014),
                    "overlap_mm": round(float(el.slot_overlap_m * 1e3), 2),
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
                "overlap_seg": overlap_seg,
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
        "half_span": design.half_span,
        "attitude": req.attitude,
        "station_count": len(geom.stations),
        "station_xs": [round(s.x, 4) for s in geom.stations],
        "station_index": st_idx,
        "rules_box": geom.rules_box.to_dict(),
        "keepout_boxes": [b.to_dict() for b in geom.keepout_boxes],
        "constraints": constraints.to_dict(),
        "domain_box": _preview_domain_box(study, geom),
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
        "domain_box": _preview_domain_box(study, geom),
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
