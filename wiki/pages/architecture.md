# Architecture and module contracts

_Updated: 2026-12-24 · Sources: `src/rapidwing/`, `tests/test_architecture.py`_

## Layering

```
schema  ←  geometry  ←  cad  ←  cfd  ←  optimize  ←  cli / web
```

- `schema.py` depends only on NumPy/SciPy. Everything else imports from it.
- `geometry/` and `cad/` are pure NumPy/SciPy. They must never import RapidFOAM, torch,
  or OCCT, because they have to run on old cluster login nodes.
- **RapidFOAM is imported in `cfd/`**, mainly `cfd/rapidfoam_adapter.py`; `evaluator.py` and
  `cluster_resources.py` use its post-processing and SLURM parsers. The tolerated exceptions are listed
  in `KNOWN_DEBT` (`tests/test_architecture.py`): `cli.py` and `web/state.py` (`ClusterSSHClient`),
  `optimize/store.py` (RapidFOAM's commit) and `web/routers/runs.py` (log readers). Don't add more.
  The imports are lazy, inside functions.
- One layer exception is tolerated there too: `cfd/screen_2d.py` uses `DesignSpaceCodec` and
  `SobolProposer` from `optimize/`.
- Optional heavy deps are lazy and feature-detected: `botorch`/`torch`
  (`driver.botorch_available()`), `optuna`, `build123d` (`step_exporter.build123d_available()`),
  `gmsh` (`screen_2d.gmsh_available()`).

## Main data flow: one optimization trial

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
10. **`StudyStore.record_cfd_result()`** stores the trial as `COMPLETE` (feasible) or `CFD_FAILED`; a cancelled or node-failure job that never finished goes to `record_lost_job()` (`JOB_LOST`).

`OptimizationDriver._default_case_builder` performs steps 4, 6 and 7. You can inject your
own via `case_builder_fn` / `evaluator_fn`, which is how the tests mock CFD.

What happens around a trial (stages, resuming, runners) is on
[Optimization and execution](optimization-and-execution.md).

## Module contracts

| Module | Contract |
| :--- | :--- |
| `schema.py` | Frozen dataclasses with `from_dict`/`to_dict`. `WingDesign.content_hash()` is a geometry-only hash (it ignores `name`). Unknown study keys print a warning (`unknown_study_keys`); they don't stop the run. |
| `geometry/airfoil.py` | `.dat` → `AirfoilCurve` (upper/lower cubic B-splines in `s∈[0,1]`, finite TE, optional LE-radius blend, morphing, CST). `DEFAULT_AIRFOIL_DIR` = `<repo>/airfoils`. |
| `geometry/section.py` | 2D polygon helpers and `solve_flap_y_le`. A flap's LE is placed at `z = upstream TE z + slot_overlap`, and its `y` is found by bracketed bisection so the TE-to-surface distance equals `slot_gap`. `layout_station_elements` applies `anchor_mode` (`auto_pack`, `fixed`, `ride_height`). |
| `geometry/wing.py` | `build_wing_geometry(design)` → `WingGeometry`, the **single source** that both the STL and STEP exporters read from. |
| `geometry/constraints.py` | `validate_wing_geometry(geom, cfg)` → `ValidationResult(valid, violations, metrics)`. Violation codes include `element_collision`, `element_clearance`, `slot_gap`, `te_thickness`, `spar_thickness`, `le_radius`, `monotone_aoa`, `rules_box`, `rules_box_span`, `keepout_box`, `endplate_*` and `gurney_*`. |
| `geometry/multipoint.py` | Off-design transforms (`apply_drs_open`, `apply_braking_dive`, `apply_dirty_air`) and `summarize_multipoint`. |
| `cad/stl_builder.py` | `export_wing_stls` writes per-part closed STLs (CFD uses these). `export_combined_stl` writes a single planar-trimmed multi-region STL (only with `generate --combined`). `check_mesh_watertight` → `MeshQualityReport`, where `watertight` is the topology check and `cfd_ready` also requires `min_triangle_quality ≥ MIN_TRIANGLE_QUALITY`. End caps use `triangulate_cap`: a zipper strip between the two airfoil surfaces, falling back to ear clipping only if that is invalid. |
| `cad/step_exporter.py` | `export_wing_step` (needs `build123d`; writes millimetres) and `compute_stl_step_hausdorff_mm`. |
| `cfd/launch.py` | Cluster side of the Studio's single cases and grid studies: build from `launch.json`, submit, print the jobs as JSON. |
| `cfd/cluster_resources.py` | What one case asks SLURM for, the queue and free capacity (through RapidFOAM's parsers), and `node_speeds` from the solver logs in a runs folder. |
| `cfd/rapidfoam_adapter.py` | `build_rapidfoam_config` builds a RapidFOAM config dict from (design, `CfdConfig`, fidelity). `generate_case`, `evaluate_rapidfoam_case`, `preview_rapidfoam_plan`, `generate_grid_study_cases`. |
| `cfd/evaluator.py` | `evaluate_trial` → `TrialResult`. `compute_series_stats` gives `(mean, std_pct, drift_pct, sem)` with a lag-1 autocorrelation effective sample size. |
| `cfd/runner.py` | `CaseRunner` ABC: `submit` → `RunHandle`, `poll` → `RunResult` or `None` while running, `cancel`, `wait`, and `reattach(case_dir, job_id)` → `RunHandle`, or `None` if jobs can't be tracked across processes. |
| `cfd/screen_2d.py` | Stage 0 2D Gmsh + `simpleFoam` cases and `lift_2d_bounds_to_3d` (adds an upper AoA margin, CLI default 8°). |
| `optimize/store.py` | `StudyStore(db)`: SQLite tables `studies` and `trials`. States are `PENDING → RUNNING → COMPLETE / CFD_FAILED`, `GEO_INFEASIBLE`, or `JOB_LOST` (job cancelled or lost with its node: no verdict). Deduplication uses `find_by_provenance` (plus `find_same_setup` for verify/multipoint). `discard_trial` deletes a row that never produced a verdict. |
| `optimize/objectives.py` | `pareto_front`, `compute_hypervolume_2d`, `lap_time_score` (`J = DF − k·Drag`), `select_top_k_for_verification`, `fidelity_rank_correlation`. |
| `optimize/container.py` | `ContainerEnv(image)`: `resolve(value)` (argument, else `$RAPIDWING_CONTAINER`, else `None`), `command`/`run` (raises `ContainerError`), `has_modules`. `export_step_in_container`. Host side only. |
| `optimize/container_worker.py` | Runs inside the image: `check`, `propose`, `export-step`. Never starts a container itself. |
| `optimize/report.py` | `generate_study_report` → `<run>/report/` containing `report.md`, `pareto.csv`, `all_trials.csv`, `pareto_iso_laptime.svg`, `summary.json` and `winners/`. |
| `web/remote_code.py` | `ensure_remote_code(ssh, workspace)` syncs this computer's code to the cluster, once per version. See [Studio](studio.md#code-on-the-cluster). |
