# Testing, CI and common tasks

_Updated: 2026-12-22 · Sources: `tests/`, `.github/workflows/`, `pyproject.toml`_

```powershell
.venv\Scripts\python.exe -m pytest
```

- RapidFOAM must be importable. In `.venv` it is installed editable from `../RapidFOAM`.
  Otherwise set `PYTHONPATH=src;..\RapidFOAM\src`.
- `pyproject.toml` sets `testpaths = ["tests"]` and `-q`.
- One test: `.venv\Scripts\python.exe -m pytest tests/test_section.py -k slot_gap`.
- No test runs OpenFOAM. CFD is mocked through `case_builder_fn`/`evaluator_fn`, and the
  adapter tests check generated config/case files only.
- Skips that depend on extras:
  - BoTorch proposer test (`.[bo]`)
  - Optuna proposer test (`.[hpc]`)
  - STL↔STEP Hausdorff parity (`.[step]`)
- `test_web_studio.py` calls the router functions directly (no HTTP client) and is skipped
  when FastAPI isn't installed (`.[web]`).
- **CI** (`.github/workflows/ci.yml`) runs on every push and PR to `main`:
  - `ruff check src tests container` (rules E/W/F/I/B, line length 120, as in RapidFOAM; B905 is off).
  - pytest on Linux with core only (Python 3.10, the cluster's version) to prove the optional
    extras really are optional, and with `.[hpc,web]` on Linux 3.10/3.14 and Windows 3.14 so the
    Optuna and Studio tests run. BoTorch, build123d and gmsh tests still skip in CI.
  - RapidFOAM is checked out as a sibling at the pinned commit `RAPIDFOAM_REF`. Bump it on
    purpose when RapidWing should follow a newer RapidFOAM.
- **Container image** (`.github/workflows/container.yml`): runs when `container/`,
  `optimize/container*.py` or the workflow change. Builds the image, runs
  `container/smoke_test.py` inside it (imports, a real BoTorch proposal, a STEP export), and
  pushes `:latest` (main), `:pr-N` and `:sha-…` to `ghcr.io/tadtapongc/rapidwing-env`. This is
  the only place BoTorch and build123d are exercised automatically.
- There is no type checker.
- `test_architecture.py` enforces the import rules from AGENTS.md (layers, cluster-safe
  `geometry`/`cad`, RapidFOAM only via `cfd/`, lazy optional extras, web stack only in `web/`).
  Existing exceptions are listed in its `KNOWN_DEBT` with a reason; fixing one means deleting
  its entry (a stale entry fails the test).

| File | Covers |
| :--- | :--- |
| `test_airfoil.py` | `.dat` parsing, B-spline fit, morphing, TE closure, LE radius, CST |
| `test_section.py` | slot-gap bisection, overlap, `auto_pack`, collision-free layout |
| `test_constraints.py` | each gate rule (collision, gap, TE, spar, Gurney, endplate, boxes, keep-outs) |
| `test_stl_builder.py` | watertightness, volume, combined planar-trimmed STL |
| `test_stl_step_parity.py` | STEP vs STL Hausdorff < 0.1 mm (needs build123d) |
| `test_rapidfoam_adapter.py` | config building, domain/base cell, case generation, evaluator stats |
| `test_optimizer.py` | store, provenance dedupe, async driver with mock CFD, proposers |
| `test_phase3.py` | front wing stations/footplate, multipoint, 2D screen and bound lifting |
| `test_architecture.py` | import boundaries and optional-extra laziness (AST scan of `src/`) |
| `test_web_studio.py` | Studio router functions (preview, STL/zip, CFD plan, runs), the local-only guard, the static front-end contract |
| `test_golden_config.py` | the generated RapidFOAM config for the example studies against `tests/golden/` |
| `test_container.py` | `StudyConfig` JSON round trip, `ContainerEnv` command/resolve, `ContainerProposer` and STEP export through a real subprocess (this interpreter stands in for the image), loud failures, Sobol fallback labelling |

## Golden files

`tests/golden/` pins the RapidFOAM config that the example studies produce. A diff there is a
behaviour decision: it changes what every trial solves. Say so, regenerate on purpose
(`python -m tests.golden.regenerate`), and show the diff. Never regenerate just to make a test pass.

## Common tasks

**Add a new design variable**
1. Make `StudyConfig.build_design` read the key from `resolved` and apply it to the
   `ElementSpec`, `WingDesign` or `StationSpec`.
2. If it changes geometry, handle it in `geometry/section.py` or `geometry/wing.py`.
3. Add it to a study's `design_space`. The codec and proposers pick it up automatically.
4. Add a test in `test_section.py` or `test_constraints.py`.

**Add a constraint**
1. Add the threshold to `ConstraintConfig`. Update **`from_dict` and `to_dict`** as well as
   the field itself.
2. Add a check in `validate_wing_geometry` that appends a `ConstraintViolation(code, message,
   margin)`, with margin > 0 meaning violated.
3. Add pass and fail tests in `tests/test_constraints.py`.

**Expose a new RapidFOAM option**
1. Add it to `CfdConfig` (field, `from_dict`, `to_dict`).
2. Forward it in `build_rapidfoam_config`. Don't touch RapidFOAM itself: the adapter is the seam.
3. If the Studio should edit it, add the control in `static/js/cfd_setup.js` and check
   `routers/cfd.py` / `designer.py`.
4. Add a test in `tests/test_rapidfoam_adapter.py`.

**Add an airfoil**
- Drop `<name>.dat` (Selig or Lednicer format) into `airfoils/` and reference it by its stem.
- The Studio can also upload one through `POST /api/airfoils/upload`.

**Add a Studio endpoint or UI feature**
- Add a route to the matching router under `web/routers/`, using pydantic request models
  like the existing ones.
- Write the JS in the matching `static/js/*.js` and follow the UI rules on [RapidWing Studio](studio.md).
  No bundler is needed; the server sends no-cache headers.
- Add an API test in `tests/test_web_studio.py`.

**Fix a bug**
- Reproduce it with `rapidwing validate`/`generate` on a study plus `--set` overrides.
- Write a failing test, fix it, and run the full suite.

**Release**
- There is no release process. The version is `0.1.0` in `pyproject.toml` and
  `rapidwing/__init__.py`. Users install editable from git.
