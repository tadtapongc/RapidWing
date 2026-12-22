"""Study, Sweep, Detached HPC Launcher, Pareto/Sweep Explorer, Feasibility Check, and Compare router."""

from __future__ import annotations

import json
import math
import re
import shlex
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from scipy.stats.qmc import Sobol

from rapidwing.cad.stl_builder import export_wing_stls
from rapidwing.cfd.evaluator import convergence_summary, evaluate_trial
from rapidwing.cfd.rapidfoam_adapter import generate_case
from rapidwing.cfd.runner import LocalRunner, active_slurm_jobs, sweep_trial_state
from rapidwing.geometry.constraints import validate_wing_geometry
from rapidwing.geometry.wing import build_wing_geometry
from rapidwing.optimize.container import ContainerEnv
from rapidwing.optimize.driver import DesignSpaceCodec, OptimizationDriver, describe_sampler
from rapidwing.optimize.objectives import (
    compute_hypervolume_2d,
    fidelity_rank_correlation,
    lap_time_score,
    pareto_front,
)
from rapidwing.optimize.report import generate_study_report
from rapidwing.optimize.store import StudyStore, TrialRecord
from rapidwing.schema import StudyConfig
from rapidwing.web.remote_code import ensure_remote_code, python_path
from rapidwing.web.routers.designer import resolve_study_path
from rapidwing.web.state import AIRFOILS_DIR, RUNS_DIR, BackgroundJob, studio_state

router = APIRouter(prefix="/api/runs", tags=["runs"])


class FeasibilityCheckRequest(BaseModel):
    study_file: str = "rear_wing_3elem.json"
    design_space: dict[str, list[float]] = Field(default_factory=dict)
    n_samples: int = 128


class StartSweepRequest(BaseModel):
    study_file: str = "rear_wing_3elem.json"
    out_name: str = "studio_sweep"
    param: str = "flap2.aoa_deg"
    values: list[float] = Field(default_factory=lambda: [44.0, 50.0, 56.0, 62.0, 68.0])
    base_params: dict[str, float] = Field(default_factory=dict)
    fidelity: Literal["fast", "standard", "fine"] = "fast"
    target: Literal["remote_hpc", "local_only", "local_run"] = "remote_hpc"


class StartOptimizeRequest(BaseModel):
    study_file: str = "rear_wing_3elem.json"
    out_name: str = "studio_opt"
    design_space: dict[str, list[float]] = Field(default_factory=dict)
    n_trials: int = 48
    warmup_sobol_trials: int = 16
    max_concurrent: int = 4
    # "auto" = the best one available where the optimizer runs: BoTorch (natively or in the
    # Apptainer image), then Optuna TPE, then SciPy. See /sampler-check.
    sampler: Literal["auto", "qlognehvi", "optuna", "scipy"] = "auto"
    mode: Literal["remote_detached", "local_run"] = "remote_detached"
    verify: bool = True
    multipoint: bool = True


class CompareRequest(BaseModel):
    study_file: str = "rear_wing_3elem.json"
    candidates: list[dict[str, Any]] = Field(default_factory=list)


class PullRemoteRunRequest(BaseModel):
    name: str
    kind: Literal["study", "sweep"] = "study"


class BookmarkCreateRequest(BaseModel):
    label: str
    study_file: str = "rear_wing_3elem.json"
    study_config: dict[str, Any] | None = None
    params: dict[str, float] = Field(default_factory=dict)
    downforce_N: float | None = None
    drag_N: float | None = None
    cop_z: float | None = None
    parts: dict[str, Any] = Field(default_factory=dict)
    notes: str = ""


def _safe_name(raw: str, fallback: str) -> str:
    cleaned = "".join(c if (c.isalnum() or c in "-_") else "_" for c in raw).strip("_")
    return cleaned or fallback


@router.post("/feasibility-check")
def check_design_space_feasibility(req: FeasibilityCheckRequest) -> dict[str, Any]:
    """Sample N Sobol points across proposed design_space bounds (<1 s) and report valid %."""
    study = StudyConfig.from_json(resolve_study_path(req.study_file))
    ds = dict(study.design_space)
    for k, bounds in req.design_space.items():
        if len(bounds) == 2 and float(bounds[1]) > float(bounds[0]):
            ds[k] = (float(bounds[0]), float(bounds[1]))

    try:
        study.check_param_names(ds)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    codec = DesignSpaceCodec(ds)
    n = max(16, min(req.n_samples, 256))
    m_pow = int(math.ceil(math.log2(n)))
    pts = Sobol(d=codec.dim, scramble=True, seed=42).random_base2(m=m_pow)[:n]

    valid_count = 0
    reason_counts: dict[str, int] = {}
    for u in pts:
        params = codec.decode(u)
        try:
            design = study.build_design(params)
            geom = build_wing_geometry(design, airfoil_dir=AIRFOILS_DIR)
            res = validate_wing_geometry(geom, study.constraints)
            if res.valid:
                valid_count += 1
            else:
                for v in res.violations:
                    reason_counts[v.code] = reason_counts.get(v.code, 0) + 1
        except Exception:
            reason_counts["slot_infeasible"] = reason_counts.get("slot_infeasible", 0) + 1

    return {
        "n_samples": n,
        "valid_count": valid_count,
        "valid_pct": round(100.0 * valid_count / n, 1),
        "violation_breakdown": reason_counts,
    }


