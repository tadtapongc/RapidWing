# RapidWing

Parametric FSAE/FSG multi-element wing CAD generator + multi-objective CFD optimizer,
coupled to the sibling repo `../RapidFOAM` (OpenFOAM v2606). Read
`docs/KNOWLEDGE_BASE.md` for the architecture, data flow, conventions and recipes.
`README.md` covers user-facing usage.

## Environment (Windows dev machine)

- Use the project venv: `.venv\Scripts\python.exe` (Python 3.15). `rapidfoam` and
  `rapidwing` are installed editable in it.
- Optional extras (`.[bo]`, `.[hpc]`, `.[step]`, `.[2d]`) are **not** installed. Code
  must keep working without them (lazy imports and `*_available()` checks).
- OpenFOAM, SLURM and the cluster (`escience0`) are not available locally. For cluster
  work, use the `/slurm` skill.

## Commands

```powershell
.venv\Scripts\python.exe -m pytest                                   # full suite (no CFD needed)
.venv\Scripts\python.exe -m pytest tests/test_section.py -k slot_gap # one test
.venv\Scripts\python.exe -m ruff check src tests                     # CI lint gate (pip install -e ".[dev]")
.venv\Scripts\python.exe -m rapidwing.cli validate studies/rear_wing_3elem.json --set flap2.aoa_deg=58
.venv\Scripts\python.exe -m rapidwing.cli generate studies/rear_wing_3elem.json --out runs/tmp --build-case --fidelity fast
.venv\Scripts\python.exe -m rapidwing.web.app                        # Studio on http://127.0.0.1:8001
```

CI (`.github/workflows/ci.yml`) runs ruff and pytest: core-only on Python 3.10, and with
`.[hpc,web]` on Linux and Windows. RapidFOAM is pinned there by `RAPIDFOAM_REF`. Run ruff and
pytest locally before saying a change works. Locally, four tests skip because the Optuna,
BoTorch and build123d extras are missing; that is expected (CI runs the Optuna ones).
There is no type checker.

On the cluster, BoTorch and STEP export run in an Apptainer image (`container/README.md`,
`optimize/container.py`), selected by `--container` or `RAPIDWING_CONTAINER`. The image holds
libraries only; rebuild it (`.github/workflows/container.yml`) only when `container/` changes.

## Hard rules

- **RapidFOAM is read-only from here.** All coupling goes through `src/rapidwing/cfd/`
  (mainly `rapidfoam_adapter.py`). Don't edit `../RapidFOAM` to suit RapidWing unless asked.
- **`geometry/` and `cad/` stay pure NumPy/SciPy.** No RapidFOAM, torch, OCCT or gmsh
  imports there, because they must run on old CentOS 7 cluster nodes. (Only
  `cad/step_exporter.py` may import `build123d`, inside functions.)
- **Import boundaries are enforced** by `tests/test_architecture.py` (layers
  schema < geometry < cad < cfd < optimize < web/cli, RapidFOAM only via `cfd/`, optional
  extras imported lazily). Fix the dependency; never add entries to `KNOWN_DEBT`.
- **`WingGeometry` is the single source** for both the STL and STEP exports. Never build
  geometry separately in an exporter.
- **Config changes touch three places:** dataclass field, `from_dict`, `to_dict` in
  `schema.py`. CFD options must also be forwarded in `build_rapidfoam_config`.
- **Keep the CFD domain and base cell study-constant** (derived from `rules_box`, not from
  per-trial STLs), and keep `Aref = 1.0`. Changing either breaks comparability across trials.
- **SQLite store must stay `journal_mode=DELETE`** (NFS-safe). Never WAL. One writer per `study.db`.
- **Don't change feasibility thresholds or provenance hashing casually.** They decide which
  trials train the optimizer and which get re-run on resume.
- Coordinates: flow is −z, up is +y (downforce is −y), span is +x from the symmetry plane
  at x=0. Fields ending `_mm` are millimetres; other lengths are metres; angles are degrees.

## Conventions

- Python ≥ 3.10, `from __future__ import annotations`, type hints, frozen dataclasses for
  config, and a module docstring on every file.
- Web UI is vanilla JS in `src/rapidwing/web/static/` with no build step. Script load
  order in `index.html` matters (`app.js` last).
- Studio background jobs are daemon threads in `web/state.py`. Remote optimizations are
  launched detached over SSH.
- `runs/`, `.venv/` and `.rapidwing_cluster.json` are gitignored. Never commit them.
- Commit messages: short imperative summary line (e.g. "Add …", "Fix …", "Default …"),
  matching existing history.
- New behaviour gets a test in the matching `tests/test_*.py`. CFD is mocked through
  `OptimizationDriver(case_builder_fn=..., evaluator_fn=...)`.
