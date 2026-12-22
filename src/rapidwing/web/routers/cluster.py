"""Cluster SSH router: reuses RapidFOAM's ClusterSSHClient for HPC auth, SLURM queue, cancel & log peek."""

from __future__ import annotations

import json
import posixpath
import shlex
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from rapidwing.cfd import cluster_resources
from rapidwing.optimize.store import detect_repo_shas
from rapidwing.web.remote_code import ensure_remote_code
from rapidwing.web.routers.designer import DesignPreviewRequest, _build_design_from_request
from rapidwing.web.routers.runs import _remote_python
from rapidwing.web.state import (
    discover_local_ssh_keys,
    normalize_member_name,
    normalize_remote_path,
    studio_state,
)

router = APIRouter(prefix="/api/cluster", tags=["cluster"])


# Folders RapidFOAM keeps beside the member folders.
_RESERVED_NAMES = frozenset({"software", "shared_stl", "cases", "configs", "stl"})


class ClusterConnectRequest(BaseModel):
    host: str
    username: str
    password: str | None = None
    passphrase: str | None = None
    key_path: str | None = None
    key_data: str | None = None
    port: int = 22
    remote_rapidwing_root: str = ""
    save_password: bool = True
    remote_base_path: str = ""
    member_name: str = ""
    profile_name: str = ""
    auto_create_workspace: bool = True
    auto_connect: bool = True


class ClusterProfileRequest(BaseModel):
    host: str
    port: int = 22
    username: str = ""
    remote_base_path: str = ""
    remote_rapidwing_root: str = ""
    profile_name: str = ""


class SwitchMemberRequest(BaseModel):
    member_name: str = ""


class CancelJobRequest(BaseModel):
    job_id: str


@router.get("/saved-config")
def get_saved_config() -> dict[str, Any]:
    """Saved connection settings; reports ``has_saved_password`` but never the password."""
    return studio_state.load_saved_cluster_config()


@router.get("/local-keys")
def get_local_keys() -> dict[str, Any]:
    return {"keys": discover_local_ssh_keys()}


@router.post("/save-profile-defaults")
def save_profile_defaults(req: ClusterProfileRequest) -> dict[str, Any]:
    """Remember an imported cluster profile before the first login with it."""
    studio_state.save_cluster_profile(req.model_dump())
    return {"saved": True}


@router.get("/status")
def get_status() -> dict[str, Any]:
    ssh = studio_state.get_ssh_client()
    # A dropped session comes back by itself after a key login; a password is asked for again.
    if not studio_state.ssh_connected and not ssh.ensure_connected():
        return {"connected": False}
    return _connection_info()


def _connection_info() -> dict[str, Any]:
    ssh = studio_state.get_ssh_client()
    return {
        "connected": True,
        "host": ssh.host,
        "port": ssh.port,
        "username": ssh.username,
        "remote_rapidwing_root": studio_state.remote_rapidwing_root,
        **studio_state.cluster_health,
        **_member_info(),
    }


def _member_info() -> dict[str, Any]:
    return {
        "remote_base_path": studio_state.remote_base_path,
        "member_name": studio_state.member_name,
        "remote_workspace": studio_state.remote_workspace,
        "existing_members": studio_state.existing_members,
    }


def _clean_member_name(raw: str) -> str:
    """The member's folder name, or HTTP 400. Blank means the shared folder."""
    member = normalize_member_name(raw)
    if raw.strip() and (not member or member in _RESERVED_NAMES):
        raise HTTPException(status_code=400, detail=f"{raw.strip()!r} can't be used as a member name")
    return member


def _prepare_workspace(ssh: Any) -> None:
    if studio_state.member_name and studio_state.remote_base_path:
        workspace = studio_state.remote_workspace
        rc, _, err = ssh.run_command(
            f"mkdir -p {shlex.quote(workspace + '/runs')} {shlex.quote(workspace + '/studies')}", timeout=15.0
        )
        if rc != 0:
            raise RuntimeError(err.strip() or f"mkdir exited {rc}")