@router.get("/list")
def list_local_and_remote_runs() -> dict[str, Any]:
    """List local ``runs/*`` studies & sweeps (plus remote HPC runs if SSH is connected)."""
    runs: list[dict[str, Any]] = []
    if RUNS_DIR.is_dir():
        for d in sorted(RUNS_DIR.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
            if not d.is_dir():
                continue
            if (d / "study.db").is_file():
                runs.append({"name": d.name, "kind": "study", "source": "local", "path": str(d)})
            elif (d / "sweep_manifest.json").is_file() or (d / "sweep_cached_results.json").is_file():
                runs.append({"name": d.name, "kind": "sweep", "source": "local", "path": str(d)})

    remote_runs: list[dict[str, Any]] = []
    if studio_state.ssh_connected:
        try:
            from rapidwing.web.routers.cluster import list_remote_runs

            remote_runs = list_remote_runs().get("runs", [])
        except Exception:
            remote_runs = []

    return {"runs": runs + remote_runs}


def _attach_pareto_summary(name: str, kind: str, trials: list[dict[str, Any]]) -> dict[str, Any]:
    feas_recs: list[TrialRecord] = []
    for t in trials:
        if t.get("feasible") and t.get("downforce_N") is not None and t.get("drag_N") is not None:
            feas_recs.append(
                TrialRecord(
                    trial_id=int(t["trial_id"]),
                    study_name=name,
                    stage=str(t.get("stage", "explore")),
                    fidelity=str(t.get("fidelity", "fast")),
                    state="COMPLETE",
                    sampler=str(t.get("sampler", "")),
                    params=dict(t.get("params") or {}),
                    design_hash=str(t.get("design_hash", t["trial_id"])),
                    provenance_hash=str(t["trial_id"]),
                    feasible=True,
                    downforce_N=float(t["downforce_N"]),
                    drag_N=float(t["drag_N"]),
                    ld_ratio=float(t["downforce_N"]) / max(float(t["drag_N"]), 1e-6),
                    cop_z=t.get("cop_z"),
                )
            )
    exp_recs = [r for r in feas_recs if r.stage == "explore"]
    ver_recs = [r for r in feas_recs if r.stage == "verify"]
    front = pareto_front(exp_recs)
    pareto_ids = [r.trial_id for r in front]
    corr = fidelity_rank_correlation(exp_recs, ver_recs)

    hv_trace: list[dict[str, Any]] = []
    if exp_recs:
        ref_df = min(float(r.downforce_N) for r in exp_recs) * 0.8  # type: ignore[arg-type]
        ref_dr = max(float(r.drag_N) for r in exp_recs) * 1.2       # type: ignore[arg-type]
        dfs_seen: list[float] = []
        drs_seen: list[float] = []
        for idx, r in enumerate(exp_recs, start=1):
            dfs_seen.append(float(r.downforce_N))  # type: ignore[arg-type]
            drs_seen.append(float(r.drag_N))       # type: ignore[arg-type]
            hv = compute_hypervolume_2d(dfs_seen, drs_seen, ref_downforce=ref_df, ref_drag=ref_dr)
            hv_trace.append({"step": idx, "trial_id": r.trial_id, "hv": round(hv, 2)})

    return {
        "name": name,
        "kind": kind,
        "trials": trials,
        "pareto_ids": pareto_ids,
        "fidelity_correlation": corr,
        "hv_trace": hv_trace,
    }


def _evaluate_local_sweep(run_dir: Path) -> dict[str, Any]:
    cached_file = run_dir / "sweep_cached_results.json"
    manifest_file = run_dir / "sweep_manifest.json"
    if not manifest_file.is_file() and cached_file.is_file():
        cached = json.loads(cached_file.read_text(encoding="utf-8"))
        return _attach_pareto_summary(run_dir.name, "sweep", cached.get("trials", []))

    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    # If this sweep was pulled from HPC without local OpenFOAM case folders, use cached results
    has_any_local_case = any(
        row.get("case_dir") and Path(row["case_dir"]).is_dir() for row in manifest
    )
    if not has_any_local_case and cached_file.is_file():
        cached = json.loads(cached_file.read_text(encoding="utf-8"))
        return _attach_pareto_summary(run_dir.name, "sweep", cached.get("trials", []))

    trials: list[dict[str, Any]] = []
    active_jobs = active_slurm_jobs()
    for idx, row in enumerate(manifest):
        cdir = row.get("case_dir")
        param_name = row.get("param", "value")
        val = row.get("value")
        params = {param_name: float(val)} if val is not None else {}
        if cdir and Path(cdir).is_dir():
            ev = evaluate_trial(cdir)
            d = ev.to_dict()
            state = sweep_trial_state(
                feasible=ev.feasible, status=ev.status, job_id=row.get("job_id"), active_jobs=active_jobs
            )
            d.update(
                {
                    "trial_id": idx + 1,
                    "name": row.get("name", f"pt{idx:02d}"),
                    "stage": "explore",
                    "state": state,
                    "params": params,
                    "sweep_param": param_name,
                    "sweep_value": val,
                    "layers": (ev.raw_summary.get("mesh") or {}).get("layers", {}),
                }
            )
            trials.append(d)
        else:
            trials.append(
                {
                    "trial_id": idx + 1,
                    "name": row.get("name", f"pt{idx:02d}"),
                    "stage": "explore",
                    "state": "GEO_INFEASIBLE",
                    "feasible": False,
                    "infeasible_reason": str(row.get("error") or row.get("violations") or "invalid"),
                    "params": params,
                    "sweep_param": param_name,
                    "sweep_value": val,
                }
            )
    return _attach_pareto_summary(run_dir.name, "sweep", trials)


def _load_local_study(run_dir: Path) -> dict[str, Any]:
    with StudyStore(run_dir / "study.db") as store:
        row = store._conn.execute("SELECT study_name FROM studies LIMIT 1").fetchone()
        sname = str(row[0]) if row else run_dir.name
        recs = store.list_trials(sname)

    trials: list[dict[str, Any]] = []
    for t in recs:
        trials.append(
            {
                "trial_id": t.trial_id,
                "name": f"trial_{t.trial_id:04d}",
                "stage": t.stage,
                "fidelity": t.fidelity,
                "state": t.state,
                "sampler": t.sampler,
                "feasible": t.feasible,
                "infeasible_reason": t.infeasible_reason,
                "downforce_N": t.downforce_N,
                "drag_N": t.drag_N,
                "ld_ratio": t.ld_ratio,
                "cl_a": t.cl_a,
                "cd_a": t.cd_a,
                "cm": t.cm,
                "cop_z": t.cop_z,
                "downforce_sem_N": t.downforce_sem_N,
                "drag_sem_N": t.drag_sem_N,
                "downforce_drift_pct": t.downforce_drift_pct,
                "downforce_std_pct": t.downforce_std_pct,
                "cell_count": t.cell_count,
                "yplus_mean": t.yplus_mean,
                "yplus_max": t.yplus_max,
                "parts": t.parts,
                "params": t.params,
                "design_hash": t.design_hash,
                "case_dir": t.case_dir,
            }
        )
    return _attach_pareto_summary(sname, "study", trials)


def _check_run_name(name: str) -> str:
    """Return ``name`` if it is a plain folder name, else HTTP 400 (it becomes part of a path)."""
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", name):
        raise HTTPException(status_code=400, detail=f"Invalid run name: {name!r}")
    return name


def _synced_code(ssh: Any) -> str:
    """Cluster folder with this computer's current code, synced first if anything changed."""
    try:
        return ensure_remote_code(ssh, studio_state.remote_workspace)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Could not sync the code to the cluster: {exc}") from exc


def remote_env(ssh: Any) -> str:
    """Shell prefix that puts the cluster's Python environment and this computer's code to use."""
    code = _synced_code(ssh)
    root = studio_state.remote_rapidwing_root.rstrip("/")
    return (
        f"cd {shlex.quote(root)} && source .venv/bin/activate && "
        f"export PYTHONPATH={shlex.quote(python_path(code))}"
    )


def _remote_python(ssh: Any) -> str:
    """Start of a Python script that runs on the cluster; the caller ends it with ``PY``."""
    return f"{remote_env(ssh)} && python - <<'PY'\n"


def _launch_detached(ssh: Any, cli_args: list[str], log_path: str, exit_file: str = "") -> str:
    """Start the RapidWing CLI on the cluster so that it outlives this connection; return its PID.

    With ``exit_file``, the exit code is written there when it ends.
    """
    code = _synced_code(ssh)
    root = studio_state.remote_rapidwing_root.rstrip("/")
    # Use a clean heredoc + Python Popen(start_new_session=True, close_fds=True) so:
    #   1) No shell quoting pitfalls
    #   2) Works via `python -m rapidwing.cli` even if `.venv/bin/rapidwing` is absent
    #   3) SSH channel closes immediately after printing PID (no nohup FD hang)
    launch_cmd = (
        f"python3 - <<'PY'\n"
        "import os, subprocess, sys\n"
        "from pathlib import Path\n"
        f"root = Path(os.path.expanduser({root!r}))\n"
        f"log_path = Path(os.path.expanduser({log_path!r}))\n"
        "log_path.parent.mkdir(parents=True, exist_ok=True)\n"
        "py = next((str(p) for p in (root / '.venv/bin/python', root / '.venv/bin/python3') if p.is_file()), sys.executable)\n"  # noqa: E501 (verbatim remote script)
        "env = os.environ.copy()\n"
        "env['PATH'] = str(root / '.venv/bin') + ':' + env.get('PATH', '')\n"
        f"env['PYTHONPATH'] = {python_path(code)!r}\n"
        f"argv = [py, '-m', 'rapidwing.cli', *{cli_args!r}]\n"
        f"exit_file = {exit_file!r}\n"
        "if exit_file:\n"
        "    if os.path.exists(exit_file): os.remove(exit_file)\n"
        "    env['RW_EXIT_FILE'] = exit_file\n"
        "    argv = ['sh', '-c', '\"$@\"; echo $? > \"$RW_EXIT_FILE\"', 'sh', *argv]\n"
        "with open(log_path, 'ab') as logf:\n"
        "    p = subprocess.Popen(argv, cwd=str(root), env=env, "
        "stdin=subprocess.DEVNULL, stdout=logf, stderr=subprocess.STDOUT, "
        "close_fds=True, start_new_session=True)\n"
        "print(p.pid)\n"
        "PY\n"
    )
    try:
        rc, out, err = ssh.run_command(launch_cmd, timeout=20.0)
    except Exception as exc:
        print(f"[RapidWing launch] SSH exception: {exc!r}", flush=True)
        raise HTTPException(status_code=504, detail=f"SSH launch error: {exc}") from exc
    if rc != 0:
        msg = err.strip() or out.strip() or f"exit code {rc}"
        print(f"[RapidWing launch] Remote launch failed (rc={rc}): {msg}", flush=True)
        raise HTTPException(status_code=500, detail=f"Failed to launch on the cluster (rc={rc}): {msg}")
    return out.strip().splitlines()[-1].strip() if out.strip() else "unknown"


def _load_remote_run(name: str, kind: str) -> dict[str, Any]:
    _check_run_name(name)
    if not studio_state.ssh_connected:
        raise HTTPException(status_code=400, detail="Not connected to cluster SSH")
    ssh = studio_state.get_ssh_client()
    remote_dir = f"{studio_state.remote_workspace}/runs/{name}"

    if kind == "sweep":
        cmd = (
            f"{_remote_python(ssh)}"
            "import json\n"
            "from pathlib import Path\n"
            "from rapidwing.cfd.evaluator import evaluate_trial\n"
            "from rapidwing.cfd.runner import active_slurm_jobs, sweep_trial_state\n"
            f"run_dir = Path({remote_dir!r})\n"
            "manifest = json.loads((run_dir / 'sweep_manifest.json').read_text())\n"
            "active_jobs = active_slurm_jobs()\n"
            "trials = []\n"
            "for idx, row in enumerate(manifest):\n"
            "    cdir = row.get('case_dir')\n"
            "    p_name = row.get('param', 'value')\n"
            "    val = row.get('value')\n"
            "    params = {p_name: float(val)} if val is not None else {}\n"
            "    if cdir and Path(cdir).is_dir():\n"
            "        ev = evaluate_trial(cdir)\n"
            "        d = ev.to_dict()\n"
            "        d.update({'trial_id': idx+1, 'name': row.get('name', f'pt{idx:02d}'), 'stage': 'explore',\n"
            "                  'state': sweep_trial_state(feasible=ev.feasible, status=ev.status,\n"
            "                                             job_id=row.get('job_id'), active_jobs=active_jobs),\n"
            "                  'params': params, 'sweep_param': p_name, 'sweep_value': val,\n"
            "                  'layers': (ev.raw_summary.get('mesh') or {}).get('layers', {})})\n"
            "        trials.append(d)\n"
            "print(json.dumps(trials))\n"
            "PY\n"
        )
    else:
        cmd = (
            f"{_remote_python(ssh)}"
            "import json\n"
            "from pathlib import Path\n"
            "from rapidwing.optimize.store import StudyStore\n"
            f"run_dir = Path({remote_dir!r})\n"
            "with StudyStore(run_dir / 'study.db') as store:\n"
            "    r = store._conn.execute('SELECT study_name FROM studies LIMIT 1').fetchone()\n"
            "    sname = str(r[0]) if r else run_dir.name\n"
            "    recs = store.list_trials(sname)\n"
            "out = [{\n"
            "    'trial_id': t.trial_id, 'name': f'trial_{t.trial_id:04d}', 'stage': t.stage,\n"
            "    'fidelity': t.fidelity, 'state': t.state, 'sampler': t.sampler, 'feasible': t.feasible,\n"
            "    'infeasible_reason': t.infeasible_reason, 'downforce_N': t.downforce_N, 'drag_N': t.drag_N,\n"
            "    'ld_ratio': t.ld_ratio, 'cl_a': t.cl_a, 'cd_a': t.cd_a, 'cm': t.cm, 'cop_z': t.cop_z,\n"
            "    'downforce_sem_N': t.downforce_sem_N, 'drag_sem_N': t.drag_sem_N,\n"
            "    'downforce_drift_pct': t.downforce_drift_pct, 'downforce_std_pct': t.downforce_std_pct,\n"
            "    'cell_count': t.cell_count, 'yplus_mean': t.yplus_mean, 'yplus_max': t.yplus_max,\n"
            "    'parts': t.parts, 'params': t.params, 'design_hash': t.design_hash, 'case_dir': t.case_dir,\n"
            "} for t in recs]\n"
            "print(json.dumps(out))\n"
            "PY\n"
        )

    rc, stdout, stderr = ssh.run_command(cmd, timeout=45.0)
    if rc != 0:
        raise HTTPException(status_code=500, detail=f"Remote evaluation failed: {stderr.strip()}")
    lines = [ln.strip() for ln in stdout.splitlines() if ln.strip()]
    trials = json.loads(lines[-1]) if lines else []
    return _attach_pareto_summary(name, kind, trials)


@router.get("/detail")
def get_run_detail(name: str, kind: str = "study", source: str = "local") -> dict[str, Any]:
    """Load trial telemetry, Pareto frontier, and hypervolume history for a local or remote run."""
    if source == "remote":
        return _load_remote_run(name, kind)
    run_dir = RUNS_DIR / Path(name).name
    if not run_dir.is_dir():
        raise HTTPException(status_code=404, detail=f"Run directory not found: {name}")
    if kind == "sweep" or (run_dir / "sweep_manifest.json").is_file():
        return _evaluate_local_sweep(run_dir)
    if (run_dir / "study.db").is_file():
        return _load_local_study(run_dir)
    raise HTTPException(status_code=404, detail=f"No study.db or sweep_manifest.json in {name}")


def _start_cluster_sweep(req: StartSweepRequest, study: StudyConfig, study_path: Path, name: str) -> BackgroundJob:
    """Generate and submit a sweep on the cluster; it goes on if this Studio closes."""
    if not studio_state.ssh_connected:
        raise HTTPException(status_code=400, detail="Connect to Cluster SSH first to launch on HPC")
    ssh = studio_state.get_ssh_client()
    out_dir = f"{studio_state.remote_workspace}/runs/{name}"
    study_json, log_path, exit_file = (f"{out_dir}/{f}" for f in ("study_launched.json", "sweep.log", "sweep.exit"))
    ssh.upload_text(study_path.read_text(encoding="utf-8"), study_json)
    pid = _launch_detached(ssh, [
        "sweep", study_json, "--param", req.param, "--values=" + ",".join(str(float(v)) for v in req.values),
        *(f"--set={k}={float(v)}" for k, v in req.base_params.items()),
        "--out", out_dir, "--fidelity", req.fidelity, "--run", "slurm",
    ], log_path, exit_file)

    job = studio_state.register_job(kind="remote_sweep", study_name=study.study_name, out_dir=out_dir)
    job.remote_pid, job.remote_log = pid, log_path
    job.message = f"Generating and submitting {len(req.values)} cases on the cluster (safe to close the Studio)"

    def _watch() -> None:
        deadline = time.time() + 3600.0
        while time.time() < deadline:
            try:
                rc, out, _ = ssh.run_command(f"cat {shlex.quote(exit_file)}", timeout=15.0)
                if rc == 0 and out.strip():
                    if out.strip() == "0":
                        _, manifest, _ = ssh.run_command(
                            f"cat {shlex.quote(out_dir + '/sweep_manifest.json')}", timeout=15.0
                        )
                        n_jobs = sum(1 for e in json.loads(manifest) if e.get("job_id"))
                        job.message = f"Submitted {n_jobs} of {len(req.values)} sweep points to SLURM under {out_dir}"
                        job.status = "completed"
                    else:
                        job.message = "The sweep stopped with an error. Some cases may be submitted: see the log."
                        job.status = "failed"
                    job.finished_at = time.time()
                    return
            except Exception as exc:  # a dropped connection: the sweep goes on, so ask again
                job.append_log(f"Could not read the sweep's progress: {exc}")
            time.sleep(4.0)
        job.message = f"Lost track of this sweep. It may have finished: see {log_path}"
        job.status = "stopped"

    threading.Thread(target=_watch, daemon=True).start()
    return job


@router.post("/start-sweep")
def start_sweep(req: StartSweepRequest) -> dict[str, Any]:
    """Launch a 1D parametric sweep on this computer, or generate and submit it on the cluster."""
    study_path = resolve_study_path(req.study_file)
    study = StudyConfig.from_json(study_path)
    try:
        study.check_param_names([req.param, *req.base_params])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    safe = _safe_name(req.out_name, "studio_sweep")

    if req.target == "remote_hpc":
        return {"job": _start_cluster_sweep(req, study, study_path, safe).to_dict()}

    out_dir = RUNS_DIR / safe
    job = studio_state.register_job(kind="sweep", study_name=study.study_name, out_dir=str(out_dir))

    def _worker() -> None:
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
            manifest: list[dict[str, Any]] = []

            def _record(entry: dict[str, Any]) -> None:
                # Written after every point, so a failed sweep still lists the cases it made.
                manifest.append(entry)
                (out_dir / "sweep_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

            runner = LocalRunner() if req.target == "local_run" else None
            for idx, val in enumerate(req.values):
                params = dict(req.base_params)
                params[req.param] = float(val)
                tag = f"pt{idx:02d}_{req.param.replace('.', '_')}_{val:g}".replace("-", "m")
                design = study.build_design(params, name=tag)
                entry: dict[str, Any] = {
                    "index": idx,
                    "name": tag,
                    "param": req.param,
                    "value": val,
                    "hash": design.content_hash(),
                }
                try:
                    geom = build_wing_geometry(design, airfoil_dir=AIRFOILS_DIR)
                except ValueError as exc:  # one impossible point must not end the sweep
                    _record({**entry, "valid": False, "error": str(exc)})
                    job.append_log(f"[{tag}] INVALID: {exc}")
                    continue
                vres = validate_wing_geometry(geom, study.constraints)
                entry["valid"] = vres.valid
                if not vres.valid:
                    entry["violations"] = [v.message for v in vres.violations]
                    _record(entry)
                    continue
                pt_dir = out_dir / tag
                stl_paths, _ = export_wing_stls(geom, pt_dir / "stl", verify=True)
                case_dir = pt_dir / "case"
                generate_case(
                    design,
                    study.cfd,
                    stl_paths,
                    case_dir,
                    project_dir=pt_dir,
                    fidelity=req.fidelity,
                    reconstruct="none",
                    case_name=tag,
                )
                entry["case_dir"] = str(case_dir)
                if runner is not None:
                    h = runner.submit(case_dir)
                    entry["job_id"] = h.job_id
                _record(entry)
                job.append_log(f"[{tag}] Ready at {case_dir}")
            job.status = "completed"
            job.message = f"Built {len(manifest)} local sweep points"
        except Exception as exc:
            job.status = "failed"
            job.message = str(exc)
            job.append_log(f"ERROR: {exc}")
        finally:
            job.finished_at = time.time()

    threading.Thread(target=_worker, daemon=True).start()
    return {"job": job.to_dict()}


_SAMPLERS = ("auto", "qlognehvi", "optuna", "scipy")


def _remote_sampler_check_cmd(python: str, sampler: str) -> str:
    """Shell command that prints ``describe_sampler`` as JSON on the cluster, as the CLI would see it.

    ``python`` is the prefix from :func:`_remote_python`.
    It runs in the same kind of SSH shell as the detached launch, so ``RAPIDWING_CONTAINER`` and
    ``RAPIDWING_APPTAINER`` come from the user's ``~/.bashrc`` exactly as they will for the study.
    """
    return (
        f"{python}"
        "import json\n"
        "from rapidwing.optimize.container import ContainerEnv\n"
        "from rapidwing.optimize.driver import describe_sampler\n"
        f"print(json.dumps(describe_sampler({sampler!r}, container=ContainerEnv.resolve())))\n"
        "PY\n"
    )


@router.get("/sampler-check")
def check_sampler(mode: str = "remote_detached", sampler: str = "auto") -> dict[str, Any]:
    """Report which optimizer method a study launched in ``mode`` would really use."""
    if sampler not in _SAMPLERS:
        raise HTTPException(status_code=400, detail=f"Unknown sampler {sampler!r}")
    if mode != "remote_detached":
        return {"where": "this computer", **describe_sampler(sampler, container=ContainerEnv.resolve())}
    if not studio_state.ssh_connected:
        raise HTTPException(status_code=400, detail="Connect to Cluster SSH first to check the HPC optimizer")
    ssh = studio_state.get_ssh_client()
    # The first check imports torch and BoTorch inside the image, which can take ~30 s.
    rc, out, err = ssh.run_command(_remote_sampler_check_cmd(_remote_python(ssh), sampler), timeout=180.0)
    lines = [ln.strip() for ln in out.splitlines() if ln.strip().startswith("{")]
    if rc != 0 or not lines:
        detail = (err or out).strip()[-800:]
        raise HTTPException(status_code=500, detail=f"Sampler check failed on the cluster: {detail}")
    return {"where": "the cluster", **json.loads(lines[-1])}


@router.post("/start-optimize")
def start_optimize(req: StartOptimizeRequest) -> dict[str, Any]:
    """Launch multi-objective optimization (default: detached overnight on HPC, or on this computer)."""
    study_path = resolve_study_path(req.study_file)
    raw_study = json.loads(study_path.read_text(encoding="utf-8"))
    for k, bounds in req.design_space.items():
        if len(bounds) == 2 and float(bounds[1]) > float(bounds[0]):
            raw_study.setdefault("design_space", {})[k] = [float(bounds[0]), float(bounds[1])]
    raw_study.setdefault("optimization", {})["n_trials"] = req.n_trials
    raw_study["optimization"]["warmup_sobol_trials"] = req.warmup_sobol_trials
    raw_study["optimization"]["max_concurrent"] = req.max_concurrent

    study = StudyConfig.from_dict(raw_study)
    try:
        study.check_design_space()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    safe = _safe_name(req.out_name, "studio_opt")

    # Mode B (Default): Detached overnight orchestrator directly on HPC head node via nohup
    if req.mode == "remote_detached":
        if not studio_state.ssh_connected:
            raise HTTPException(status_code=400, detail="Connect to Cluster SSH first to launch detached on HPC")
        ssh = studio_state.get_ssh_client()
        remote_out = f"{studio_state.remote_workspace}/runs/{safe}"
        remote_study_json = f"{remote_out}/study_launched.json"
        remote_log = f"{remote_out}/optimizer.log"

        ssh.ensure_remote_dir(remote_out)
        ssh.upload_text(json.dumps(raw_study, indent=2), remote_study_json)

        extra_flags = []
        if req.verify:
            extra_flags.append("--verify")
        if req.multipoint:
            extra_flags.append("--multipoint")
        # Passed through as chosen. On the cluster, BoTorch runs in the Apptainer image named by
        # RAPIDWING_CONTAINER in the remote shell's environment; without it the CLI falls back.
        sampler = req.sampler

        cli_args = [
            "optimize",
            remote_study_json,
            "--out",
            remote_out,
            "--runner",
            "slurm",
            "--sampler",
            sampler,
            "--n-trials",
            str(int(req.n_trials)),
            *extra_flags,
        ]
        pid = _launch_detached(ssh, cli_args, remote_log)
        job = studio_state.register_job(kind="remote_optimize", study_name=study.study_name, out_dir=remote_out)
        job.remote_pid = pid
        job.remote_log = remote_log
        job.status = "running"
        job.message = f"Detached on HPC (PID {pid}) — safe to close browser/laptop"
        job.append_log(f"Launched detached optimizer PID={pid} -> {remote_log}")
        return {"job": job.to_dict()}

    out_dir = RUNS_DIR / safe
    if any(
        j.kind == "optimize" and j.status == "running" and j.out_dir == str(out_dir)
        for j in list(studio_state.jobs.values())
    ):
        # study.db allows one writer: a second optimizer would discard the first one's trials.
        raise HTTPException(status_code=409, detail=f"An optimization is already running in runs/{safe}")
    job = studio_state.register_job(kind="optimize", study_name=study.study_name, out_dir=str(out_dir))

    def _worker() -> None:
        try:
            container = ContainerEnv.resolve()
            with OptimizationDriver(
                study, out_dir, LocalRunner(), sampler=req.sampler, poll_interval_s=15.0, container=container
            ) as drv:
                job.append_log(
                    f"Starting {study.study_name} (mode={req.mode}, sampler={req.sampler} -> "
                    f"{drv.active_proposer.name})"
                )
                drv.run_exploration(n_trials=req.n_trials)
                if req.verify:
                    drv.run_verification()
                if req.multipoint:
                    drv.run_multipoint_verification()
            generate_study_report(study, out_dir, export_winners=True, export_step=False, container=container)
            job.status = "completed"
            job.message = "Optimization and Pareto report completed"
        except Exception as exc:
            job.status = "failed"
            job.message = str(exc)
            job.append_log(f"ERROR: {exc}")
        finally:
            job.finished_at = time.time()

    threading.Thread(target=_worker, daemon=True).start()
    return {"job": job.to_dict()}


def _downsample_indices(n: int, max_pts: int) -> list[int]:
    if n <= max_pts or max_pts < 2:
        return list(range(n))
    step = (n - 1) / float(max_pts - 1)
    idxs = sorted({int(round(i * step)) for i in range(max_pts)})
    if idxs[-1] != n - 1:
        idxs.append(n - 1)
    return idxs


def _collect_local_trial_telemetry(case_path: Path, max_points: int = 250) -> dict[str, Any]:
    """Parse per-iteration force history, residuals, mesh/layer health, and logs for a local case."""
    from rapidfoam.postproc.forces import (
        find_force_files,
        is_symmetry_case,
        load_axis_config,
        read_forces,
    )
    from rapidfoam.postproc.residuals import find_residual_files, read_residuals

    drag_idx, drag_sign, df_idx, df_sign, _d_ax, _df_ax = load_axis_config(case_dir=case_path)
    sym_factor = 2.0 if is_symmetry_case(case_dir=case_path) else 1.0

    # 1. Force history
    f_iters: list[float] = []
    f_df: list[float] = []
    f_drag: list[float] = []
    force_files = find_force_files(case_path)
    if force_files:
        times, drags, dfs = read_forces(force_files, drag_idx, drag_sign, df_idx, df_sign)
        idxs = _downsample_indices(len(times), max_points)
        f_iters = [round(float(times[i]), 2) for i in idxs]
        f_df = [round(float(dfs[i]) * sym_factor, 3) for i in idxs]
        f_drag = [round(float(drags[i]) * sym_factor, 3) for i in idxs]

    win_start = f_iters[max(0, len(f_iters) - max(1, int(len(f_iters) * 0.35)))] if f_iters else None

    # 2. Residuals history (Ux, Uy, Uz, p, k, omega)
    r_iters: list[float] = []
    r_series: dict[str, list[float | None]] = {}
    res_files = find_residual_files(case_path)
    if res_files:
        data_dict, headers = read_residuals(res_files)
        raw_t = data_dict.get("Time", [])
        idxs = _downsample_indices(len(raw_t), max_points)
        r_iters = [round(float(raw_t[i]), 2) for i in idxs if raw_t[i] is not None]
        for h in headers:
            if h == "Time":
                continue
            hl = h.lower()
            # Keep initial residuals for primary solver variables
            if hl.endswith("_initial") or h in {"Ux", "Uy", "Uz", "p", "k", "omega", "nuTilda"}:
                short = h.replace("_initial", "")
                vals = data_dict.get(h, [])
                series_out: list[float | None] = []
                for i in idxs:
                    v = vals[i] if i < len(vals) else None
                    series_out.append(float(v) if (v is not None and v > 0) else None)
                if any(x is not None for x in series_out):
                    r_series[short] = series_out

    # 3. Mesh & layer diagnostics
    ev = evaluate_trial(case_path)
    mesh_info = {
        "cell_count": ev.cell_count,
        "max_non_ortho": ev.max_non_ortho,
        "max_skewness": ev.max_skewness,
        "yplus_mean": ev.yplus_mean,
        "yplus_max": ev.yplus_max,
        "layers": (ev.raw_summary.get("mesh") or {}).get("layers", {}),
    }

    # 4. Available logs
    logs = sorted(p.name for p in case_path.glob("log.*") if p.is_file())
    return {
        "ok": True,
        "case_dir": str(case_path),
        "source": "local",
        "sym_factor": sym_factor,
        "forces": {
            "iterations": f_iters,
            "downforce_N": f_df,
            "drag_N": f_drag,
            "window_start_iter": win_start,
        },
        "residuals": {
            "iterations": r_iters,
            "series": r_series,
        },
        "mesh": mesh_info,
        "convergence": convergence_summary(ev),
        "available_logs": logs,
    }


@router.get("/trial-telemetry")
def get_trial_telemetry(
    case_dir: str,
    source: Literal["local", "remote", "hpc"] = "local",
    max_points: int = 250,
) -> dict[str, Any]:
    """Return iteration-by-iteration Force History, Residuals, and Mesh Health for one trial."""
    max_pts = max(40, min(max_points, 500))
    if source == "local":
        cpath = Path(case_dir).resolve()
        runs_root = RUNS_DIR.resolve()
        if cpath.is_dir() and (runs_root in cpath.parents or cpath == runs_root):
            return _collect_local_trial_telemetry(cpath, max_points=max_pts)
        # Pulled HPC sweep/study referencing remote case_dir: transparently use SSH if connected
        if not studio_state.ssh_connected:
            raise HTTPException(
                status_code=404,
                detail=f"Local trial case not found (connect Cluster SSH if this run was pulled from HPC): {case_dir}",
            )

    if not studio_state.ssh_connected:
        raise HTTPException(status_code=400, detail="Connect to Cluster SSH to inspect HPC trial telemetry")
    ssh = studio_state.get_ssh_client()
    root = studio_state.remote_rapidwing_root.rstrip("/")
    # Self-contained inline script (no fastapi / web extra required on HPC)
    cmd = (
        f"{_remote_python(ssh)}"
        "import json\n"
        "from pathlib import Path\n"
        "from rapidfoam.postproc.forces import find_force_files, is_symmetry_case, load_axis_config, read_forces\n"
        "from rapidfoam.postproc.residuals import find_residual_files, read_residuals\n"
        "from rapidwing.cfd.evaluator import convergence_summary, evaluate_trial\n"
        f"p = Path({case_dir!r})\n"
        f"if not p.is_absolute(): p = Path({root!r}) / p\n"
        f"max_pts = {max_pts}\n"
        "def ds_idx(n, m):\n"
        "    if n <= m or m < 2: return list(range(n))\n"
        "    step = (n - 1) / float(m - 1)\n"
        "    out = sorted({int(round(i * step)) for i in range(m)})\n"
        "    if out[-1] != n - 1: out.append(n - 1)\n"
        "    return out\n"
        "if not p.is_dir():\n"
        "    print(json.dumps({'ok': False, 'error': f'Remote case not found: {p}'}))\n"
        "else:\n"
        "    drag_idx, drag_sign, df_idx, df_sign, _, _ = load_axis_config(case_dir=p)\n"
        "    sym = 2.0 if is_symmetry_case(case_dir=p) else 1.0\n"
        "    f_iters, f_df, f_drag = [], [], []\n"
        "    ff = find_force_files(p)\n"
        "    if ff:\n"
        "        ts, drs, dfs = read_forces(ff, drag_idx, drag_sign, df_idx, df_sign)\n"
        "        idxs = ds_idx(len(ts), max_pts)\n"
        "        f_iters = [round(float(ts[i]), 2) for i in idxs]\n"
        "        f_df = [round(float(dfs[i]) * sym, 3) for i in idxs]\n"
        "        f_drag = [round(float(drs[i]) * sym, 3) for i in idxs]\n"
        "    win_start = f_iters[max(0, len(f_iters) - max(1, int(len(f_iters) * 0.35)))] if f_iters else None\n"
        "    r_iters, r_series = [], {}\n"
        "    rf = find_residual_files(p)\n"
        "    if rf:\n"
        "        dd, hdrs = read_residuals(rf)\n"
        "        rt = dd.get('Time', [])\n"
        "        idxs = ds_idx(len(rt), max_pts)\n"
        "        r_iters = [round(float(rt[i]), 2) for i in idxs if rt[i] is not None]\n"
        "        for h in hdrs:\n"
        "            if h == 'Time': continue\n"
        "            if h.lower().endswith('_initial') or h in {'Ux','Uy','Uz','p','k','omega','nuTilda'}:\n"
        "                short = h.replace('_initial', '')\n"
        "                vals = dd.get(h, [])\n"
        "                s_out = [float(vals[i]) if (i < len(vals) and vals[i] is not None and vals[i] > 0) else None for i in idxs]\n"  # noqa: E501 (verbatim remote script)
        "                if any(x is not None for x in s_out): r_series[short] = s_out\n"
        "    ev = evaluate_trial(p)\n"
        "    mesh = {'cell_count': ev.cell_count, 'max_non_ortho': ev.max_non_ortho, 'max_skewness': ev.max_skewness, 'yplus_mean': ev.yplus_mean, 'yplus_max': ev.yplus_max, 'layers': (ev.raw_summary.get('mesh') or {}).get('layers', {})}\n"  # noqa: E501 (verbatim remote script)
        "    logs = sorted(q.name for q in p.glob('log.*') if q.is_file())\n"
        "    conv = convergence_summary(ev)\n"
        "    print(json.dumps({'ok': True, 'case_dir': str(p), 'source': 'hpc', 'sym_factor': sym, 'forces': {'iterations': f_iters, 'downforce_N': f_df, 'drag_N': f_drag, 'window_start_iter': win_start}, 'residuals': {'iterations': r_iters, 'series': r_series}, 'mesh': mesh, 'convergence': conv, 'available_logs': logs}))\n"  # noqa: E501 (verbatim remote script)
        "PY\n"
    )
    rc, out, err = ssh.run_command(cmd, timeout=45.0)
    if rc != 0 or not out.strip():
        raise HTTPException(status_code=500, detail=f"Remote telemetry error: {err.strip() or out.strip()}")
    payload = json.loads(out.strip().splitlines()[-1])
    if not payload.get("ok"):
        raise HTTPException(status_code=404, detail=payload.get("error", "Remote case not found"))
    return payload


@router.get("/trial-log")
def get_trial_log(
    case_dir: str,
    log_name: str = "log.simpleFoam",
    source: Literal["local", "remote", "hpc"] = "local",
    lines: int = 160,
) -> dict[str, Any]:
    """Read tail of a solver/meshing log file for a local or HPC trial."""
    safe_log = Path(log_name).name
    if not safe_log.startswith("log."):
        raise HTTPException(status_code=400, detail="Only log.* files can be read")
    n_lines = max(20, min(lines, 500))

    if source == "local":
        cpath = Path(case_dir).resolve()
        runs_root = RUNS_DIR.resolve()
        if cpath.is_dir() and runs_root in cpath.parents:
            lpath = cpath / safe_log
            if not lpath.is_file():
                raise HTTPException(status_code=404, detail=f"Log file not found: {safe_log}")
            all_lines = lpath.read_text(encoding="utf-8", errors="replace").splitlines()
            return {"path": str(lpath), "content": "\n".join(all_lines[-n_lines:])}
        if not studio_state.ssh_connected:
            raise HTTPException(status_code=404, detail=f"Local case not found: {case_dir}")

    if not studio_state.ssh_connected:
        raise HTTPException(status_code=400, detail="Connect to Cluster SSH to read HPC logs")
    ssh = studio_state.get_ssh_client()
    root = studio_state.remote_rapidwing_root.rstrip("/")
    base = case_dir.rstrip("/")
    if not base.startswith("/"):
        base = f"{root}/{base}"
    rpath = f"{base}/{safe_log}"
    rc, out, err = ssh.run_command(f"tail -n {n_lines} {shlex.quote(rpath)}", timeout=15.0)
    if rc != 0:
        raise HTTPException(status_code=404, detail=err.strip() or f"Remote log not found: {rpath}")
    return {"path": rpath, "content": out}


@router.get("/jobs")
def list_background_jobs() -> dict[str, Any]:
    return {"jobs": [j.to_dict() for j in studio_state.jobs.values()]}


def _summarize_trials_for_archive(trials: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(trials)
    feas = [
        t
        for t in trials
        if t.get("feasible") and t.get("downforce_N") is not None and t.get("drag_N") is not None
    ]
    running = sum(1 for t in trials if str(t.get("state", "")).upper() in {"RUNNING", "SUBMITTED", "PENDING"})
    best_df_t = max(feas, key=lambda t: float(t["downforce_N"]), default=None)
    best_ld_t = max(
        feas,
        key=lambda t: float(t["downforce_N"]) / max(float(t["drag_N"]), 1e-6),
        default=None,
    )
    min_drag_t = min(feas, key=lambda t: float(t["drag_N"]), default=None)

    if feas:
        status = "solving" if running > 0 else "completed"
    elif running > 0:
        status = "solving"
    elif total > 0:
        status = "failed"
    else:
        status = "generated"

    winner = None
    if best_df_t is not None:
        df = float(best_df_t["downforce_N"])
        dr = float(best_df_t["drag_N"])
        winner = {
            "trial_id": best_df_t.get("trial_id"),
            "name": best_df_t.get("name"),
            "params": best_df_t.get("params") or {},
            "downforce_N": round(df, 2),
            "drag_N": round(dr, 2),
            "ld_ratio": round(df / max(dr, 1e-6), 2),
            "cop_z": best_df_t.get("cop_z"),
            "parts": best_df_t.get("parts") or {},
        }

    return {
        "status": status,
        "total_trials": total,
        "feasible_trials": len(feas),
        "running_trials": running,
        "best_downforce_N": round(float(best_df_t["downforce_N"]), 2) if best_df_t else None,
        "min_drag_N": round(float(min_drag_t["drag_N"]), 2) if min_drag_t else None,
        "best_ld_ratio": (
            round(float(best_ld_t["downforce_N"]) / max(float(best_ld_t["drag_N"]), 1e-6), 2)
            if best_ld_t
            else None
        ),
        "winner": winner,
    }


@router.get("/archive")
def get_runs_archive() -> dict[str, Any]:
    """Return a RapidFOAM-style Archive summary of all local & HPC runs (opt, sweep, single case)."""
    items: list[dict[str, Any]] = []
    if RUNS_DIR.is_dir():
        for d in sorted(RUNS_DIR.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
            if not d.is_dir() or d.name.startswith("."):
                continue
            mtime = d.stat().st_mtime
            if (d / "study.db").is_file():
                try:
                    data = _load_local_study(d)
                    stats = _summarize_trials_for_archive(data.get("trials", []))
                    items.append(
                        {
                            "name": d.name,
                            "study_name": data.get("name", d.name),
                            "kind": "study",
                            "source": "local",
                            "path": str(d),
                            "modified_at": mtime,
                            "pareto_count": len(data.get("pareto_ids") or []),
                            **stats,
                        }
                    )
                except Exception as exc:
                    items.append(
                        {
                            "name": d.name,
                            "study_name": d.name,
                            "kind": "study",
                            "source": "local",
                            "path": str(d),
                            "modified_at": mtime,
                            "status": "failed",
                            "total_trials": 0,
                            "feasible_trials": 0,
                            "error": str(exc),
                        }
                    )
            elif (d / "sweep_manifest.json").is_file() or (d / "sweep_cached_results.json").is_file():
                try:
                    data = _evaluate_local_sweep(d)
                    stats = _summarize_trials_for_archive(data.get("trials", []))
                    items.append(
                        {
                            "name": d.name,
                            "study_name": d.name,
                            "kind": "sweep",
                            "source": "local",
                            "path": str(d),
                            "modified_at": mtime,
                            "pareto_count": len(data.get("pareto_ids") or []),
                            **stats,
                        }
                    )
                except Exception as exc:
                    items.append(
                        {
                            "name": d.name,
                            "study_name": d.name,
                            "kind": "sweep",
                            "source": "local",
                            "path": str(d),
                            "modified_at": mtime,
                            "status": "failed",
                            "total_trials": 0,
                            "feasible_trials": 0,
                            "error": str(exc),
                        }
                    )
            elif (d / "case").is_dir() or (d / "stl").is_dir():
                cdir = d / "case"
                status = "generated"
                df = dr = ld = None
                if cdir.is_dir():
                    try:
                        ev = evaluate_trial(cdir)
                        if ev.feasible and ev.downforce_N is not None and ev.drag_N is not None:
                            status = "completed"
                            df = round(float(ev.downforce_N), 2)
                            dr = round(float(ev.drag_N), 2)
                            ld = round(df / max(dr, 1e-6), 2)
                    except Exception:
                        pass
                items.append(
                    {
                        "name": d.name,
                        "study_name": d.name,
                        "kind": "case",
                        "source": "local",
                        "path": str(d),
                        "modified_at": mtime,
                        "status": status,
                        "total_trials": 1,
                        "feasible_trials": 1 if status == "completed" else 0,
                        "best_downforce_N": df,
                        "min_drag_N": dr,
                        "best_ld_ratio": ld,
                        "pareto_count": 0,
                        "winner": None,
                    }
                )

    if studio_state.ssh_connected:
        try:
            from rapidwing.web.routers.cluster import list_remote_runs

            for r in list_remote_runs().get("runs", []):
                items.append(
                    {
                        "name": r["name"],
                        "study_name": r["name"],
                        "kind": r.get("kind", "study"),
                        "source": "hpc",
                        "path": r.get("path", ""),
                        "modified_at": None,
                        "status": "remote",
                        "total_trials": None,
                        "feasible_trials": None,
                        "best_downforce_N": None,
                        "min_drag_N": None,
                        "best_ld_ratio": None,
                        "pareto_count": 0,
                        "winner": None,
                    }
                )
        except Exception:
            pass

    total_trials = sum(int(it.get("total_trials") or 0) for it in items)
    df_vals = [(float(it["best_downforce_N"]), it["name"]) for it in items if it.get("best_downforce_N") is not None]
    ld_vals = [(float(it["best_ld_ratio"]), it["name"]) for it in items if it.get("best_ld_ratio") is not None]
    best_df = max(df_vals, key=lambda x: x[0]) if df_vals else (None, None)
    best_ld = max(ld_vals, key=lambda x: x[0]) if ld_vals else (None, None)

    return {
        "summary": {
            "total_runs": len(items),
            "local_runs": sum(1 for it in items if it["source"] == "local"),
            "hpc_runs": sum(1 for it in items if it["source"] == "hpc"),
            "total_trials": total_trials,
            "best_downforce_N": best_df[0],
            "best_downforce_run": best_df[1],
            "best_ld_ratio": best_ld[0],
            "best_ld_run": best_ld[1],
        },
        "runs": items,
    }


@router.post("/pull-remote")
def pull_remote_run_to_local(req: PullRemoteRunRequest) -> dict[str, Any]:
    """Download a remote HPC run's study.db or evaluated sweep results into local ``runs/``."""
    if not studio_state.ssh_connected:
        raise HTTPException(status_code=400, detail="Connect to Cluster SSH before pulling HPC runs")
    safe = _safe_name(_check_run_name(req.name), "hpc_run")
    local_dir = RUNS_DIR / safe
    local_dir.mkdir(parents=True, exist_ok=True)
    ssh = studio_state.get_ssh_client()
    remote_dir = f"{studio_state.remote_workspace}/runs/{req.name}"

    if req.kind == "study":
        remote_db = f"{remote_dir}/study.db"
        local_db = local_dir / "study.db"
        ssh.download_file(remote_db, local_db)
        return {"ok": True, "name": safe, "kind": "study", "local_dir": str(local_dir)}

    # For sweeps, pull evaluated trial results + manifest for instant offline browsing
    data = _load_remote_run(req.name, "sweep")
    (local_dir / "sweep_cached_results.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    try:
        ssh.download_file(f"{remote_dir}/sweep_manifest.json", local_dir / "sweep_manifest.json")
    except Exception:
        pass
    return {
        "ok": True,
        "name": safe,
        "kind": "sweep",
        "local_dir": str(local_dir),
        "n_trials": len(data.get("trials", [])),
    }


@router.delete("/local/{name}")
def delete_local_run(name: str) -> dict[str, Any]:
    """Delete a local run directory inside ``runs/`` (path-traversal protected)."""
    safe = Path(name).name
    if not safe or safe in {".", ".."} or safe.startswith("."):
        raise HTTPException(status_code=400, detail=f"Invalid run name: {name!r}")
    target = (RUNS_DIR / safe).resolve()
    runs_root = RUNS_DIR.resolve()
    if target.parent != runs_root or not target.is_dir():
        raise HTTPException(status_code=404, detail=f"Local run not found: {safe}")
    shutil.rmtree(target)
    return {"ok": True, "deleted": safe}


def _bookmarks_path() -> Path:
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    return RUNS_DIR / ".studio_bookmarks.json"


def _read_bookmarks() -> list[dict[str, Any]]:
    bp = _bookmarks_path()
    if not bp.is_file():
        return []
    try:
        raw = json.loads(bp.read_text(encoding="utf-8"))
        return raw if isinstance(raw, list) else []
    except Exception:
        return []


def _write_bookmarks(items: list[dict[str, Any]]) -> None:
    _bookmarks_path().write_text(json.dumps(items, indent=2) + "\n", encoding="utf-8")


@router.get("/bookmarks")
def list_bookmarks() -> dict[str, Any]:
    """List persistent pinned baseline/milestone wing bookmarks."""
    return {"bookmarks": _read_bookmarks()}


@router.post("/bookmarks")
def create_bookmark(req: BookmarkCreateRequest) -> dict[str, Any]:
    """Save a pinned wing bookmark for cross-session comparisons."""
    items = _read_bookmarks()
    bm = {
        "id": uuid.uuid4().hex[:10],
        "label": req.label.strip() or "Pinned Wing",
        "study_file": req.study_file,
        "study_config": req.study_config,
        "params": dict(req.params),
        "downforce_N": req.downforce_N,
        "drag_N": req.drag_N,
        "cop_z": req.cop_z,
        "parts": dict(req.parts),
        "notes": req.notes,
        "created_at": time.time(),
    }
    items.insert(0, bm)
    _write_bookmarks(items[:40])
    return {"ok": True, "bookmark": bm, "bookmarks": items[:40]}


@router.delete("/bookmarks/{bookmark_id}")
def delete_bookmark(bookmark_id: str) -> dict[str, Any]:
    """Delete a saved wing bookmark by ID."""
    items = _read_bookmarks()
    new_items = [b for b in items if b.get("id") != bookmark_id]
    if len(new_items) == len(items):
        raise HTTPException(status_code=404, detail=f"Bookmark not found: {bookmark_id}")
    _write_bookmarks(new_items)
    return {"ok": True, "deleted": bookmark_id, "bookmarks": new_items}


@router.post("/compare")
def compare_candidates(req: CompareRequest) -> dict[str, Any]:
    """Generate overlaid 2D cross-sections and aero deltas for 1-4 candidates (supports cross-study)."""
    base_study = StudyConfig.from_json(resolve_study_path(req.study_file))
    k_w = base_study.optimization.lap_time_drag_weight_k
    out: list[dict[str, Any]] = []
    for cand in req.candidates[:4]:
        if cand.get("study_config"):
            c_study = StudyConfig.from_dict(cand["study_config"])
        elif cand.get("study_file"):
            try:
                c_study = StudyConfig.from_json(resolve_study_path(str(cand["study_file"])))
            except Exception:
                c_study = base_study
        else:
            c_study = base_study
        params = {str(k): float(v) for k, v in (cand.get("params") or {}).items()}
        try:
            design = c_study.build_design(params, name=str(cand.get("label", "cand")))
            geom = build_wing_geometry(design, airfoil_dir=AIRFOILS_DIR)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"{cand.get('label', 'cand')}: {exc}") from exc
        st = geom.stations[0]
        df = cand.get("downforce_N")
        dr = cand.get("drag_N")
        j_val = lap_time_score(float(df), float(dr), k_w) if df is not None and dr is not None else None
        out.append(
            {
                "label": cand.get("label", design.name),
                "study_file": cand.get("study_file") or req.study_file,
                "params": params,
                "downforce_N": df,
                "drag_N": dr,
                "ld_ratio": (float(df) / max(float(dr), 1e-6)) if df is not None and dr is not None else None,
                "lap_time_J": j_val,
                "cop_z": cand.get("cop_z"),
                "parts": cand.get("parts") or {},
                "elements": [
                    {
                        "name": el.name,
                        "contour_zy": [[round(float(z), 5), round(float(y), 5)] for z, y in el.contour_zy],
                    }
                    for el in st.elements
                ],
            }
        )
    return {"rules_box": base_study.rules_box.to_dict(), "candidates": out}
