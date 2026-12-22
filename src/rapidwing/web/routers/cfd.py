"""CFD Setup API: live RapidFOAM mesh/layer plan preview, single-case launch, and Richardson grid study."""

from __future__ import annotations

import json
import shlex
import tempfile
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import Field

from rapidwing.cad.stl_builder import export_wing_stls
from rapidwing.cfd.rapidfoam_adapter import (
    generate_case,
    generate_grid_study_cases,
    preview_rapidfoam_plan,
)
from rapidwing.geometry.constraints import validate_wing_geometry
from rapidwing.schema import StudyConfig, WingDesign
from rapidwing.web.routers.designer import (
    DesignPreviewRequest,
    _build_design_from_request,
    _build_geometry_or_400,
    design_options,
    resolve_study_path,
)
from rapidwing.web.routers.runs import remote_env
from rapidwing.web.state import RUNS_DIR, studio_state

router = APIRouter(prefix="/api/cfd", tags=["cfd"])


def _safe_name(raw: str, fallback: str) -> str:
    cleaned = "".join(c if (c.isalnum() or c in "-_") else "_" for c in (raw or "")).strip("_")
    return cleaned or fallback


def _launch_on_cluster(
    req: DesignPreviewRequest, study: StudyConfig, design: WingDesign, name: str, **spec: Any
) -> list[dict[str, Any]]:
    """Generate and submit the case(s) on the cluster, below the member's ``runs/<name>``."""
    if not studio_state.ssh_connected:
        raise HTTPException(status_code=400, detail="Connect to Cluster SSH first to submit on HPC")
    ssh = studio_state.get_ssh_client()
    out_dir = f"{studio_state.remote_workspace}/runs/{name}"
    raw_study = req.study_config or json.loads(resolve_study_path(req.study_file).read_text(encoding="utf-8"))
    spec.update(
        name=name, out_dir=out_dir, study=raw_study, design=design_options(req), design_hash=design.content_hash()
    )
    prefix = remote_env(ssh)
    ssh.upload_text(json.dumps(spec, indent=2), f"{out_dir}/launch.json")
    try:
        rc, out, err = ssh.run_command(
            f"{prefix} && python -m rapidwing.cfd.launch {shlex.quote(out_dir + '/launch.json')}", timeout=180.0
        )
    except TimeoutError as exc:
        raise HTTPException(
            status_code=504, detail="The cluster did not answer in time. Check the queue before trying again."
        ) from exc
    if rc != 0:
        raise HTTPException(status_code=502, detail=f"Cluster launch of {name} failed: {(err or out).strip()[-800:]}")
    return json.loads(out.strip().splitlines()[-1])


class PlanPreviewRequest(DesignPreviewRequest):
    fidelity: str | None = None


class SingleCaseRunRequest(DesignPreviewRequest):
    out_name: str = "studio_case"
    fidelity: str | None = None
    submit_hpc: bool = False


class GridStudyRequest(DesignPreviewRequest):
    out_name: str = "grid_study"
    base_preset: str = "standard"
    levels: list[int] = Field(default_factory=lambda: [20, 30, 45])
    co_refine_surface: bool = False
    submit_hpc: bool = False


@router.post("/plan-preview")
def cfd_plan_preview(req: PlanPreviewRequest) -> dict[str, Any]:
    """Run RapidFOAM's in-memory mesh/layer/solver planner (<100 ms) for the live wing."""
    t0 = time.perf_counter()
    study, design, _constraints = _build_design_from_request(req)
    geom = _build_geometry_or_400(design)

    with tempfile.TemporaryDirectory(prefix="rw_plan_") as td:
        stl_paths, _reports = export_wing_stls(geom, Path(td), verify=False)
        try:
            plan = preview_rapidfoam_plan(
                design,
                study.cfd,
                stl_paths,
                fidelity=req.fidelity,
                reconstruct=study.cfd.solver.get("reconstruct"),
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"RapidFOAM plan preview failed: {exc}") from exc

    plan["elapsed_ms"] = round((time.perf_counter() - t0) * 1e3, 1)
    plan["design_hash"] = design.content_hash()
    plan["wing_type"] = design.wing_type
    plan["rules_box"] = design.rules_box.to_dict()
    return plan


@router.post("/run-single")
def cfd_run_single(req: SingleCaseRunRequest) -> dict[str, Any]:
    """Generate a single RapidFOAM case here, or generate and submit it on the cluster."""
    study, design, constraints = _build_design_from_request(req)
    geom = _build_geometry_or_400(design)
    vres = validate_wing_geometry(geom, constraints)
    if not vres.valid:
        raise HTTPException(status_code=400, detail=f"Geometry validation failed: {vres.summary}")

    safe = _safe_name(req.out_name, f"{study.study_name}_single")
    fidelity = req.fidelity or study.cfd.explore_fidelity
    if req.submit_hpc:
        cases = _launch_on_cluster(req, study, design, safe, kind="single", fidelity=fidelity)
        return {"ok": True, "fidelity": fidelity, **cases[0]}

    out_dir = RUNS_DIR / safe
    stl_paths, _reports = export_wing_stls(geom, out_dir / "stl", verify=True)

    reconstruct = study.cfd.solver.get("reconstruct", "latest")
    case_dir = generate_case(
        design,
        study.cfd,
        stl_paths,
        out_dir / "case",
        project_dir=out_dir,
        fidelity=fidelity,
        reconstruct=reconstruct,
        case_name=safe,
    )
    if case_dir is None:
        raise HTTPException(status_code=500, detail="RapidFOAM did not generate a case directory")

    return {
        "ok": True,
        "case_name": safe,
        "case_dir": str(case_dir),
        "fidelity": fidelity,
        "submitted": False,
        "job_id": None,
        "remote_case_dir": None,
    }



@router.post("/grid-study")
def cfd_grid_study(req: GridStudyRequest) -> dict[str, Any]:
    """Generate a 3-mesh Richardson grid-independence study here, or generate and submit it on the cluster."""
    study, design, constraints = _build_design_from_request(req)
    geom = _build_geometry_or_400(design)
    vres = validate_wing_geometry(geom, constraints)
    if not vres.valid:
        raise HTTPException(status_code=400, detail=f"Geometry validation failed: {vres.summary}")

    levels = tuple(sorted(set(int(v) for v in req.levels if int(v) >= 5)))
    if len(levels) < 2:
        raise HTTPException(
            status_code=400, detail="Provide at least 2 ascending cells/length levels (e.g. 20, 30, 45)"
        )

    safe = _safe_name(req.out_name, f"{study.study_name}_grid")
    if req.submit_hpc:
        cases = _launch_on_cluster(
            req, study, design, safe, kind="grid", base_preset=req.base_preset, levels=list(levels),
            co_refine_surface=req.co_refine_surface,
        )
        study_dir = f"{studio_state.remote_workspace}/runs/{safe}"
    else:
        out_root = RUNS_DIR / safe
        study_dir = str(out_root)
        stl_paths, _reports = export_wing_stls(geom, out_root / "stl", verify=True)
        try:
            cases = generate_grid_study_cases(
                design,
                study.cfd,
                stl_paths,
                out_root,
                base_name=safe,
                base_preset=req.base_preset,
                levels=levels,
                co_refine_surface=req.co_refine_surface,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Grid study generation failed: {exc}") from exc

    return {
        "ok": True,
        "study_dir": study_dir,
        "base_preset": req.base_preset,
        "levels": list(levels),
        "co_refine_surface": req.co_refine_surface,
        "cases": cases,
    }
