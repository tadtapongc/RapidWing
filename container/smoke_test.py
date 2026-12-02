"""Check that the RapidWing image can do the two jobs RapidWing sends it.

Run it *inside* the image with RapidWing's ``src`` on ``PYTHONPATH``, the way
``ContainerEnv`` does::

    docker run --rm -v "$PWD:/rw" -e PYTHONPATH=/rw/src IMAGE python3 /rw/container/smoke_test.py
    apptainer exec --cleanenv --env PYTHONPATH=$PWD/src --bind $PWD IMAGE python3 container/smoke_test.py

It goes through the same host-side code as a real study (``ContainerProposer``,
``export_step_in_container``), with "the container" being this interpreter, and checks:

1. the libraries import and report their versions;
2. BoTorch qLogNEHVI proposes in-bounds candidates (no silent fallback);
3. a STEP assembly is written for the example study's baseline design.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Sequence

ROOT = Path(__file__).resolve().parents[1]
STUDY = ROOT / "studies" / "rear_wing_3elem.json"
MODULES = ["numpy", "scipy", "torch", "gpytorch", "botorch", "optuna", "gmsh", "OCP", "build123d"]


def main() -> int:
    from rapidwing.optimize.container import ContainerEnv, export_step_in_container
    from rapidwing.optimize.driver import ContainerProposer, DesignSpaceCodec
    from rapidwing.optimize.store import TrialRecord
    from rapidwing.schema import StudyConfig

    class _ThisInterpreter(ContainerEnv):
        def command(self, args: Sequence[str], *, binds: Sequence[str] = ()) -> list[str]:
            return [sys.executable, *args]

    env = _ThisInterpreter(image="(this image)")
    versions = env.available_modules(MODULES)
    print(json.dumps(versions, indent=1))
    missing = [m for m, v in versions.items() if not v]
    if missing:
        print(f"FAIL: cannot import {', '.join(missing)}", file=sys.stderr)
        return 1

    study = StudyConfig.from_json(STUDY)
    codec = DesignSpaceCodec(study.design_space)
    history = []
    for i in range(10):
        u = [((i * 7 + j * 3) % 11 + 0.5) / 11 for j in range(codec.dim)]
        history.append(TrialRecord(
            trial_id=i + 1, study_name=study.study_name, stage="explore", fidelity="fast",
            state="COMPLETE", sampler="sobol", params=codec.decode(u), design_hash=f"d{i}",
            provenance_hash=f"p{i}", feasible=True, downforce_N=150.0 + 9.0 * i - (i % 3) * 7.0,
            drag_N=60.0 + 2.5 * i + (i % 4), downforce_sem_N=1.0, drag_sem_N=0.4,
        ))
    cands = ContainerProposer(env, "qlognehvi", seed=1).propose(study, codec, history, [], n_candidates=2)
    for c in cands:
        out = [k for k, (lo, hi) in study.design_space.items() if not lo - 1e-9 <= c[k] <= hi + 1e-9]
        if set(c) != set(codec.keys) or out:
            print(f"FAIL: bad candidate {c}", file=sys.stderr)
            return 1
    print(f"BoTorch qLogNEHVI proposed {len(cands)} in-bounds candidate(s)")

    with tempfile.TemporaryDirectory() as td:
        step = export_step_in_container(env, study, {}, "smoke", Path(td) / "smoke.step")
        size = step.stat().st_size
    if size < 10_000:
        print(f"FAIL: STEP file is only {size} bytes", file=sys.stderr)
        return 1
    print(f"STEP export wrote {size / 1e6:.2f} MB")
    print("OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
