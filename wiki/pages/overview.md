# Project overview

_Updated: 2026-12-24 · Sources: `README.md`, `src/rapidwing/cli.py`, `src/rapidwing/web/app.py`_

RapidWing generates parametric **Formula Student (FSAE/FSG) multi-element wings** (rear wings
and ground-effect front wings), turns each design into watertight CAD, runs it through
**RapidFOAM** (the sibling OpenFOAM v2606 automation repo at `../RapidFOAM`), and drives a
**multi-objective optimizer** (maximize downforce, minimize drag).

Users: the Rapidamente Formula Student aero team. Designs run on a workstation and on the
CU HPC `escience0` SLURM cluster.

Entry points:

| Entry point | Where | What it does |
| :--- | :--- | :--- |
| `rapidwing <cmd>` | `src/rapidwing/cli.py` | `validate`, `generate`, `sweep`, `export`, `optimize`, `report`, `screen2d`, `studio` |
| `python -m rapidwing.web.app` | `src/rapidwing/web/app.py` | RapidWing Studio (FastAPI + static UI) on `127.0.0.1:8001` |
| `run_app.bat` / `run_app.sh` | repo root | Creates `.venv`, installs `../RapidFOAM` + `.[web]`, launches Studio |
| Python API | `rapidwing.*` | `StudyConfig`, `build_wing_geometry`, `validate_wing_geometry`, `export_wing_stls`, `OptimizationDriver`, … |

## Repository map

```text
RapidWing/
├── airfoils/            # curated .dat library (s1223, e423, ch10, fx74cl5140, goe417a, naca0012)
├── studies/             # example study configs: rear_wing_3elem.json, rear_wing_3elem_chord.json, front_wing_ground.json
├── runs/                # gitignored workspaces (trial dirs, study.db, reports)
├── tests/               # pytest suite (no CFD needed; RapidFOAM must be importable)
├── container/           # Apptainer image for BoTorch and STEP export on the cluster
├── wiki/                # this wiki
├── docs/screenshots/    # Studio pictures for the README
├── run_app.bat/.sh      # one-click Studio launchers
└── src/rapidwing/
    ├── schema.py        # all config/geometry dataclasses + StudyConfig.build_design()
    ├── cli.py           # argparse CLI
    ├── geometry/        # airfoil → 2D section layout → 3D WingGeometry → constraint gate
    ├── cad/             # pure-NumPy STL builder, optional build123d STEP exporter
    ├── cfd/             # RapidFOAM adapter, runners, evaluator, 2D pre-screener
    ├── optimize/        # SQLite store, proposers/driver, objectives, report
    └── web/             # FastAPI app, routers, StudioState, static/ (vanilla JS UI)
```

Ignored local files worth knowing: `.venv/`, `runs/`, `.rapidwing_cluster.json` (saved
Studio SSH settings, written by `web/state.py`).
