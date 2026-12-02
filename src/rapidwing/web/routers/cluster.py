"""Cluster SSH router: reuses RapidFOAM's ClusterSSHClient for HPC auth, SLURM queue, cancel & log peek."""

from __future__ import annotations

import json
import shlex
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from rapidwing.web.state import normalize_remote_path, studio_state

router = APIRouter(prefix="/api/cluster", tags=["cluster"])


class ClusterConnectRequest(BaseModel):
    host: str
    username: str
    password: str | None = None
    key_path: str | None = None
    port: int = 22
    remote_rapidwing_root: str = ""
    save_password: bool = True


class CancelJobRequest(BaseModel):
    job_id: str


@router.get("/saved-config")
def get_saved_config() -> dict[str, Any]:
    """Saved connection settings; reports ``has_saved_password`` but never the password."""
    return studio_state.load_saved_cluster_config()


@router.get("/status")
def get_status() -> dict[str, Any]:
    if not studio_state.ssh_connected:
        return {"connected": False}
    ssh = studio_state.get_ssh_client()
    return {
        "connected": True,
        "host": ssh.host,
        "port": ssh.port,
        "username": ssh.username,
        "remote_rapidwing_root": studio_state.remote_rapidwing_root,
    }


@router.post("/connect")
def connect_cluster(req: ClusterConnectRequest) -> dict[str, Any]:
    ssh = studio_state.get_ssh_client()
    remote_root = normalize_remote_path(
        req.remote_rapidwing_root
        or f"/work/home/{req.username.strip()}/Rapidamente/cfd/RapidWing"
    )
    host, username = req.host.strip(), req.username.strip()
    # A blank password field means "use the password saved for this host and user".
    password = req.password or studio_state.saved_cluster_password(host, username)
    try:
        info = ssh.connect(
            host=host,
            username=username,
            password=password or None,
            key_path=req.key_path or None,
            port=req.port,
            remote_repo_path=remote_root,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    studio_state.remote_rapidwing_root = remote_root
    studio_state.save_cluster_config(
        host=host,
        port=req.port,
        username=username,
        remote_rapidwing_root=remote_root,
        key_path=req.key_path or "",
        password=password,
        save_password=req.save_password,
    )
    return {
        "connected": True,
        "host": ssh.host,
        "username": ssh.username,
        "remote_rapidwing_root": remote_root,
        "info": info,
    }


@router.post("/disconnect")
def disconnect_cluster() -> dict[str, Any]:
    if studio_state.ssh_connected:
        studio_state.get_ssh_client().disconnect()
    return {"connected": False}


@router.get("/queue")
def get_slurm_queue() -> dict[str, Any]:
    if not studio_state.ssh_connected:
        return {"connected": False, "jobs": []}
    ssh = studio_state.get_ssh_client()
    try:
        jobs = ssh.get_slurm_queue()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return {"connected": True, "jobs": jobs}


@router.post("/cancel-job")
def cancel_slurm_job(req: CancelJobRequest) -> dict[str, Any]:
    """Cancel a running or queued SLURM job via ``scancel``."""
    if not studio_state.ssh_connected:
        raise HTTPException(status_code=400, detail="Not connected to cluster SSH")
    jid = req.job_id.strip()
    if not jid.isdigit():
        raise HTTPException(status_code=400, detail=f"Invalid numeric SLURM job ID: {jid!r}")
    ssh = studio_state.get_ssh_client()
    rc, out, err = ssh.run_command(f"scancel {shlex.quote(jid)}", timeout=15.0)
    if rc != 0:
        raise HTTPException(status_code=500, detail=f"scancel failed: {err.strip()}")
    return {"ok": True, "job_id": jid, "output": out.strip()}


@router.get("/tail-log")
def tail_remote_log(path: str, lines: int = 80) -> dict[str, Any]:
    """Tail a remote log file inside ``remote_rapidwing_root`` for quick debugging."""
    if not studio_state.ssh_connected:
        raise HTTPException(status_code=400, detail="Not connected to cluster SSH")
    root = studio_state.remote_rapidwing_root.rstrip("/")
    target = path.strip()
    if not target.startswith(root):
        target = f"{root}/{target.lstrip('/')}"
    n_lines = max(10, min(int(lines), 400))
    ssh = studio_state.get_ssh_client()
    rc, out, err = ssh.run_command(f"tail -n {n_lines} {shlex.quote(target)}", timeout=15.0)
    if rc != 0:
        raise HTTPException(status_code=404, detail=f"Could not read remote log: {err.strip()}")
    return {"path": target, "content": out}


@router.get("/remote-runs")
def list_remote_runs() -> dict[str, Any]:
    """Discover sweeps and optimization studies under ``<remote_rapidwing_root>/runs/``."""
    if not studio_state.ssh_connected:
        return {"connected": False, "runs": []}
    ssh = studio_state.get_ssh_client()
    root = studio_state.remote_rapidwing_root.rstrip("/")
    cmd = (
        f"cd {shlex.quote(root)} && python3 - <<'PY'\n"
        "import json\n"
        "from pathlib import Path\n"
        "out = []\n"
        "runs = Path('runs')\n"
        "if runs.is_dir():\n"
        "    for d in sorted(runs.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):\n"
        "        if not d.is_dir(): continue\n"
        "        kind = None\n"
        "        if (d / 'study.db').is_file(): kind = 'study'\n"
        "        elif (d / 'sweep_manifest.json').is_file(): kind = 'sweep'\n"
        "        if kind:\n"
        "            out.append({'name': d.name, 'kind': kind, 'source': 'remote', 'path': str(d.resolve())})\n"
        "print(json.dumps(out))\n"
        "PY\n"
    )
    rc, stdout, stderr = ssh.run_command(cmd, timeout=20.0)
    if rc != 0:
        raise HTTPException(status_code=500, detail=f"Remote scan failed: {stderr.strip()}")
    try:
        lines = [ln.strip() for ln in stdout.splitlines() if ln.strip()]
        runs = json.loads(lines[-1]) if lines else []
    except ValueError:
        runs = []
    return {"connected": True, "runs": runs}
