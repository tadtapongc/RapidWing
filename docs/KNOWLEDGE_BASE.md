# RapidWing — Developer Knowledge Base

This file explains how RapidWing is built and how to change it safely. Everything here was
checked against the code. For user-facing usage (install, CLI walkthrough, report outputs)
see [README.md](../README.md).

---

## 1. What it is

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

---

## 2. Repository map

```text
RapidWing/
├── airfoils/            # curated .dat library (s1223, e423, ch10, fx74cl5140, goe417a, naca0012)
├── studies/             # example study configs: rear_wing_3elem.json, front_wing_ground.json
├── runs/                # gitignored workspaces (trial dirs, study.db, reports)
├── tests/               # pytest suite (no CFD needed; RapidFOAM must be importable)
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

---

## 3. Architecture

### 3.1 Layering (dependency direction)

```
schema  ←  geometry  ←  cad  ←  cfd  ←  optimize  ←  cli / web
```

- `schema.py` depends only on NumPy/SciPy. Everything else imports from it.
- `geometry/` and `cad/` are pure NumPy/SciPy. They must never import RapidFOAM, torch,
  or OCCT, because they have to run on old cluster login nodes.
- **All RapidFOAM imports live in `cfd/`**, mainly `cfd/rapidfoam_adapter.py`. `evaluator.py`
  also uses `rapidfoam.core.caseconfig` and `rapidfoam.postproc.forces`. The CLI's
  `--runner ssh` and the web cluster router use `rapidfoam.web.ssh_client.ClusterSSHClient`.
  RapidFOAM is imported lazily inside functions.
- Optional heavy deps are lazy and feature-detected: `botorch`/`torch`
  (`driver.botorch_available()`), `optuna`, `build123d` (`step_exporter.build123d_available()`),
  `gmsh` (`screen_2d.gmsh_available()`).

### 3.2 Main data flow: one optimization trial

1. **`StudyConfig.from_json(study.json)`** parses the study.
2. A proposer suggests `params` (a flat dict such as `{"flap2.aoa_deg": 56.0, ...}`).
3. **`StudyConfig.build_design(params)` → `WingDesign`.** Any `design_space` key you leave out
   defaults to the **midpoint** of its bounds. Gurney heights below `gurney_min_height_mm`
   are snapped to 0. If the study has `stations`, they become per-station `StationSpec`s.
4. **`build_wing_geometry(design)` → `WingGeometry`** (`geometry/wing.py`): each station is laid
   out in 2D by `section.layout_station_elements`, plus the endplate outline and the
   optional footplate box.
5. **`validate_wing_geometry(geom, constraints)`** (`geometry/constraints.py`). If it fails,
   the trial is stored as `GEO_INFEASIBLE` and no CFD runs.
6. **`export_wing_stls(geom, dir, verify=True)`** writes one closed STL per part
   (`mainplane.stl`, `flap1.stl`, …, `endplate.stl`). It raises if a mesh is not watertight.
7. **`generate_case(...)`** → `build_rapidfoam_config()` → `rapidfoam.casegen.builder.build_case_from_dict`.
8. **`CaseRunner.submit()/poll()`** using `LocalRunner`, `SlurmRunner` or `SshSlurmRunner`.
9. **`evaluate_trial(case_dir)`** (`cfd/evaluator.py`) → `TrialResult` with forces, noise
   stats and a `feasible` verdict.
10. **`StudyStore.record_cfd_result()`** stores the trial as `COMPLETE` (feasible) or `CFD_FAILED`.

`OptimizationDriver._default_case_builder` performs steps 4, 6 and 7. You can inject your
own via `case_builder_fn` / `evaluator_fn`, which is how the tests mock CFD.

### 3.3 Optimization stages (`optimize/driver.py`)

- **Stage 1, `run_exploration()`:** Sobol warmup for `warmup_sobol_trials`, then the active
  proposer. In `dispatch: "async"` (the default) it keeps up to `max_concurrent` jobs running
  and asks for one candidate each time a slot frees up, passing the running designs as
  pending. Exploration uses `explore_fidelity` and `reconstruct="none"`.
- **Disk after a trial (`optimization.keep_after_eval`):** with `"results"` (the default),
  once a usable exploration result is in the store, `_prune_after_eval` asks the runner to
  delete the case's mesh, `constant/polyMesh` (`runner.prune_case_dir`;
  `SshSlurmRunner.prune` does it on the cluster). That takes a fast case from about 0.75 GB
  to about 60 MB. Everything else stays: results, logs, `case_config.json`, STLs and
  `meshDiagnostics/`.
  Failed trials and verification cases are kept whole, and `"all"` disables pruning. The
  setting lives under `optimization`, outside the hashed `cfd` block, so it never forces
  re-runs.
- **Stage 2, `run_verification()`:** `select_top_k_for_verification` promotes a diverse
  top-K from the Pareto front to `verify_fidelity` with `reconstruct="latest"`, then reports
  the Spearman rank correlation between fidelities (`fidelity_rank_correlation`).
- **Multipoint, `run_multipoint_verification()`:** off-design checks. Rear wings get
  DRS-open (`apply_drs_open`: the top flap is pivoted to 6° and the monotone-AoA rule is
  relaxed). Front wings get a braking dive (`apply_braking_dive`: −10 mm ride height,
  +1° pitch). Like verification, it keeps up to `max_concurrent` off-design cases in flight
  (`_submit_off_design` submits without waiting; `_collect_finished` polls) and returns one
  report per nominal, in nominal order. Off-design trials are found again by provenance
  hash, so a re-run or resume never resubmits a finished or re-attached case.

Proposer selection (`build_proposer`):

| `--sampler` | Uses | If the dependency is missing |
| :--- | :--- | :--- |
| `auto` (CLI default) | BoTorch → Optuna → SciPy, first one available | — |
| `qlognehvi` | `BoTorchQLogNEHVIProposer` (`ModelListGP`, `train_Yvar = sem²`, feasibility GP) | `SciPySurrogateProposer` + warning |
| `optuna` | `OptunaProposer` (multivariate TPE; CFD failures as a constraint) | `SciPySurrogateProposer` + warning |
| `scipy` | `SciPySurrogateProposer` (RBF surrogate + hypervolume) | — |

"BoTorch" in `auto` and `qlognehvi` means in-process if torch/BoTorch import, else
`ContainerProposer` when a container is configured and has them (section 3.4); only then the
fallbacks above.

`OptunaProposer` rebuilds its Optuna study from the store on every call, so its sampler must
be stateless. Don't switch it to NSGA-II: rebuilt trials carry no generation, so NSGA-II never
leaves its random first generation (population 50) within a CFD-sized budget.

If a proposer returns no valid candidate, the driver falls back to Sobol, and those trials are
recorded with sampler `sobol`, not the proposer's name.

**Resuming after an interruption.** Each stage starts with `_recover_orphans(stage)`, which
handles trials that an earlier, interrupted process left `PENDING` or `RUNNING`:
- `PENDING` (never submitted): the row is discarded so the design can be retried.
- `RUNNING`, and the runner can `reattach()` (both SLURM runners): polling resumes as if
  the job had just been submitted.
- `RUNNING`, and the runner cannot reattach (`LocalRunner`): the case is evaluated as it
  is on disk. A usable or diverged result is recorded. Anything else (the run was killed)
  is discarded, so it neither counts as a CFD failure nor uses up budget.

### 3.4 Execution modes

- **Mode A (workstation → cluster):** `rapidwing optimize --runner ssh ...` or the Studio's
  local launcher. `SshSlurmRunner` uploads each case directory, runs `sbatch` remotely, polls
  `squeue`/`sacct`, then downloads only `postProcessing/` and the key logs
  (`monitor_status.json`, `case_config.json`, `log.*`).
- **Mode B (on the cluster head node):** `--runner slurm` inside tmux. The Studio's
  "remote detached" launch (`/api/runs/start-optimize`, `mode="remote_detached"`) uploads
  the study JSON and starts `python -m rapidwing.cli optimize` on the cluster as a detached
  process (`Popen(start_new_session=True, close_fds=True)`). The process logs to
  `<remote>/runs/<name>/optimizer.log`.
- Both SLURM runners pass `--exclude` (default `cpu-dx360m4-[01-02]`, nodes without AVX2) and
  resubmit once on `NODE_FAIL`/`BOOT_FAIL`/`PREEMPTED` or exit code 132/4 (SIGILL).
- `SlurmRunner` submits with `job_environment()`: the caller's environment minus its virtualenv
  (venv `bin` on PATH, `VIRTUAL_ENV`, `PYTHONHOME`, `PYTHONPATH`). sbatch exports the submitting
  shell into the job, and `run.sh` runs `module purge`, so a venv `python3` would fail with
  `libpython3.10.so.1.0` missing and the convergence monitor would never run. The monitor is
  stdlib-only and runs on the node's system `python3` (3.6).
- `LocalRunner` runs `bash Allrun` in the case directory, so it needs bash and OpenFOAM on PATH.
- **Container (Apptainer) for the cluster's missing libraries** (`optimize/container.py`,
  `container/README.md`). The cluster's glibc 2.17 caps torch at 2.6 and has no OCP wheel for
  build123d. With `--container PATH` or `RAPIDWING_CONTAINER` set, the BoTorch proposer and STEP
  export run in an Apptainer image (`ghcr.io/tadtapongc/rapidwing-env`, built by
  `.github/workflows/container.yml`) as short subprocesses:
  `apptainer exec --cleanenv --env PYTHONPATH=<host src dirs> --bind ... IMAGE python3 -m
  rapidwing.optimize.container_worker {check|propose|export-step}`. Requests and responses are
  JSON files in a temp dir (`StudyConfig.to_dict`, `TrialRecord` as a dict). Orchestration stays
  native because `sbatch` is not in the image and `study.db` has one writer. The image holds
  libraries only; RapidWing/RapidFOAM come from the host checkouts, so code changes need no
  rebuild. `--cleanenv` keeps the host module environment (`LD_LIBRARY_PATH`) out.
  `ContainerProposer` raises on any failure, and the worker refuses when BoTorch can't import
  in the image, rather than letting a silent fallback be recorded as `qlognehvi@container`.
  Use an unpacked sandbox (`apptainer build --sandbox`), not a `.sif`: the cluster has no
  squashfuse, so a `.sif` is unpacked on every call (measured 67 s per call vs 2 s; `resolve`
  warns on `.sif`). `RAPIDWING_APPTAINER` names the executable, because login node frontend-01
  has none on `PATH` (`/work/utils/apptainer/app/bin/apptainer` works on all three).
  Measured on frontend-01 with 48 trials of history (2026-12-03): image check 25 s once,
  a 2-candidate qLogNEHVI proposal 43 s, a STEP export 18 s.

### 3.5 Web Studio (`web/`)

- `app.py` (`create_app`): CORS limited to localhost, four routers, the static UI mounted at
  `/`, and `Cache-Control: no-cache` on html/js/css. `rapidwing.web` lazy-loads
  `create_app` so `python -m rapidwing.web.app` doesn't trigger a runpy warning.
- Routers and their prefixes:
  - `designer` (`/api`): studies CRUD, airfoil upload, design preview, STL bundle/zip, build case, sync study to HPC
  - `cfd` (`/api/cfd`): plan preview, run a single case, grid study
  - `cluster` (`/api/cluster`): SSH connect/disconnect, queue, cancel, tail log, remote runs
    - "Remember password" saves the SSH password in `.rapidwing_cluster.json` (gitignored),
      DPAPI-encrypted for the Windows user (`web/credentials.py`; plain text with owner-only
      permissions elsewhere). A blank password field reuses it, falling back to RapidFOAM's
      saved password for the same host/user. `saved-config` reports `has_saved_password` only.
  - `runs` (`/api/runs`): feasibility check, list/detail, start sweep or optimize, trial telemetry/log, jobs, archive, pull remote, delete local, bookmarks, compare
    - `trial-telemetry` also returns a `convergence` block from `evaluator.convergence_summary`:
      the monitor's stop verdict (`monitor_status.json`), RapidFOAM's ±% variation (total and
      per element), iterations vs `end_time`, and drift/std for both downforce and drag. The
      remote path imports it optionally, so an older cluster checkout just omits the block.
- `state.py`: `StudioState` is a process-wide singleton that holds the SSH client and the
  `BackgroundJob` registry. Local sweeps and optimizations run in **daemon threads**, so
  they stop if the server stops. Paths come from `REPO_ROOT` (`studies/`, `runs/`, `airfoils/`).
- `static/`: plain HTML + vanilla JS with **no build step**. Three.js r128 and Chart.js load
  from a CDN, so the 3D viewer and charts need internet access. The five tabs are Designer,
  CFD Setup, Launcher, Pareto/Explorer and Archive & Compare. Scripts load in the order
  `index.html` lists them, and `app.js` comes last.

---

## 4. Key modules and their contracts

| Module | Contract |
| :--- | :--- |
| `schema.py` | Frozen dataclasses with `from_dict`/`to_dict`. `WingDesign.content_hash()` is a geometry-only hash (it ignores `name`). Unknown study keys are ignored silently. |
| `geometry/airfoil.py` | `.dat` → `AirfoilCurve` (upper/lower cubic B-splines in `s∈[0,1]`, finite TE, optional LE-radius blend, morphing, CST). `DEFAULT_AIRFOIL_DIR` = `<repo>/airfoils`. |
| `geometry/section.py` | 2D polygon helpers and `solve_flap_y_le`. A flap's LE is placed at `z = upstream TE z + slot_overlap`, and its `y` is found by bracketed bisection so the TE-to-surface distance equals `slot_gap`. `layout_station_elements` applies `anchor_mode` (`auto_pack`, `fixed`, `ride_height`). |
| `geometry/wing.py` | `build_wing_geometry(design)` → `WingGeometry`, the **single source** that both the STL and STEP exporters read from. |
| `geometry/constraints.py` | `validate_wing_geometry(geom, cfg)` → `ValidationResult(valid, violations, metrics)`. Violation codes include `element_collision`, `element_clearance`, `slot_gap`, `te_thickness`, `spar_thickness`, `le_radius`, `monotone_aoa`, `rules_box`, `rules_box_span`, `keepout_box`, `endplate_*` and `gurney_*`. |
| `geometry/multipoint.py` | Off-design transforms (`apply_drs_open`, `apply_braking_dive`, `apply_dirty_air`) and `summarize_multipoint`. |
| `cad/stl_builder.py` | `export_wing_stls` writes per-part closed STLs (CFD uses these). `export_combined_stl` writes a single planar-trimmed multi-region STL (only with `generate --combined`). `check_mesh_watertight` → `MeshQualityReport`, where `watertight` is the topology check and `cfd_ready` also requires `min_triangle_quality ≥ MIN_TRIANGLE_QUALITY`. End caps use `triangulate_cap`: a zipper strip between the two airfoil surfaces, falling back to ear clipping only if that is invalid. |
| `cad/step_exporter.py` | `export_wing_step` (needs `build123d`) and `compute_stl_step_hausdorff_mm`. |
| `cfd/rapidfoam_adapter.py` | `build_rapidfoam_config` builds a RapidFOAM config dict from (design, `CfdConfig`, fidelity). `generate_case`, `evaluate_rapidfoam_case`, `preview_rapidfoam_plan`, `generate_grid_study_cases`. |
| `cfd/evaluator.py` | `evaluate_trial` → `TrialResult`. `compute_series_stats` gives `(mean, std_pct, drift_pct, sem)` with a lag-1 autocorrelation effective sample size. |
| `cfd/runner.py` | `CaseRunner` ABC: `submit` → `RunHandle`, `poll` → `RunResult` or `None` while running, `cancel`, `wait`, and `reattach(case_dir, job_id)` → `RunHandle`, or `None` if jobs can't be tracked across processes. |
| `cfd/screen_2d.py` | Stage 0 2D Gmsh + `simpleFoam` cases and `lift_2d_bounds_to_3d` (adds an upper AoA margin, CLI default 8°). |
| `optimize/store.py` | `StudyStore(db)`: SQLite tables `studies` and `trials`. States are `PENDING → RUNNING → COMPLETE / CFD_FAILED`, or `GEO_INFEASIBLE`. Deduplication uses `find_by_provenance` (plus `find_same_setup` for verify/multipoint). `discard_trial` deletes a row that never produced a verdict. |
| `optimize/objectives.py` | `pareto_front`, `compute_hypervolume_2d`, `lap_time_score` (`J = DF − k·Drag`), `select_top_k_for_verification`, `fidelity_rank_correlation`. |
| `optimize/container.py` | `ContainerEnv(image)`: `resolve(value)` (argument, else `$RAPIDWING_CONTAINER`, else `None`), `command`/`run` (raises `ContainerError`), `has_modules`. `export_step_in_container`. Host side only. |
| `optimize/container_worker.py` | Runs inside the image: `check`, `propose`, `export-step`. Never starts a container itself. |
| `optimize/report.py` | `generate_study_report` → `<run>/report/` containing `report.md`, `pareto.csv`, `all_trials.csv`, `pareto_iso_laptime.svg`, `summary.json` and `winners/`. |

---

## 5. Domain conventions and gotchas

**Coordinates (they match RapidFOAM defaults):**
- Flow goes toward **−z**: the LE points to +z and the TE to −z.
- **+y is up**: downforce is −y, and for front wings the ground is at `y = 0`.
- **+x is spanwise**, from the symmetry plane `x = 0` to `half_span`. Only half the wing is
  modeled (`symmetry_plane: 0.0`).
- Wings are inverted (they make downforce). In `AirfoilCurve`, `y_upper ≥ y_lower` still holds.

**Parameters and units:**
- Lengths in schema/geometry are metres (`chord`, `slot_gap`, `slot_overlap`, `*_m`).
  Fields ending in `_mm` are millimetres (`te_thickness_mm`, `gurney.height_mm`, spar
  thickness). Angles are degrees.
- `design_space` keys look like `<element>.<field>` (`aoa_deg`, `slot_gap`, `slot_overlap`,
  `chord`, `chord_ratio`). There are also top-level keys `gurney.height_mm`, `anchor_z`,
  `anchor_y` and `ride_height_m`, and per-station keys
  `station<i>.{aoa_offset_deg,chord_scale,z_offset_m,y_offset_m}`. The CLI `--set key=value`
  uses the same keys.
- Element 0 is the mainplane. Flaps `i ≥ 1` need `slot_gap` and `slot_overlap`. AoA must
  increase element to element by at least `min_monotone_aoa_deg`.

**Geometry and CAD:**
- **Endplate junction:**
  - The default `endplate.junction_mode` is `"embed"`. The per-part wing STLs used for CFD
    extend `embed_m` (2 mm) into the endplate, and RapidFOAM's
    `snap.multiRegionFeatureSnap: true` cleans up the junction.
  - The fully planar-trimmed, zero-overlap junction exists only in `export_combined_stl`.
  - Each per-part STL is its own closed solid, which is what makes RapidFOAM emit
    `forces_<part>` for each element.
- `endplate.mode: "fixed_box"` (the default) sizes the endplate to `rules_box`, so the
  endplate area stays the same for every trial (a fair comparison). `"auto_envelope"` wraps
  the elements instead.
- **STL triangle quality:** OpenFOAM's `surfaceCheck` reports near-collinear triangles
  (its quality ≈ 1e-16) as self-intersections, and RapidFOAM then marks the case unusable
  even though it converged.
  - Ear-clipping a thin 180-point airfoil cap produces exactly such slivers, which is why
    caps use the zipper strip.
  - Per-part export rejects any mesh below `MIN_TRIANGLE_QUALITY` (1e-8, OpenFOAM's metric).
  - The driver records that as `GEO_INFEASIBLE` (`case_build_error`) instead of crashing.
  - The optional combined STL still ear-clips the endplate face with its wing cut-outs, so
    it is only reported on, not gated.
- **Trailing-edge meshability:** a TE thinner than about one cell spikes `snappyHexMesh`
  skewness. The gate enforces `te ≥ max(min_te_thickness_mm, 1.5 × finest_edge_cell_m)`
  when `finest_edge_cell_m` is set.

**CFD configuration:**
- **Study-constant CFD domain.**
  - When `domain_box`/`base_cell_size` are `"auto"` or not set, they are derived from
    `rules_box` (`resolve_study_domain_box`, `resolve_study_base_cell_size`), not from each
    trial's STL.
  - That keeps blockage and the background grid identical across trials, so mesh noise
    doesn't leak into the optimizer.
  - Domain padding and cells per length depend on fidelity: fast = 20, standard = 30, fine = 37.5.
- **Force references are fixed:**
  - `Aref = lRef = 1.0`, so RapidFOAM's `cl`/`cd` are really **C_L·A / C_D·A** and stay
    comparable even when chord or span change.
  - `CofR: "auto"` resolves to the centre of `rules_box`.
- **Front wings always get a moving ground.** `build_rapidfoam_config` upgrades
  `ground_mode: "slip"` to `"moving"` for `wing_type == "front"` and enables `ground_layers`.
- **Gap-safe prism layers:** when `layers.max_stack_m` is unset, it is capped at 25% of the
  smallest slot gap so boundary layers from facing surfaces don't collide.
- **Exploration defaults:**
  - `reconstruct: "none"` enables `purge_write: 1`.
  - `fast` fidelity sets `end_time: 1000`; RapidFOAM's convergence monitor usually stops earlier.
  - `monitor.fail_on_divergence` defaults to true.
- **SLURM walltime is estimated per case** when `cfd.slurm.time` is unset or `"auto"`
  (`estimate_slurm_walltime`): meshing plus the full `end_time` iterations for the
  fidelity's `maxGlobalCells`, divided by `n_procs`, plus 25% margin, clamped to 4 h - 14 days.
  RapidFOAM's fixed preset (standard: 8 h) ignores core count: a 20M-cell standard run on 16
  ranks takes ~31 s/iteration (~23 h for 2500 iterations) and timed out. The cost constants
  were measured on the cluster; a pinned `slurm.time` is passed through unchanged.

**Feasibility and provenance:**
- **Feasibility policy (`evaluate_trial`):**

  | RapidFOAM status | Verdict |
  | :--- | :--- |
  | `usable == False` | infeasible |
  | `diverged` | infeasible |
  | `converged` | feasible |
  | `completed` | feasible only if max drift < `max_accept_drift_pct` (1.5) **and** max std < `max_accept_std_pct` (5.0) |
  | anything else | infeasible (`incomplete_run`) |

  Infeasible CFD trials train only the feasibility model in the BoTorch proposer, never the
  objective GPs.
- **Provenance hash:**
  - Each trial is hashed from the design, the CFD config, the fidelity, and the git SHAs of
    RapidWing and RapidFOAM (`detect_repo_shas`).
  - A new commit in either repo changes the hash. For exploration that means a resumed study
    will re-run designs it has already evaluated.
  - Verify and multipoint trials also store a `setup_hash` (`compute_setup_hash`: design,
    CFD config and fidelity, no SHAs). `OptimizationDriver._find_existing` falls back to
    `StudyStore.find_same_setup` for those stages, so restarting after a commit reuses their
    `COMPLETE`/`RUNNING` runs instead of repeating them (~1 day each at standard). Rows from
    before the column existed (NULL) match on design and fidelity alone. `CFD_FAILED` rows are
    not matched across commits, so new code retries them. A CFD config change still forces
    new runs. The column is added to old databases when `StudyStore` opens them.
- **SQLite on NFS:** the store uses `journal_mode=DELETE`, `synchronous=FULL` and
  `busy_timeout=30000`. Never switch it to WAL, because `study.db` lives on shared cluster
  filesystems. Only one optimizer may write to a DB.

**Physics guidance, carried over from the original design spec:**
- At about 20 m/s the element Reynolds numbers are low (roughly 2–5×10⁵), where `s1223`/`e423`
  are sensitive to laminar separation. Before a large `fast` campaign, sweep one variable at
  `fast` and `standard` and check rank correlation (ρ ≥ 0.85) with `rapidwing sweep`.
- Low-aspect-ratio 3D wings stall several degrees later than 2D sections. When lifting
  Stage 0 2D bounds to 3D, add an upper AoA margin (+5° to +12°) and never clip 3D bounds
  at the 2D stall angle.
- Lap-time weighting `J = DF − k·Drag`: the report ranks winners at k = 0.5 (skidpad), the
  study's `lap_time_drag_weight_k` (default 2.0) and k = 3.0 (endurance).

---

## 6. Testing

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
  - `ruff check src tests` (rules E/W/F/I/B, line length 120, as in RapidFOAM; B905 is off).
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
- `test_architecture.py` enforces the import rules from CLAUDE.md (layers, cluster-safe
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
| `test_web_studio.py` | Studio router functions (preview, STL/zip, CFD plan, runs) |
| `test_container.py` | `StudyConfig` JSON round trip, `ContainerEnv` command/resolve, `ContainerProposer` and STEP export through a real subprocess (this interpreter stands in for the image), loud failures, Sobol fallback labelling |

---

## 7. Common tasks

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
- Write the JS in the matching `static/js/*.js`. No bundler is needed; the server sends
  no-cache headers.
- Add an API test in `tests/test_web_studio.py`.

**Fix a bug**
- Reproduce it with `rapidwing validate`/`generate` on a study plus `--set` overrides.
- Write a failing test, fix it, and run the full suite.

**Release**
- There is no release process. The version is `0.1.0` in `pyproject.toml` and
  `rapidwing/__init__.py`. Users install editable from git.

---

## 8. Glossary

| Term | Meaning |
| :--- | :--- |
| Mainplane / flap1 / flap2 | Elements of the multi-element stack, front to back |
| Slot gap | Shortest distance from the upstream element's TE to the next element's surface (m) |
| Slot overlap | Streamwise offset of the flap LE relative to the upstream TE (m, positive = forward/overlapping) |
| Gurney flap | Small vertical tab on the last element's TE (`gurney.height_mm`, 0 = off) |
| `rules_box` | FSAE/FSG legal volume. Also sets the endplate size and CFD domain |
| Keep-out box | Volume no geometry may enter (for example the tire envelope) |
| Station | Spanwise section used to loft multi-station (front) wings |
| Footplate | Horizontal flange at the base of a front-wing endplate |
| `auto_pack` / `ride_height` / `fixed` | How the 2D stack is positioned: packed into the rear-top corner of the rules box, set at a ground clearance, or at an explicit LE anchor |
| Fidelity | RapidFOAM mesh preset: `fast` (exploration), `standard` (verification), `fine` |
| qLogNEHVI | BoTorch batch noisy expected hypervolume improvement acquisition |
| Feasibility GP | Classifier GP that learns which regions crash or fail in CFD |
| sem / drift / std | Standard error, half-window mean drift and oscillation of the force history, used for noise and convergence |
| GEO_INFEASIBLE / CFD_FAILED | Trial rejected by the geometry gate / CFD ran but failed the feasibility policy |
| DRS | Drag Reduction System: rear-wing top flap opened, checked in multipoint stage |
| Braking dive | Front-wing off-design attitude: lower ride height plus nose-down pitch |
| C_L·A, C_D·A | Lift/drag coefficient × area. What RapidFOAM's `cl`/`cd` mean when `Aref = 1` |
