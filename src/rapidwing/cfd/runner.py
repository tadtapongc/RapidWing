"""Execution runners: LocalRunner, SlurmRunner (on-HPC), and SshSlurmRunner (via RapidFOAM SSH)."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class RunHandle:
    """Active job handle returned by ``CaseRunner.submit``."""

    case_dir: Path
    job_id: str
    backend: str
    attempts: int = 1
    remote_case_dir: str | None = None
    _proc: subprocess.Popen[str] | None = field(default=None, repr=False)


@dataclass
class RunResult:
    """Terminal state of a completed CFD case execution."""

    case_dir: Path
    job_id: str
    state: str            # "COMPLETED" | "FAILED" | "NODE_FAIL" | "CANCELLED" | "TIMEOUT"
    exit_code: int | None
    attempts: int
    message: str = ""


# Bulk a finished case keeps that nothing reads once its result is recorded: the mesh, the
# per-rank layer diagnostics and any leftover decomposed ranks. Results (postProcessing/, logs,
# case_config.json, monitor_status.json) and the small inputs (system/, 0/, triSurface STLs) stay.
PRUNABLE_CASE_PATHS = ("constant/polyMesh", "meshDiagnostics")
PRUNABLE_CASE_GLOBS = ("processor*",)


def prune_case_dir(case_dir: str | Path) -> list[str]:
    """Delete the mesh and other bulk files of a finished case, keeping its results.

    Only acts on a directory holding ``case_config.json`` (a RapidFOAM case), so a wrong path
    deletes nothing. Returns the paths removed, relative to ``case_dir``.
    """
    base = Path(case_dir)
    if not (base / "case_config.json").is_file():
        return []
    targets = [base / rel for rel in PRUNABLE_CASE_PATHS]
    for pattern in PRUNABLE_CASE_GLOBS:
        targets.extend(sorted(base.glob(pattern)))
    removed: list[str] = []
    for target in targets:
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target)
            removed.append(target.relative_to(base).as_posix())
    return removed


class CaseRunner(ABC):
    """Unified non-blocking interface for local, on-HPC SLURM, and remote SSH-SLURM execution."""

    @abstractmethod
    def submit(self, case_dir: str | Path) -> RunHandle:
        """Start execution for ``case_dir`` and return immediately."""

    @abstractmethod
    def poll(self, handle: RunHandle) -> RunResult | None:
        """Return ``RunResult`` if finished, or ``None`` if still queued/running."""

    @abstractmethod
    def cancel(self, handle: RunHandle) -> None:
        """Cancel a running or queued job."""

    def reattach(self, case_dir: str | Path, job_id: str) -> RunHandle | None:
        """Rebuild a handle for a job submitted by an earlier, interrupted process.

        Returns ``None`` when this backend cannot track jobs across processes; the
        caller should then evaluate ``case_dir`` as it stands.
        """
        return None

    def prune(self, handle: RunHandle) -> list[str]:
        """Delete a finished case's mesh and other bulk files where the case ran."""
        return prune_case_dir(handle.case_dir)

    def wait(self, handle: RunHandle, *, poll_interval_s: float = 15.0) -> RunResult:
        """Block until ``handle`` completes."""
        while True:
            res = self.poll(handle)
            if res is not None:
                return res
            time.sleep(poll_interval_s)

    def run(self, case_dir: str | Path, *, poll_interval_s: float = 15.0) -> RunResult:
        handle = self.submit(case_dir)
        return self.wait(handle, poll_interval_s=poll_interval_s)


class LocalRunner(CaseRunner):
    """Run RapidFOAM's ``Allrun`` script directly on the local machine."""

    def __init__(self, script_name: str = "Allrun") -> None:
        self.script_name = script_name

    def submit(self, case_dir: str | Path) -> RunHandle:
        cdir = Path(case_dir).resolve()
        script = cdir / self.script_name
        if not script.is_file():
            raise FileNotFoundError(f"Execution script not found: {script}")
        log_path = cdir / "log.rapidwing_local"
        log_file = open(log_path, "w", encoding="utf-8")
        proc = subprocess.Popen(
            ["bash", str(script)],
            cwd=str(cdir),
            stdout=log_file,
            stderr=subprocess.STDOUT,
            text=True,
        )
        return RunHandle(
            case_dir=cdir,
            job_id=str(proc.pid),
            backend="local",
            _proc=proc,
        )

    def poll(self, handle: RunHandle) -> RunResult | None:
        proc = handle._proc
        if proc is None:
            return RunResult(handle.case_dir, handle.job_id, "FAILED", -1, handle.attempts, "No process")
        rc = proc.poll()
        if rc is None:
            return None
        state = "COMPLETED" if rc == 0 else "FAILED"
        return RunResult(
            case_dir=handle.case_dir,
            job_id=handle.job_id,
            state=state,
            exit_code=rc,
            attempts=handle.attempts,
        )

    def cancel(self, handle: RunHandle) -> None:
        if handle._proc is not None and handle._proc.poll() is None:
            handle._proc.terminate()


