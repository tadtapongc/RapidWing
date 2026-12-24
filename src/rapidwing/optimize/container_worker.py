"""Entry point that runs *inside* the RapidWing Apptainer image (see ``optimize/container.py``).

Usage (normally built by ``ContainerEnv.command``)::

    python -m rapidwing.optimize.container_worker check torch botorch build123d
    python -m rapidwing.optimize.container_worker propose request.json response.json
    python -m rapidwing.optimize.container_worker export-step request.json

Requests are JSON files written by the host process. This module never starts a container
itself, so it cannot recurse.
"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from typing import Any


def _check(modules: list[str]) -> int:
    found: dict[str, str | None] = {}
    for name in modules:
        try:
            mod = importlib.import_module(name)
            found[name] = str(getattr(mod, "__version__", "unknown"))
        except Exception:  # any import failure means "missing"
            found[name] = None
    print(json.dumps(found))
    return 0


def _propose(req_path: str, resp_path: str) -> int:
    from rapidwing.optimize.driver import DesignSpaceCodec, _check_geometry_valid, build_proposer
    from rapidwing.optimize.store import TrialRecord
    from rapidwing.schema import StudyConfig

    req: dict[str, Any] = json.loads(Path(req_path).read_text(encoding="utf-8"))
    study = StudyConfig.from_dict(req["study"])
    codec = DesignSpaceCodec(study.design_space)
    history = [TrialRecord(**r) for r in req["history"]]
    running = [TrialRecord(**r) for r in req["running"]]
    proposer = build_proposer(req["sampler"], seed=int(req["seed"]))  # no container here: no recursion
    if req["sampler"] == "qlognehvi" and proposer.name != "qlognehvi":
        # build_proposer fell back because BoTorch cannot import here. The host would record these
        # trials as BoTorch ones, so refuse instead.
        print(f"BoTorch is not usable in this image (fell back to {proposer.name})", file=sys.stderr)
        return 3
    cands = proposer.propose(study, codec, history, running, int(req["n_candidates"]))
    finished = [t for t in history if t.state == "COMPLETE"]
    if not cands and finished:
        # The host built this design, so if it fails here the image is missing something (such as the
        # airfoil files). An empty answer would let the study carry on with Sobol designs only.
        ok, reason, _metrics = _check_geometry_valid(study, finished[-1].params)
        if not ok:
            print(f"a finished design cannot be built in this image: {reason}", file=sys.stderr)
            return 4
    Path(resp_path).write_text(
        json.dumps({"proposer": proposer.name, "candidates": cands}), encoding="utf-8"
    )
    return 0


def _export_step(req_path: str) -> int:
    from rapidwing.cad.step_exporter import export_wing_step
    from rapidwing.geometry.wing import build_wing_geometry
    from rapidwing.schema import StudyConfig

    req: dict[str, Any] = json.loads(Path(req_path).read_text(encoding="utf-8"))
    study = StudyConfig.from_dict(req["study"])
    geom = build_wing_geometry(study.build_design(req["params"], name=req["name"]))
    out = export_wing_step(geom, req["output"])
    print(out)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print(__doc__, file=sys.stderr)
        return 2
    cmd, rest = args[0], args[1:]
    if cmd == "check":
        return _check(rest)
    if cmd == "propose" and len(rest) == 2:
        return _propose(*rest)
    if cmd == "export-step" and len(rest) == 1:
        return _export_step(*rest)
    print(f"unknown or malformed command: {args!r}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
