"""Run the RapidWing steps that need modern libraries inside an Apptainer image.

The cluster runs CentOS 7 (glibc 2.17), which caps torch at 2.6 and cannot install the OCP
CAD kernel behind build123d at all. An Apptainer image built on a current Debian (see
``container/Dockerfile``) carries its own glibc, so those libraries work there.

Only the steps that need them run in the image, as short subprocesses: the BoTorch proposer
and SolidWorks STEP export. Orchestration stays native, because SLURM's ``sbatch`` is not
available inside the image and the NFS-safe SQLite store is written by one host process.

The image holds third-party libraries only. RapidWing and RapidFOAM are mounted from the
host checkouts through ``PYTHONPATH``, and the airfoil files next to them, so code changes need
no image rebuild.

Select an image with ``--container PATH`` or the ``RAPIDWING_CONTAINER`` environment
variable. ``RAPIDWING_APPTAINER`` names the ``apptainer`` executable when it is not on ``PATH``
(on the eScience cluster, login node frontend-01 lacks it: use
``/work/utils/apptainer/app/bin/apptainer``).

``PATH`` is a ``.sif`` file or, faster on this cluster, an unpacked sandbox directory
(``apptainer build --sandbox``): without squashfuse, every run of a ``.sif`` unpacks the
whole image first (measured: 67 s per call against 2 s from a sandbox).
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Sequence

from rapidwing.geometry.airfoil import DEFAULT_AIRFOIL_DIR

if TYPE_CHECKING:
    from rapidwing.optimize.store import TrialRecord
    from rapidwing.schema import StudyConfig

log = logging.getLogger(__name__)

ENV_VAR = "RAPIDWING_CONTAINER"
APPTAINER_ENV_VAR = "RAPIDWING_APPTAINER"
WORKER = "rapidwing.optimize.container_worker"


class ContainerError(RuntimeError):
    """A command inside the container failed or could not start."""


def _package_src_dir(module_name: str) -> str | None:
    """Return the directory to put on ``PYTHONPATH`` for an importable package, if any."""
    try:
        mod = __import__(module_name)
    except ImportError:
        return None
    return str(Path(mod.__file__).resolve().parents[1])


@dataclass(frozen=True)
class ContainerEnv:
    """An Apptainer image plus how to call Python inside it."""

    image: str
    apptainer: str = "apptainer"
    python: str = "python3"

    @classmethod
    def resolve(cls, value: str | None = None) -> ContainerEnv | None:
        """Use ``value`` (e.g. ``--container``), else ``$RAPIDWING_CONTAINER``, else no container.

        The executable is ``$RAPIDWING_APPTAINER`` if set, else ``apptainer`` from ``PATH``.
        """
        image = (value or os.environ.get(ENV_VAR) or "").strip()
        if not image:
            return None
        if image.lower().endswith(".sif"):
            log.warning(
                "Container %s is a .sif file. Without squashfuse (as on the eScience cluster) Apptainer "
                "unpacks the whole image on every call; unpack it once with `apptainer build --sandbox "
                "DIR %s` and use DIR instead.", image, image,
            )
        apptainer = os.environ.get(APPTAINER_ENV_VAR, "").strip() or "apptainer"
        return cls(image=image, apptainer=apptainer)

    def source_dirs(self) -> list[str]:
        """Host directories holding the rapidwing and rapidfoam packages (mounted into the image)."""
        dirs = [d for d in (_package_src_dir("rapidwing"), _package_src_dir("rapidfoam")) if d]
        return list(dict.fromkeys(dirs))

    def command(self, args: Sequence[str], *, binds: Sequence[str] = ()) -> list[str]:
        """Full argv to run ``python <args>`` in the image.

        ``--cleanenv`` keeps the host's module environment (``LD_LIBRARY_PATH`` from GCCcore,
        ``PYTHONPATH``) out of the image, where it would load host libraries into a newer
        glibc. Only ``PYTHONPATH`` for the mounted sources is passed in. The airfoil files are
        outside ``src/``, so they are mounted too: without them no design can be built.
        """
        src = self.source_dirs()
        cmd = [self.apptainer, "exec", "--cleanenv", "--env", "PYTHONPATH=" + ":".join(src)]
        for b in dict.fromkeys([*src, str(DEFAULT_AIRFOIL_DIR), *binds]):
            cmd += ["--bind", b]
        return [*cmd, self.image, self.python, *args]

    def run(self, args: Sequence[str], *, binds: Sequence[str] = (), timeout_s: float = 1800.0) -> str:
        """Run ``python <args>`` in the image and return its stdout; raise ``ContainerError`` on failure."""
        cmd = self.command(args, binds=binds)
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s)
        except (OSError, subprocess.TimeoutExpired) as exc:
            hint = f" (set {APPTAINER_ENV_VAR} to the apptainer executable)" if isinstance(exc, OSError) else ""
            raise ContainerError(f"could not run {cmd[0]!r} for {self.image}: {exc}{hint}") from exc
        if proc.returncode != 0:
            tail = "\n".join((proc.stderr or proc.stdout).strip().splitlines()[-15:])
            raise ContainerError(f"container command failed (exit {proc.returncode}): {' '.join(args)}\n{tail}")
        return proc.stdout

    def available_modules(self, modules: Sequence[str]) -> dict[str, str | None]:
        """Import ``modules`` in the image; map each to its version, or ``None`` if it cannot import."""
        out = self.run(["-m", WORKER, "check", *modules], timeout_s=300.0)
        return json.loads(out.strip().splitlines()[-1])

    def has_modules(self, modules: Sequence[str]) -> bool:
        try:
            found = self.available_modules(modules)
        except (ContainerError, ValueError) as exc:
            log.warning("Container %s unusable: %s", self.image, exc)
            return False
        missing = [m for m in modules if not found.get(m)]
        if missing:
            log.warning("Container %s lacks %s", self.image, ", ".join(missing))
        return not missing


def record_to_json(rec: TrialRecord) -> dict[str, Any]:
    """JSON-ready form of a trial row; ``TrialRecord(**d)`` rebuilds it."""
    return dataclasses.asdict(rec)


def export_step_in_container(
    env: ContainerEnv,
    study: StudyConfig,
    params: dict[str, float],
    name: str,
    output_path: str | Path,
) -> Path:
    """Build the design from ``params`` and write its STEP assembly using build123d in the image."""
    out = Path(output_path).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    request = {"study": study.to_dict(), "params": params, "name": name, "output": str(out)}
    with tempfile.TemporaryDirectory(prefix="rw-step-") as td:
        req_path = Path(td) / "request.json"
        req_path.write_text(json.dumps(request), encoding="utf-8")
        env.run(["-m", WORKER, "export-step", str(req_path)], binds=[td, str(out.parent)])
    if not out.is_file():
        raise ContainerError(f"STEP export in {env.image} reported success but wrote no {out}")
    return out
