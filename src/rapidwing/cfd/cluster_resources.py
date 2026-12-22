"""Free cluster capacity for the Studio's Cluster & jobs tab, read by RapidFOAM's SLURM service.

RapidFOAM owns the ``squeue``/``scontrol``/``sacctmgr`` command and its parser; this module only
translates a RapidWing design into the request RapidFOAM would submit, and finds RapidWing's runs.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any

from rapidwing.cfd.rapidfoam_adapter import build_rapidfoam_config
from rapidwing.schema import CfdConfig, WingDesign

MIN_RUNS_PER_NODE = 3  # fewer runs say too little about a node's speed


def case_request(design: WingDesign, cfd_cfg: CfdConfig) -> dict[str, Any]:
    """Cores, memory and node limits that one explore-fidelity case of this design asks SLURM for."""
    from rapidfoam.web.services import slurm

    return slurm.case_request(build_rapidfoam_config(design, cfd_cfg))


def overview_command(user: str, request: dict[str, Any]) -> str:
    """The one remote command :func:`parse_overview` reads. Raises ``ValueError`` on unsafe names."""
    from rapidfoam.web.services import slurm

    return slurm.overview_command(user, request["qos"], request["partition"])


def parse_overview(text: str, request: dict[str, Any], runs_dir: Path) -> dict[str, Any]:
    """Jobs, QoS usage and nodes, each node with its measured speed in this computer's runs."""
    from rapidfoam.web.services import slurm

    overview = slurm.parse_overview(text, request)
    speeds = node_speeds(runs_dir)
    for node in overview["nodes"]:
        node["speed"] = speeds.get(node["name"])
    return overview


def node_speeds(runs_dir: Path) -> dict[str, dict[str, Any]]:
    """Solver cost per node over all local runs, and how much slower each node is than the fastest."""
    from rapidfoam.web.services import slurm

    samples: dict[str, list[tuple[float, int]]] = defaultdict(list)
    for run in sorted(p for p in Path(runs_dir).glob("*") if p.is_dir()):
        # Single cases, grid studies and sweeps sit in the run folder, optimizer trials in trials/.
        for folder in (run, run / "trials"):
            for name, speed in slurm.node_speeds(folder, min_runs=1).items():
                samples[name].append((speed["core_us"], speed["runs"]))
    out: dict[str, dict[str, Any]] = {}
    for name, values in samples.items():
        runs = sum(n for _, n in values)
        if runs >= MIN_RUNS_PER_NODE:
            out[name] = {"core_us": round(sum(us * n for us, n in values) / runs, 1), "runs": runs}
    fastest = min((v["core_us"] for v in out.values()), default=1.0)
    for v in out.values():
        v["relative"] = round(v["core_us"] / fastest, 2)
    return out