_SBATCH_ID_RE = re.compile(r"Submitted batch job\s+(\d+)")
_RETRYABLE_SLURM_STATES = {"NODE_FAIL", "BOOT_FAIL", "PREEMPTED"}


_PYTHON_ENV_VARS = ("VIRTUAL_ENV", "PYTHONHOME", "PYTHONPATH")


def job_environment(
    environ: dict[str, str] | None = None,
    venv_dirs: list[str] | None = None,
) -> dict[str, str]:
    """Environment for ``sbatch``: the caller's, minus its Python virtualenv.

    sbatch exports the submitting shell's environment into the job. RapidFOAM's
    ``run.sh`` then runs ``module purge``, which unloads the Python module the
    venv's ``python3`` links against, so ``python3 ./convergence_monitor.py``
    dies with "libpython3.10.so.1.0: cannot open shared object file" and no run
    is ever checked for convergence or divergence. The monitor is stdlib-only
    and runs on the node's system ``python3``, so the venv (its ``bin`` on PATH,
    ``VIRTUAL_ENV``, ``PYTHONHOME``, ``PYTHONPATH``) is removed. Everything
    else, including the ``module`` shell function, is kept.
    """

    env = dict(os.environ if environ is None else environ)
    roots = [d for d in (venv_dirs or []) if d]
    if env.get("VIRTUAL_ENV"):
        roots.append(env["VIRTUAL_ENV"])
    if venv_dirs is None and sys.prefix != sys.base_prefix:
        roots.append(sys.prefix)
    for key in _PYTHON_ENV_VARS:
        env.pop(key, None)

    def _norm(p: str) -> str:
        return os.path.normpath(p).rstrip("/\\")

    venv_bins = {_norm(os.path.join(r, sub)) for r in roots for sub in ("bin", "Scripts")}
    if "PATH" in env:
        kept = [p for p in env["PATH"].split(os.pathsep) if p and _norm(p) not in venv_bins]
        env["PATH"] = os.pathsep.join(kept)
    return env


PENDING_SLURM_STATES = frozenset({"PENDING", "CONFIGURING"})


