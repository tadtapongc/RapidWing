"""Send this computer's RapidWing and RapidFOAM code to the cluster, so both sides run one version.

Every cluster run is generated on the cluster. Instead of a checkout there that somebody has to keep
up to date, the Studio syncs its own source to ``<workspace>/.code/<hash>/`` when it connects and
before each launch. ``.code/current`` links to the latest version, for use in a terminal. The cluster
only provides the Python environment.

A version folder is never changed or deleted, because a running optimizer may still import from it.
"""

from __future__ import annotations

import gzip
import hashlib
import importlib.util
import io
import shlex
import tarfile
import tempfile
import uuid
from pathlib import Path
from typing import Any

from rapidwing.geometry.airfoil import DEFAULT_AIRFOIL_DIR
from rapidwing.optimize.store import REVISION_FILE, detect_repo_shas

_PACKAGE = Path(__file__).resolve().parents[1]

# Version last synced to each cluster folder, to skip the round trip.
_synced: dict[str, str] = {}


# The web front ends never run on the cluster, except RapidFOAM's SLURM helpers for node speeds.
_WEB_KEPT = {"rapidfoam/web/__init__.py", "rapidfoam/web/services/__init__.py", "rapidfoam/web/services/slurm.py"}


def _package_files(package: Path, prefix: str) -> dict[str, bytes]:
    """A package's modules by archive path."""
    out = {}
    for path in package.rglob("*.py"):
        rel = path.relative_to(package)
        if rel.parts[0] != "web" or f"{package.name}/{rel.as_posix()}" in _WEB_KEPT:
            out[f"{prefix}/{rel.as_posix()}"] = path.read_bytes().replace(b"\r\n", b"\n")
    return out


def source_files() -> dict[str, bytes]:
    """Everything the cluster needs, in the folder layout of the two checkouts."""
    spec = importlib.util.find_spec("rapidfoam")
    if spec is None or not spec.origin:
        raise RuntimeError("RapidFOAM is not installed on this computer")
    rw_sha, rf_sha = detect_repo_shas()
    files = {
        **_package_files(_PACKAGE, "RapidWing/src/rapidwing"),
        **_package_files(Path(spec.origin).parent, "RapidFOAM/src/rapidfoam"),
        # The copy has no git history, and trials record which commit produced them.
        f"RapidWing/{REVISION_FILE}": rw_sha.encode(),
        f"RapidFOAM/{REVISION_FILE}": rf_sha.encode(),
    }
    for path in DEFAULT_AIRFOIL_DIR.glob("*"):
        if path.is_file():
            files[f"RapidWing/airfoils/{path.name}"] = path.read_bytes().replace(b"\r\n", b"\n")
    return files


def _version(files: dict[str, bytes]) -> str:
    digest = hashlib.sha256()
    for name in sorted(files):
        digest.update(f"{name}\0{len(files[name])}\0".encode())
        digest.update(files[name])
    return digest.hexdigest()[:16]


def _archive(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as gz, tarfile.open(fileobj=gz, mode="w") as tar:
        for name in sorted(files):
            info = tarfile.TarInfo(name)
            info.size = len(files[name])
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(files[name]))
    return buf.getvalue()


def ensure_remote_code(ssh: Any, workspace: str) -> str:
    """Upload the current code unless that version is already there; return its cluster folder."""
    files = source_files()
    version = _version(files)
    code_dir = f"{workspace}/.code/{version}"
    place = f"{ssh.username}@{ssh.host}:{workspace}"
    if _synced.get(place) == version:
        return code_dir
    final = shlex.quote(code_dir)
    link = f"ln -sfn {version} {shlex.quote(f'{workspace}/.code/current')}"
    rc, _, _ = ssh.run_command(f"test -d {final} && {link}", timeout=15.0)
    if rc != 0:
        # Unpacked beside the target and renamed, so a broken upload never looks complete.
        part = f"{code_dir}.{uuid.uuid4().hex[:8]}"
        with tempfile.TemporaryDirectory(prefix="rw_code_") as td:
            local = Path(td) / "code.tar.gz"
            local.write_bytes(_archive(files))
            ssh.upload_file(local, f"{part}.tar.gz")
        tmp, arc = shlex.quote(part), shlex.quote(f"{part}.tar.gz")
        rc, _, err = ssh.run_command(
            f"mkdir {tmp} && tar -xzf {arc} -C {tmp} && {{ mv -T {tmp} {final} || rm -rf {tmp}; }}; "
            f"rm -f {arc}; test -d {final} && {link}",
            timeout=60.0,
        )
        if rc != 0:
            raise RuntimeError(f"Could not copy the RapidWing code to {code_dir}: {err.strip()}")
    _synced[place] = version
    return code_dir


def python_path(code_dir: str) -> str:
    """``PYTHONPATH`` for an uploaded version; it wins over packages installed in the environment."""
    return f"{code_dir}/RapidWing/src:{code_dir}/RapidFOAM/src"
