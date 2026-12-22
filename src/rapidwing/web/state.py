"""Singleton server state for RapidWing Studio (SSH client, background jobs, workspace paths)."""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from rapidwing.web.credentials import (
    SECRET_KEYS,
    decode_password,
    encode_password,
    restrict_file_access,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
STUDIES_DIR = REPO_ROOT / "studies"
RUNS_DIR = REPO_ROOT / "runs"
AIRFOILS_DIR = REPO_ROOT / "airfoils"
CLUSTER_CONFIG_FILE = REPO_ROOT / ".rapidwing_cluster.json"



def normalize_member_name(name: str) -> str:
    """A member's folder name, by RapidFOAM's rule, so both Studios use the same folder."""
    from rapidfoam.web.ssh_client import normalize_member_name as rapidfoam_rule

    return rapidfoam_rule(name)


def discover_local_ssh_keys() -> list[dict[str, str]]:
    """Private keys in this computer's ``~/.ssh`` (paths and names only)."""
    from rapidfoam.web.ssh_client import discover_local_ssh

    return discover_local_ssh()["keys"]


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
        self.remote_rapidwing_root: str = ""  # the RapidWing install (code + .venv), shared by all members
        self.remote_base_path: str = ""  # team folder holding one folder per member
        self.member_name: str = ""
        self.existing_members: list[str] = []
        self.cluster_health: dict[str, Any] = {}  # what the last login found, for the dialog's badges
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

    @property
    def remote_workspace(self) -> str:
        """Cluster folder that holds this member's ``runs/`` and ``studies/``.

        ``<team folder>/<member>/RapidWing``, next to the member's RapidFOAM cases. Without a
        member it is the RapidWing install itself, where every run went before members existed.
        """
        if self.remote_base_path and self.member_name:
            from rapidfoam.web.ssh_client import resolve_remote_workspace

            member_dir = resolve_remote_workspace(
                username="", remote_base_path=self.remote_base_path, member_name=self.member_name
            )
            return f"{member_dir}/RapidWing"
        return self.remote_rapidwing_root.rstrip("/")

    def job_owner(self, work_dir: str) -> str | None:
        """Member whose folder a SLURM job runs in; ``""`` for a shared run, ``None`` if unknown."""
        path = work_dir.strip()
        if not path:
            return None
        root, base = self.remote_rapidwing_root.rstrip("/"), self.remote_base_path.rstrip("/")
        if (root and path.startswith(f"{root}/")) or not base or not path.startswith(f"{base}/"):
            return ""
        return path[len(base) + 1 :].split("/", 1)[0]

    @staticmethod
    def _read_own_cluster_file() -> dict[str, Any] | None:
        if CLUSTER_CONFIG_FILE.is_file():
            try:
                saved = json.loads(CLUSTER_CONFIG_FILE.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    return saved
            except Exception:
                pass
        return None

    @staticmethod
    def _read_rapidfoam_cluster_config() -> dict[str, Any] | None:
        try:
            from rapidfoam.web.state import get_saved_cluster_config

            rf_cfg = get_saved_cluster_config() or {}
            return dict(rf_cfg) if rf_cfg else None
        except Exception:
            return None

    def load_saved_cluster_config(self) -> dict[str, Any]:
        """Saved connection settings for the connect form. Never contains the password."""
        own = self._read_own_cluster_file()
        if own is not None:
            out = dict(own)
            if out.get("remote_rapidwing_root"):
                out["remote_rapidwing_root"] = normalize_remote_path(out["remote_rapidwing_root"])
        else:
            rf_cfg = self._read_rapidfoam_cluster_config()
            if rf_cfg:
                out = rf_cfg
                if "remote_repo_path" in out and not out.get("remote_rapidwing_root"):
                    out["remote_rapidwing_root"] = str(
                        PurePosixPath(normalize_remote_path(out["remote_repo_path"])).parent / "RapidWing"
                    )
            else:
                out = {
                    "host": "escience0.sc.chula.ac.th",
                    "port": 22,
                    "username": "",
                    "remote_rapidwing_root": "",
                    "key_path": "",
                }
        # Same team folder and member as RapidFOAM Studio, until RapidWing has its own answer.
        rf_same_host = self._read_rapidfoam_cluster_config() or {}
        if rf_same_host.get("host") != out.get("host"):
            rf_same_host = {}
        for key in ("remote_base_path", "member_name"):
            out.setdefault(key, rf_same_host.get(key) or "")
        out["auto_connect"] = bool(own.get("auto_connect", True)) if own else True
        out["has_saved_password"] = (
            self.saved_cluster_password(str(out.get("host", "")), str(out.get("username", ""))) is not None
        )
        # RapidFOAM's key for the same login works here too, when there is nothing else to log in with.
        rf_key = str(rf_same_host.get("key_path") or "")
        same_user = rf_same_host.get("username") == out.get("username")
        if rf_key and same_user and not out.get("key_path") and not out["has_saved_password"]:
            if Path(rf_key).expanduser().is_file():
                out["key_path"] = rf_key
        out["save_password"] = bool(out.get("save_password", True))
        # Auto-connect waits for a first login in this dialog: a member name taken from RapidFOAM
        # would otherwise quietly move the runs to another folder.
        out["ready"] = bool(own and "member_name" in own and (out["has_saved_password"] or own.get("key_path")))
        for key in SECRET_KEYS:
            out.pop(key, None)
        return out

    def saved_cluster_password(self, host: str, username: str) -> str | None:
        """The password saved for ``username@host``: RapidWing's own, else RapidFOAM's."""
        for cfg in (self._read_own_cluster_file(), self._read_rapidfoam_cluster_config()):
            if not cfg:
                continue
            if host and cfg.get("host") and cfg.get("host") != host:
                continue
            if username and cfg.get("username") and cfg.get("username") != username:
                continue
            password = decode_password(cfg)
            if password:
                return password
        return None

    def save_cluster_config(
        self,
        *,
        host: str,
        port: int,
        username: str,
        remote_rapidwing_root: str,
        key_path: str = "",
        password: str | None = None,
        save_password: bool = False,
        remote_base_path: str = "",
        member_name: str = "",
        auto_connect: bool = False,
        profile_name: str = "",
    ) -> None:
        """Persist the connection settings, and the password when ``save_password`` is set.

        The password is encrypted for the current Windows user (``credentials.py``).
        ``save_password=False`` removes any previously saved password.
        """
        payload: dict[str, Any] = {
            "host": host,
            "port": port,
            "username": username,
            "remote_rapidwing_root": remote_rapidwing_root,
            "key_path": key_path,
            "save_password": bool(save_password),
            "remote_base_path": remote_base_path,
            "member_name": member_name,
            "auto_connect": bool(auto_connect),
            "profile_name": profile_name,
        }
        if save_password and password:
            payload.update(encode_password(password))
        self._write_cluster_file(payload)

    def save_member_name(self, member_name: str) -> None:
        """Remember the selected member, leaving the rest of the saved connection as it is."""
        own = self._read_own_cluster_file()
        if own is not None:
            self._write_cluster_file({**own, "member_name": member_name})

    def save_cluster_profile(self, profile: dict[str, Any]) -> None:
        """Keep an imported cluster profile's connection settings, ahead of the first login with it."""
        own = self._read_own_cluster_file()
        if own is None:
            shown = self.load_saved_cluster_config()
            own = {k: v for k, v in shown.items() if k in ("host", "port", "username", "remote_rapidwing_root")}
        updated = {**own, **{k: v for k, v in profile.items() if v}}
        if any(updated.get(k) != own.get(k) for k in ("host", "username")):
            # The saved password belongs to the old login and must not be sent to another host.
            for key in SECRET_KEYS:
                updated.pop(key, None)
        self._write_cluster_file(updated)

    @staticmethod
    def _write_cluster_file(payload: dict[str, Any]) -> None:
        try:
            CLUSTER_CONFIG_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            restrict_file_access(CLUSTER_CONFIG_FILE)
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