def active_slurm_jobs() -> dict[str, str] | None:
    """Map each of this user's queued or running SLURM job ids to its state.

    ``None`` means the queue could not be read (no SLURM here, or ``squeue`` failed), so a
    caller cannot tell a running case from a stopped one.
    """
    import getpass

    try:
        proc = subprocess.run(
            ["squeue", "-u", getpass.getuser(), "-h", "-o", "%i|%T"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    jobs: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        job_id, _, state = line.strip().partition("|")
        if job_id:
            jobs[job_id] = state.strip()
    return jobs


def sweep_trial_state(
    *,
    feasible: bool,
    status: str,
    job_id: str | None,
    active_jobs: dict[str, str] | None,
) -> str:
    """Display state for a sweep case, which has no store row to say whether it is still running.

    The SLURM queue decides first: a case whose job is queued or running is ``PENDING`` or
    ``RUNNING``, whatever its partial results look like (a run in progress is "incomplete").
    Otherwise a feasible case is ``COMPLETE`` and anything else ``CFD_FAILED``. Without a queue
    to ask (``active_jobs is None``), a case with no or partial data may still be running.
    """
    if active_jobs is not None and job_id and str(job_id) in active_jobs:
        return "PENDING" if active_jobs[str(job_id)] in PENDING_SLURM_STATES else "RUNNING"
    if feasible:
        return "COMPLETE"
    if active_jobs is None and status in ("no_data", "incomplete"):
        return "RUNNING"
    return "CFD_FAILED"


def _is_retryable_failure(state: str, exit_code: int | None) -> bool:
    """True for SLURM node failures or SIGILL (exit code 132 on non-AVX2 nodes)."""
    upper = state.upper().split()[0] if state else ""
    return upper in _RETRYABLE_SLURM_STATES or exit_code in (132, 4)


class SlurmRunner(CaseRunner):
    """Submit and poll SLURM jobs directly on an HPC head node (with auto NODE_FAIL/SIGILL retry)."""

    def __init__(
        self,
        *,
        script_name: str = "run.sh",
        exclude: str | list[str] | None = "cpu-dx360m4-[01-02]",
        max_node_fail_retries: int = 1,
    ) -> None:
        self.script_name = script_name
        self.exclude = ",".join(exclude) if isinstance(exclude, list) else exclude
        self.max_node_fail_retries = max_node_fail_retries

    def _sbatch_submit(self, case_dir: Path) -> str:
        script = case_dir / self.script_name
        if not script.is_file():
            raise FileNotFoundError(f"SLURM script not found: {script}")
        cmd = ["sbatch"]
        if self.exclude:
            cmd.extend(["--exclude", self.exclude])
        cmd.append(str(script.name))
        proc = subprocess.run(
            cmd,
            cwd=str(case_dir),
            capture_output=True,
            text=True,
            check=False,
            env=job_environment(),
        )
        if proc.returncode != 0:
            raise RuntimeError(f"sbatch failed in {case_dir}: {proc.stderr.strip()}")
        m = _SBATCH_ID_RE.search(proc.stdout)
        if not m:
            raise RuntimeError(f"Could not parse SLURM job ID from sbatch output: {proc.stdout!r}")
        return m.group(1)

    def submit(self, case_dir: str | Path) -> RunHandle:
        cdir = Path(case_dir).resolve()
        job_id = self._sbatch_submit(cdir)
        return RunHandle(case_dir=cdir, job_id=job_id, backend="slurm", attempts=1)

    def reattach(self, case_dir: str | Path, job_id: str) -> RunHandle:
        """SLURM job IDs outlive the submitting process, so polling can simply resume."""
        return RunHandle(case_dir=Path(case_dir).resolve(), job_id=str(job_id), backend="slurm")

    def _query_slurm_state(self, job_id: str) -> tuple[str, int | None]:
        sq = subprocess.run(
            ["squeue", "-j", job_id, "-h", "-o", "%T"],
            capture_output=True,
            text=True,
            check=False,
        )
        sq_state = sq.stdout.strip().splitlines()[0].strip() if sq.stdout.strip() else ""
        if sq_state in {"PENDING", "RUNNING", "CONFIGURING", "COMPLETING"}:
            return sq_state, None

        sa = subprocess.run(
            ["sacct", "-j", job_id, "--format=State,ExitCode", "-n", "-P", "-X"],
            capture_output=True,
            text=True,
            check=False,
        )
        for line in sa.stdout.splitlines():
            parts = line.strip().split("|")
            if len(parts) >= 2 and parts[0]:
                state = parts[0].strip()
                rc_str = parts[1].split(":")[0]
                rc = int(rc_str) if rc_str.isdigit() else None
                return state, rc
        return "COMPLETED", 0

    def poll(self, handle: RunHandle) -> RunResult | None:
        state, rc = self._query_slurm_state(handle.job_id)
        if state in {"PENDING", "RUNNING", "CONFIGURING", "COMPLETING"}:
            return None

        if _is_retryable_failure(state, rc) and handle.attempts <= self.max_node_fail_retries:
            handle.job_id = self._sbatch_submit(handle.case_dir)
            handle.attempts += 1
            return None

        return RunResult(
            case_dir=handle.case_dir,
            job_id=handle.job_id,
            state=state,
            exit_code=rc,
            attempts=handle.attempts,
        )

    def cancel(self, handle: RunHandle) -> None:
        subprocess.run(["scancel", handle.job_id], capture_output=True, text=True, check=False)


class SshSlurmRunner(CaseRunner):
    """Local workstation orchestrator -> remote HPC SLURM via RapidFOAM's ``ClusterSSHClient``."""

    def __init__(
        self,
        ssh_client: Any,
        *,
        remote_cases_root: str,
        script_name: str = "run.sh",
        exclude: str | list[str] | None = "cpu-dx360m4-[01-02]",
        max_node_fail_retries: int = 1,
    ) -> None:
        self.ssh = ssh_client
        self.remote_cases_root = remote_cases_root.rstrip("/")
        self.script_name = script_name
        self.exclude = ",".join(exclude) if isinstance(exclude, list) else exclude
        self.max_node_fail_retries = max_node_fail_retries

    def _upload_case_dir(self, local_dir: Path, remote_dir: str) -> None:
        self.ssh.ensure_remote_dir(remote_dir)
        for root, _dirs, files in os.walk(local_dir):
            rel = Path(root).relative_to(local_dir)
            r_sub = remote_dir if str(rel) == "." else f"{remote_dir}/{rel.as_posix()}"
            self.ssh.ensure_remote_dir(r_sub)
            for fname in files:
                self.ssh.upload_file(Path(root) / fname, f"{r_sub}/{fname}")

    def _remote_sbatch(self, remote_dir: str) -> str:
        excl = f" --exclude {shlex.quote(self.exclude)}" if self.exclude else ""
        cmd = f"cd {shlex.quote(remote_dir)} && sbatch{excl} {shlex.quote(self.script_name)}"
        rc, out, err = self.ssh.run_command(cmd)
        if rc != 0:
            raise RuntimeError(f"Remote sbatch failed ({rc}): {err.strip()}")
        m = _SBATCH_ID_RE.search(out)
        if not m:
            raise RuntimeError(f"Could not parse remote SLURM job ID from: {out!r}")
        return m.group(1)

    def submit(self, case_dir: str | Path) -> RunHandle:
        cdir = Path(case_dir).resolve()
        remote_dir = f"{self.remote_cases_root}/{cdir.name}"
        self._upload_case_dir(cdir, remote_dir)
        job_id = self._remote_sbatch(remote_dir)
        return RunHandle(
            case_dir=cdir,
            job_id=job_id,
            backend="ssh_slurm",
            attempts=1,
            remote_case_dir=remote_dir,
        )

    def reattach(self, case_dir: str | Path, job_id: str) -> RunHandle:
        """Resume polling a remote SLURM job (remote dir is derived exactly as in ``submit``)."""
        cdir = Path(case_dir).resolve()
        return RunHandle(
            case_dir=cdir,
            job_id=str(job_id),
            backend="ssh_slurm",
            remote_case_dir=f"{self.remote_cases_root}/{cdir.name}",
        )

    def _download_postproc(self, handle: RunHandle) -> None:
        """Fetch lightweight logs + postProcessing/ back to local ``case_dir``."""
        if not handle.remote_case_dir:
            return
        remote_post = f"{handle.remote_case_dir}/postProcessing"
        if self.ssh.remote_file_exists(remote_post):
            self.ssh.download_directory(remote_post, handle.case_dir / "postProcessing")
        for fname in (
            "monitor_status.json",
            "case_config.json",
            "log.checkMesh",
            "log.surfaceCheck",
            "log.simpleFoam",
            "log.convergenceMonitor",
        ):
            rpath = f"{handle.remote_case_dir}/{fname}"
            if self.ssh.remote_file_exists(rpath):
                text = self.ssh.read_remote_text(rpath)
                (handle.case_dir / fname).write_text(text, encoding="utf-8")

    def poll(self, handle: RunHandle) -> RunResult | None:
        rc_sq, out_sq, _ = self.ssh.run_command(f"squeue -j {shlex.quote(handle.job_id)} -h -o %T")
        sq_state = out_sq.strip().splitlines()[0].strip() if rc_sq == 0 and out_sq.strip() else ""
        if sq_state in {"PENDING", "RUNNING", "CONFIGURING", "COMPLETING"}:
            return None

        rc_sa, out_sa, _ = self.ssh.run_command(
            f"sacct -j {shlex.quote(handle.job_id)} --format=State,ExitCode -n -P -X"
        )
        state, exit_code = "COMPLETED", 0
        if rc_sa == 0:
            for line in out_sa.splitlines():
                parts = line.strip().split("|")
                if len(parts) >= 2 and parts[0]:
                    state = parts[0].strip()
                    rc_str = parts[1].split(":")[0]
                    exit_code = int(rc_str) if rc_str.isdigit() else None
                    break

        if _is_retryable_failure(state, exit_code) and handle.attempts <= self.max_node_fail_retries:
            if handle.remote_case_dir:
                handle.job_id = self._remote_sbatch(handle.remote_case_dir)
                handle.attempts += 1
                return None

        self._download_postproc(handle)
        return RunResult(
            case_dir=handle.case_dir,
            job_id=handle.job_id,
            state=state,
            exit_code=exit_code,
            attempts=handle.attempts,
        )

    def cancel(self, handle: RunHandle) -> None:
        self.ssh.run_command(f"scancel {shlex.quote(handle.job_id)}")

    def prune(self, handle: RunHandle) -> list[str]:
        """Delete the bulk of the remote case (the local copy holds only fetched results)."""
        if not handle.remote_case_dir:
            return []
        rels = [*PRUNABLE_CASE_PATHS, *PRUNABLE_CASE_GLOBS]
        cmd = (
            f"cd {shlex.quote(handle.remote_case_dir)} && test -f case_config.json && "
            f"rm -rf -- {' '.join(rels)}"
        )
        rc, _out, err = self.ssh.run_command(cmd)
        if rc != 0:
            raise RuntimeError(f"Remote prune failed ({rc}): {err.strip()}")
        return rels
