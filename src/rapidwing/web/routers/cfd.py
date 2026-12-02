"""CFD Setup API: live RapidFOAM mesh/layer plan preview, single-case launch, and Richardson grid study."""

from __future__ import annotations

import os
import re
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
from rapidwing.geometry.wing import build_wing_geometry
from rapidwing.web.routers.designer import DesignPreviewRequest, _build_design_from_request
from rapidwing.web.state import AIRFOILS_DIR, RUNS_DIR, studio_state

router = APIRouter(prefix="/api/cfd", tags=["cfd"])


def _safe_name(raw: str, fallback: str) -> str:
    cleaned = "".join(c if (c.isalnum() or c in "-_") else "_" for c in (raw or "")).strip("_")
    return cleaned or fallback


def _upload_tree(ssh: Any, local_dir: Path, remote_dir: str) -> None:
    """Recursively upload a generated OpenFOAM case directory via RapidFOAM's SSHClient."""
    ssh.ensure_remote_dir(remote_dir)
    for root, dirs, files in os.walk(local_dir):
        rel = Path(root).relative_to(local_dir)
        cur_remote = remote_dir if str(rel) == "." else f"{remote_dir}/{rel.as_posix()}"
        if str(rel) != ".":
            ssh.ensure_remote_dir(cur_remote)
        for d in dirs:
            ssh.ensure_remote_dir(f"{cur_remote}/{d}")
        for fname in files:
            lp = Path(root) / fname
            ssh.upload_file(lp, f"{cur_remote}/{fname}")


def _submit_remote_case(ssh: Any, remote_case_dir: str) -> str:
    """Make run.sh executable and submit via sbatch, returning the SLURM job ID."""
    cmd = f"cd {remote_case_dir!r} && chmod +x run.sh Allrun.parallel 2>/dev/null || true; sbatch run.sh"
    out, err, rc = ssh.exec_command(cmd, timeout=30)
    if rc != 0:
        raise HTTPException(status_code=500, detail=f"sbatch failed in {remote_case_dir}: {err or out}")
    m = re.search(r"Submitted batch job\s+(\d+)", out)
    return m.group(1) if m else out.strip()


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
    geom = build_wing_geometry(design, airfoil_dir=AIRFOILS_DIR)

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
    """Generate a single RapidFOAM case locally and optionally upload & submit via SLURM."""
    study, design, constraints = _build_design_from_request(req)
    geom = build_wing_geometry(design, airfoil_dir=AIRFOILS_DIR)
    vres = validate_wing_geometry(geom, constraints)
    if not vres.valid:
        raise HTTPException(status_code=400, detail=f"Geometry validation failed: {vres.summary}")

    safe = _safe_name(req.out_name, f"{study.study_name}_single")
    out_dir = RUNS_DIR / safe
    stl_paths, _reports = export_wing_stls(geom, out_dir / "stl", verify=True)

    reconstruct = study.cfd.solver.get("reconstruct", "latest")
    case_dir = generate_case(
        design,
        study.cfd,
        stl_paths,
        out_dir / "case",
        project_dir=out_dir,
        fidelity=req.fidelity or study.cfd.explore_fidelity,
        reconstruct=reconstruct,
        case_name=safe,
    )
    if case_dir is None:
        raise HTTPException(status_code=500, detail="RapidFOAM did not generate a case directory")

    result: dict[str, Any] = {
        "ok": True,
        "case_name": safe,
        "case_dir": str(case_dir),
        "fidelity": req.fidelity or study.cfd.explore_fidelity,
        "submitted": False,
        "job_id": None,
        "remote_case_dir": None,
    }

    if req.submit_hpc:
        if not studio_state.ssh_connected:
            raise HTTPException(status_code=400, detail="Connect to Cluster SSH first to submit on HPC")
        ssh = studio_state.get_ssh_client()
        root = studio_state.remote_rapidwing_root.rstrip("/")
        remote_case = f"{root}/runs/{safe}/case"
        _upload_tree(ssh, case_dir, remote_case)
        job_id = _submit_remote_case(ssh, remote_case)
        result["submitted"] = True
        result["job_id"] = job_id
        result["remote_case_dir"] = remote_case

    return result


@router.post("/grid-study")
def cfd_grid_study(req: GridStudyRequest) -> dict[str, Any]:
    """Generate a 3-mesh Richardson grid-independence study (and optionally submit all 3 to HPC)."""
    study, design, constraints = _build_design_from_request(req)
    geom = build_wing_geometry(design, airfoil_dir=AIRFOILS_DIR)
    vres = validate_wing_geometry(geom, constraints)
    if not vres.valid:
        raise HTTPException(status_code=400, detail=f"Geometry validation failed: {vres.summary}")

    levels = tuple(sorted(set(int(v) for v in req.levels if int(v) >= 5)))
    if len(levels) < 2:
        raise HTTPException(
            status_code=400, detail="Provide at least 2 ascending cells/length levels (e.g. 20, 30, 45)"
        )

    safe = _safe_name(req.out_name, f"{study.study_name}_grid")
    out_root = RUNS_DIR / safe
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

    if req.submit_hpc:
        if not studio_state.ssh_connected:
            raise HTTPException(status_code=400, detail="Connect to Cluster SSH first to submit Grid Study on HPC")
        ssh = studio_state.get_ssh_client()
        root = studio_state.remote_rapidwing_root.rstrip("/")
        for item in cases:
            remote_case = f"{root}/runs/{safe}/{item['case_name']}"
            _upload_tree(ssh, Path(item["case_dir"]), remote_case)
            item["job_id"] = _submit_remote_case(ssh, remote_case)
            item["remote_case_dir"] = remote_case
            item["submitted"] = True

    return {
        "ok": True,
        "study_dir": str(out_root),
        "base_preset": req.base_preset,
        "levels": list(levels),
        "co_refine_surface": req.co_refine_surface,
        "cases": cases,
    }