def _install_ok(ssh: Any) -> bool:
    """Whether the cluster has the Python environment that optimizer runs and result readers need."""
    rc, _, _ = ssh.run_command(
        f"test -f {shlex.quote(studio_state.remote_rapidwing_root + '/.venv/bin/activate')}", timeout=15.0
    )
    return rc == 0


@router.post("/connect")
def connect_cluster(req: ClusterConnectRequest) -> dict[str, Any]:
    ssh = studio_state.get_ssh_client()
    remote_root = normalize_remote_path(
        req.remote_rapidwing_root
        or f"/work/home/{req.username.strip()}/Rapidamente/cfd/RapidWing"
    )
    host, username = req.host.strip(), req.username.strip()
    base_path = normalize_remote_path(req.remote_base_path)
    member = _clean_member_name(req.member_name)
    if member and not base_path:
        raise HTTPException(status_code=400, detail="Enter the team folder that holds the member folders")
    # A blank password field means "use the password saved for this host and user".
    use_key = bool(req.key_path or req.key_data)
    password = req.password or (None if use_key else studio_state.saved_cluster_password(host, username))
    try:
        info = ssh.connect(
            host=host,
            username=username,
            password=password or None,
            passphrase=req.passphrase or None,
            key_path=req.key_path or None,
            key_data=req.key_data or None,
            port=req.port,
            remote_repo_path=remote_root,
            remote_base_path=base_path,
            member_name=member,
            # RapidFOAM's own cases/, configs/ and stl/ belong in a member folder, not in the RapidWing install.
            auto_create_workspace=req.auto_create_workspace and bool(member),
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    studio_state.remote_rapidwing_root = remote_root
    # The client expands "~" and tokens, so keep the path it resolved.
    studio_state.remote_base_path = (info.get("remote_base_path") or base_path) if base_path else ""
    studio_state.member_name = member
    studio_state.existing_members = list(info.get("existing_members") or [])
    try:
        install_ok = _install_ok(ssh)
        if req.auto_create_workspace:
            _prepare_workspace(ssh)
    except Exception as exc:
        ssh.disconnect()
        raise HTTPException(
            status_code=400, detail=f"Can't create {studio_state.remote_workspace} on the cluster: {exc}"
        ) from exc
    studio_state.cluster_health = {
        "remote_host": info.get("remote_host") or host,
        "auth_mode": info.get("auth_mode") or ("key" if use_key else "password"),
        "workspace_ready": bool(info.get("workspace_ready")) if member else install_ok,
        "slurm_available": bool(info.get("slurm_available")),
        "openfoam_found": bool(info.get("openfoam_found")),
        "install_ok": install_ok,
    }
    studio_state.save_cluster_config(
        host=host,
        port=req.port,
        username=username,
        remote_rapidwing_root=remote_root,
        key_path=req.key_path or "",
        password=password,
        save_password=req.save_password,
        remote_base_path=studio_state.remote_base_path,
        member_name=member,
        auto_connect=req.auto_connect,
        profile_name=req.profile_name.strip(),
    )
    return _connection_info()


@router.post("/setup-key")
def setup_key() -> dict[str, Any]:
    """Create an SSH key for this computer, install it on the cluster, and log in with it from now on."""
    if not studio_state.ssh_connected:
        raise HTTPException(status_code=400, detail="Connect to the cluster first.")
    ssh = studio_state.get_ssh_client()
    cfg = studio_state.load_saved_cluster_config()
    try:
        res = ssh.setup_passwordless_key(studio_state.member_name)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    studio_state.cluster_health["auth_mode"] = "key"
    studio_state.save_cluster_config(
        host=ssh.host,
        port=ssh.port,
        username=ssh.username,
        remote_rapidwing_root=studio_state.remote_rapidwing_root,
        key_path=res["key_path"],
        save_password=False,
        remote_base_path=studio_state.remote_base_path,
        member_name=studio_state.member_name,
        auto_connect=cfg["auto_connect"],
        profile_name=cfg.get("profile_name") or "",
    )
    return {"key_path": res["key_path"], "display_path": res.get("display_path") or res["key_path"]}


@router.post("/auto-connect")
def auto_connect_cluster() -> dict[str, Any]:
    """Connect with the saved login when the Studio opens, unless the user unticked that option.

    Never an HTTP error: opening the Studio off campus or without VPN must stay quiet.
    """
    if studio_state.ssh_connected:
        return {**_connection_info(), "attempted": False}
    cfg = studio_state.load_saved_cluster_config()
    if not cfg["auto_connect"] or not cfg["ready"]:
        return {"connected": False, "attempted": False}
    try:
        return {**connect_cluster(ClusterConnectRequest(**cfg)), "attempted": True}
    except HTTPException as exc:
        return {"connected": False, "attempted": True, "reason": str(exc.detail)}


@router.post("/switch-member")
def switch_member(req: SwitchMemberRequest) -> dict[str, Any]:
    """Work in another member's folder, creating it if new. Blank selects the shared folder."""
    if not studio_state.ssh_connected:
        raise HTTPException(status_code=400, detail="Not connected to cluster SSH")
    member = _clean_member_name(req.member_name)
    if member and not studio_state.remote_base_path:
        raise HTTPException(status_code=400, detail="Connect with a team folder first")
    previous, studio_state.member_name = studio_state.member_name, member
    try:
        _prepare_workspace(studio_state.get_ssh_client())
    except Exception as exc:
        studio_state.member_name = previous
        raise HTTPException(status_code=400, detail=f"Can't open the folder of {member}: {exc}") from exc
    if member and member not in studio_state.existing_members:
        studio_state.existing_members = sorted([*studio_state.existing_members, member])
    health = studio_state.cluster_health
    health["workspace_ready"] = bool(member) or bool(health.get("install_ok"))
    studio_state.save_member_name(member)
    return _connection_info()


@router.post("/disconnect")
def disconnect_cluster() -> dict[str, Any]:
    if studio_state.ssh_connected:
        studio_state.get_ssh_client().disconnect()
    return {"connected": False}


def _job_work_dirs(ssh: Any) -> dict[str, str]:
    """Working directory of each queued or running job of the account, by job id."""
    rc, out, err = ssh.run_command(f"squeue -u {shlex.quote(ssh.username)} --noheader --format='%i|%Z'", timeout=15.0)
    if rc != 0:
        raise HTTPException(status_code=500, detail=f"squeue failed: {err.strip()}")
    return dict(ln.strip().split("|", 1) for ln in out.splitlines() if "|" in ln)


@router.post("/sync-code")
def sync_code() -> dict[str, Any]:
    """Bring the cluster's copy of RapidWing and RapidFOAM to this computer's version."""
    if not studio_state.ssh_connected:
        raise HTTPException(status_code=400, detail="Connect to Cluster SSH first")
    try:
        code_dir = ensure_remote_code(studio_state.get_ssh_client(), studio_state.remote_workspace)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Could not sync the code to the cluster: {exc}") from exc
    rw_sha, rf_sha = detect_repo_shas()
    return {"path": code_dir, "version": code_dir.rsplit("/", 1)[-1], "rapidwing": rw_sha, "rapidfoam": rf_sha}


@router.get("/queue")
def get_slurm_queue() -> dict[str, Any]:
    if not studio_state.ssh_connected:
        return {"connected": False, "jobs": []}
    ssh = studio_state.get_ssh_client()
    try:
        jobs = ssh.get_slurm_queue()
        # Members may share one cluster account, so say whose job each one is.
        dirs = _job_work_dirs(ssh) if jobs and studio_state.remote_base_path else {}
        for job in jobs:
            job["member"] = studio_state.job_owner(dirs.get(job["job_id"], ""))
            job["mine"] = not studio_state.remote_base_path or job["member"] == studio_state.member_name
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return {"connected": True, "jobs": jobs}


@router.post("/resources")
def get_cluster_resources(req: DesignPreviewRequest) -> dict[str, Any]:
    """Size of each job, use of the QoS limit, and free cores and memory per node.

    Also says whether one case of the open study would start now, and where. One SSH command.
    """
    if not studio_state.ssh_connected:
        return {"connected": False}
    ssh = studio_state.get_ssh_client()
    study, design, _constraints = _build_design_from_request(req)
    try:
        request = cluster_resources.case_request(design, study.cfd)
        command = cluster_resources.overview_command(ssh.username, request)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    rc, out, err = ssh.run_command(command, timeout=20.0)
    if rc != 0 and not out.strip():
        raise HTTPException(status_code=502, detail=(err or "SLURM query failed").strip()[:300])
    overview = cluster_resources.parse_overview(out, request)
    return {"connected": True, "study_name": study.study_name, **overview}


@router.get("/node-speeds")
def get_node_speeds() -> dict[str, Any]:
    """Measured solver speed per node in the member's cluster runs. Reads every solver log there."""
    if not studio_state.ssh_connected:
        return {"connected": False, "speeds": {}}
    ssh = studio_state.get_ssh_client()
    rc, out, err = ssh.run_command(
        f"{_remote_python(ssh)}"
        "import json\n"
        "from pathlib import Path\n"
        "from rapidwing.cfd.cluster_resources import node_speeds\n"
        f"print(json.dumps(node_speeds(Path({studio_state.remote_workspace + '/runs'!r}))))\n"
        "PY\n",
        timeout=60.0,
    )
    if rc != 0:
        raise HTTPException(status_code=502, detail=f"Could not read node speeds: {err.strip()[-300:]}")
    return {"connected": True, "speeds": json.loads(out.strip().splitlines()[-1])}


@router.post("/cancel-job")
def cancel_slurm_job(req: CancelJobRequest) -> dict[str, Any]:
    """Cancel a running or queued SLURM job via ``scancel``."""
    if not studio_state.ssh_connected:
        raise HTTPException(status_code=400, detail="Not connected to cluster SSH")
    jid = req.job_id.strip()
    if not jid.isdigit():
        raise HTTPException(status_code=400, detail=f"Invalid numeric SLURM job ID: {jid!r}")
    ssh = studio_state.get_ssh_client()
    if studio_state.remote_base_path:
        owner = studio_state.job_owner(_job_work_dirs(ssh).get(jid, ""))
        if owner is None:
            raise HTTPException(status_code=404, detail=f"Job {jid} is not in the queue any more")
        if owner != studio_state.member_name:
            whose = f"{owner}'s" if owner else "a shared-folder"
            raise HTTPException(status_code=403, detail=f"Job {jid} is {whose} job; switch member to cancel it")
    rc, out, err = ssh.run_command(f"scancel {shlex.quote(jid)}", timeout=15.0)
    if rc != 0:
        raise HTTPException(status_code=500, detail=f"scancel failed: {err.strip()}")
    return {"ok": True, "job_id": jid, "output": out.strip()}


@router.get("/tail-log")
def tail_remote_log(path: str, lines: int = 80) -> dict[str, Any]:
    """Tail a remote log file inside the member's workspace or the RapidWing install."""
    if not studio_state.ssh_connected:
        raise HTTPException(status_code=400, detail="Not connected to cluster SSH")
    workspace = studio_state.remote_workspace
    allowed = (f"{workspace}/", f"{studio_state.remote_rapidwing_root.rstrip('/')}/")
    target = path.strip()
    if not target.startswith(allowed):
        target = f"{workspace}/{target.lstrip('/')}"
    target = posixpath.normpath(target)
    if not target.startswith(allowed):  # climbed out with ".."
        raise HTTPException(status_code=400, detail=f"Path is outside {workspace}: {path!r}")
    n_lines = max(10, min(int(lines), 400))
    ssh = studio_state.get_ssh_client()
    rc, out, err = ssh.run_command(f"tail -n {n_lines} {shlex.quote(target)}", timeout=15.0)
    if rc != 0:
        raise HTTPException(status_code=404, detail=f"Could not read remote log: {err.strip()}")
    return {"path": target, "content": out}


@router.get("/remote-runs")
def list_remote_runs() -> dict[str, Any]:
    """Discover sweeps and optimization studies under the member's ``runs/``."""
    if not studio_state.ssh_connected:
        return {"connected": False, "runs": []}
    ssh = studio_state.get_ssh_client()
    cmd = (
        f"cd {shlex.quote(studio_state.remote_workspace)} && python3 - <<'PY'\n"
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
