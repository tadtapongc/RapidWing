# AGENTS.md — RapidWing

Instructions for AI coding agents.

Parametric FSAE/FSG multi-element wing CAD generator and multi-objective CFD optimizer, coupled
to the sibling repo `../RapidFOAM` (OpenFOAM v2606). One wing design becomes STL/STEP, a RapidFOAM
case, a SLURM job and a row in `study.db`; **RapidWing Studio** (FastAPI + vanilla JS) drives it.

Read as needed:

1. [wiki/AGENTS.md](wiki/AGENTS.md) and [wiki/index.md](wiki/index.md) — compiled project
   knowledge: architecture, module contracts, domain conventions, Studio, testing. Read the
   relevant page before changing a module.
2. [README.md](README.md) — user docs.
3. [CHANGELOG.md](CHANGELOG.md) `[Unreleased]` — what changed recently.
4. [container/README.md](container/README.md) — the Apptainer image for BoTorch and STEP export.

Live session state is outside git in dated handoffs: `.handoffs/YYYY-MM-DD-<topic>.md`. Before
starting, read the most recently modified one (if present), then check the current branch, jobs and
remote state before acting on it.

## Commands (Windows dev box; use the project venv)

```powershell
.venv\Scripts\python.exe -m pytest                                   # full suite (no CFD needed)
.venv\Scripts\python.exe -m pytest tests/test_section.py -k slot_gap # one test
.venv\Scripts\python.exe -m ruff check src tests                     # CI lint gate
.venv\Scripts\python.exe -m tests.golden.regenerate                  # ONLY after an intended config change
.venv\Scripts\python.exe -m rapidwing.cli validate studies/rear_wing_3elem.json --set flap2.aoa_deg=58
.venv\Scripts\python.exe -m rapidwing.cli generate studies/rear_wing_3elem.json --out runs/tmp --build-case --fidelity fast
.venv\Scripts\python.exe -m rapidwing.web.app                        # Studio on http://127.0.0.1:8001
```

- The extras `.[bo]`, `.[hpc]`, `.[step]` and `.[2d]` are not installed here, so their tests skip.
  Code must keep working without them (lazy imports and `*_available()` checks).
- OpenFOAM, SLURM and the cluster (`escience0`) are not available locally. For cluster work, use
  the `/slurm` skill.

## Rules

- **RapidFOAM is read-only from here.** All coupling goes through `src/rapidwing/cfd/` (mainly
  `rapidfoam_adapter.py`). Don't edit `../RapidFOAM` to suit RapidWing unless asked.
- **`geometry/` and `cad/` stay pure NumPy/SciPy**, because they run on old CentOS 7 cluster
  nodes. Only `cad/step_exporter.py` may import `build123d`, inside functions.
- **Import boundaries** (`tests/test_architecture.py`): schema < geometry < cad < cfd < optimize <
  web/cli. Fix the dependency; never add entries to `KNOWN_DEBT`.
- **Single sources of truth**: `WingGeometry` for both STL and STEP (never build geometry in an
  exporter); `build_rapidfoam_config` for CFD options; `evaluate_trial` for whether a trial counts.
- **Config changes touch three places** in `schema.py`: field, `from_dict`, `to_dict`. CFD options
  are also forwarded in `build_rapidfoam_config`.
- **Golden files** (`tests/golden/`) pin the generated RapidFOAM config. A golden diff is a
  behaviour decision: say so, regenerate deliberately, and show the diff — never regenerate just
  to make a test pass.
- **Trials must stay comparable**: the CFD domain and base cell are study-constant (derived from
  `rules_box`, not from each trial's STLs) and `Aref = 1.0`. Don't change feasibility thresholds or
  provenance hashing casually; they decide which trials train the optimizer and which re-run.
- **`study.db` stays `journal_mode=DELETE`** (NFS-safe, never WAL), with one writer.
- **Studio**: local-only guard, `_check_run_name` and `shlex.quote` for remote paths, no CDN
  scripts, `esc()` before `innerHTML`, `showConfirmDialog()` instead of native dialogs, dark theme
  only. Details: [wiki/pages/studio.md](wiki/pages/studio.md).
- New behaviour and every bug fix get a test in the matching `tests/test_*.py`. CFD is mocked
  through `OptimizationDriver(case_builder_fn=..., evaluator_fn=...)`.

## Conventions

- Flow is `-z`, up is `+y` (downforce `-y`), span is `+x` from the symmetry plane at `x = 0`.
  Fields ending `_mm` are millimetres, other lengths metres, angles degrees. More:
  [wiki/pages/domain-conventions.md](wiki/pages/domain-conventions.md).
- Python ≥ 3.10, `from __future__ import annotations`, type hints, frozen dataclasses for config,
  a module docstring on every file. Ruff: E/W/F/I/B, line length 120.
- The Studio front end has no build step. `ui.js` loads first and `app.js` last.
- CI pins RapidFOAM with `RAPIDFOAM_REF`; bump it on purpose.
- Commit messages: short imperative summary ("Add …", "Fix …", "Default …").

## Working agreements

- Commit and push only when the owner asks.
- Never commit `runs/`, `.venv/`, `.handoffs/`, `.rapidwing_cluster.json` or secrets.
- Ask before cancelling cluster jobs, deleting runs, or expensive submissions.
- Report honestly: say what was verified (tests, dry run, Studio check) and what was not (real
  meshes and solves run on the cluster).
- User-visible changes get a line in CHANGELOG `[Unreleased]`.
