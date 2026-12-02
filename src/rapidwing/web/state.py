"""Singleton server state for RapidWing Studio (SSH client, background jobs, workspace paths)."""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
STUDIES_DIR = REPO_ROOT / "studies"
RUNS_DIR = REPO_ROOT / "runs"
AIRFOILS_DIR = REPO_ROOT / "airfoils"
CLUSTER_CONFIG_FILE = REPO_ROOT / ".rapidwing_cluster.json"



def normalize_remote_path(path: str) -> str:
    """Return a cluster path in POSIX form (``/work/home/u/...``).

    The cluster is Linux, but the Studio runs on Windows, where ``str(Path(...))``
    turns the forward slashes of ``/work/home/u`` into backslashes. Remote ``cd``
    then fails and the Runs list silently shows no cluster studies.
    """
    p = str(path or "").strip().replace("\\", "/")
    while "//" in p:
        p = p.replace("//", "/")
    return p.rstrip("/") if p not in ("", "/") else p


@dataclass
class BackgroundJob:
    """Tracked background sweep or optimization job started from the Studio."""

    job_id: str
    kind: str                  # "sweep" | "optimize" | "remote_optimize" | "remote_sweep"
    study_name: str
    out_dir: str
    status: str = "running"    # "running" | "completed" | "failed" | "stopped"
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    message: str = ""
    remote_pid: str | None = None
    remote_log: str | None = None
    logs: list[str] = field(default_factory=list)
    stop_event: threading.Event = field(default_factory=threading.Event, repr=False)

    def append_log(self, line: str) -> None:
        self.logs.append(f"[{time.strftime('%H:%M:%S')}] {line}")
        if len(self.logs) > 200:
            self.logs = self.logs[-200:]

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "kind": self.kind,
            "study_name": self.study_name,
            "out_dir": self.out_dir,
            "status": self.status,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "message": self.message,
            "remote_pid": self.remote_pid,
            "remote_log": self.remote_log,
            "logs": list(self.logs[-50:]),
        }


class StudioState:
    """Shared process-wide state for RapidWing Web Studio."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._ssh: Any = None
        self.remote_rapidwing_root: str = ""
        self.jobs: dict[str, BackgroundJob] = {}
        self._job_counter = 0

    def get_ssh_client(self) -> Any:
        with self._lock:
            if self._ssh is None:
                from rapidfoam.web.ssh_client import ClusterSSHClient

                self._ssh = ClusterSSHClient()
            return self._ssh

    @property
    def ssh_connected(self) -> bool:
        with self._lock:
            return self._ssh is not None and bool(self._ssh.is_connected)

    def load_saved_cluster_config(self) -> dict[str, Any]:
        if CLUSTER_CONFIG_FILE.is_file():
            try:
                saved = json.loads(CLUSTER_CONFIG_FILE.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    if saved.get("remote_rapidwing_root"):
                        saved["remote_rapidwing_root"] = normalize_remote_path(saved["remote_rapidwing_root"])
                    return saved
            except Exception:
                pass
        try:
            from rapidfoam.web.state import get_saved_cluster_config

            rf_cfg = get_saved_cluster_config() or {}
            if rf_cfg:
                out = dict(rf_cfg)
                if "remote_repo_path" in out and not out.get("remote_rapidwing_root"):
                    out["remote_rapidwing_root"] = str(
                        PurePosixPath(normalize_remote_path(out["remote_repo_path"])).parent / "RapidWing"
                    )
                return out
        except Exception:
            pass
        return {
            "host": "escience0.sc.chula.ac.th",
            "port": 22,
            "username": "",
            "remote_rapidwing_root": "",
            "key_path": "",
        }

    def save_cluster_config(
        self,
        *,
        host: str,
        port: int,
        username: str,
        remote_rapidwing_root: str,
        key_path: str = "",
    ) -> None:
        payload = {
            "host": host,
            "port": port,
            "username": username,
            "remote_rapidwing_root": remote_rapidwing_root,
            "key_path": key_path,
        }
        try:
            CLUSTER_CONFIG_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except OSError:
            pass

    def register_job(self, *, kind: str, study_name: str, out_dir: str) -> BackgroundJob:
        with self._lock:
            self._job_counter += 1
            jid = f"{kind}_{int(time.time())}_{self._job_counter}"
            job = BackgroundJob(job_id=jid, kind=kind, study_name=study_name, out_dir=out_dir)
            self.jobs[jid] = job
            return job


studio_state = StudioState()
