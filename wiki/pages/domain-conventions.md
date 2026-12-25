# Domain conventions and gotchas

_Updated: 2026-12-24 · Sources: `src/rapidwing/schema.py`, `src/rapidwing/geometry/`, `src/rapidwing/cfd/`, `src/rapidwing/optimize/`_

## Coordinates
- Flow goes toward **−z**: the LE points to +z and the TE to −z.
- **+y is up**: downforce is −y, and for front wings the ground is at `y = 0`.
- **+x is spanwise**, from the symmetry plane `x = 0` to `half_span`. Only half the wing is
  modeled (`symmetry_plane: 0.0`).
- Wings are inverted (they make downforce). In `AirfoilCurve`, `y_upper ≥ y_lower` still holds.

## Parameters and units
- Lengths in schema/geometry are metres (`chord`, `slot_gap`, `slot_overlap`, `*_m`).
  Fields ending in `_mm` are millimetres (`te_thickness_mm`, `gurney.height_mm`, spar
  thickness). Angles are degrees.
- `design_space` keys look like `<element>.<field>` (`aoa_deg`, `slot_gap`, `slot_overlap`,
  `chord`, `chord_ratio`). There are also top-level keys `gurney.height_mm`, `anchor_z`,
  `anchor_y` and `ride_height_m`, and per-station keys
  `station<i>.{aoa_offset_deg,chord_scale,z_offset_m,y_offset_m}`. The CLI `--set key=value`
  uses the same keys. Any other key raises `ValueError` (`StudyConfig.check_param_names`), and
  the driver checks the whole `design_space` before starting.
- A flap declared with `chord_ratio` follows a varied `mainplane.chord` unless its own `chord`
  or `chord_ratio` is a parameter.
- Element 0 is the mainplane. Flaps `i ≥ 1` need `slot_gap` and `slot_overlap`. AoA must
  increase element to element by at least `min_monotone_aoa_deg`.

## Geometry and CAD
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

## CFD configuration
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
  ranks takes ~31 s/iteration on the faster node (~23 h for 2500 iterations) and timed out; the
  slowest node can need about 41 h. The cost constants
  are those of the slowest node (cpu-x3850x6-01, up to 45 core-µs per cell and iteration; about twice
  cpu-sr850-01), because a timeout is recorded as a failed design; a pinned `slurm.time` is passed through unchanged.
- **Grid studies pin the coarsest mesh's refinement levels** (`generate_grid_study_cases`, through
  `mesh_regions`). `auto_size` picks levels from the base cell, so on its own it lowers them as the
  background gets finer, and the wing surface can end up coarser. The cap grows with ratio^3 and memory
  with ratio^2.5 (cell count estimated from a 6.1M-cell `fast` run). With the default `fast` 20/26/34, the
  20 mesh is the same as a normal `fast` run.
- **A grid study does not refine the wing surface evenly yet**, so don't calculate an observed order or a
  Richardson estimate from it. The pinned levels are a range (mainplane and endplate 3 to 5, flaps 3 to 6 in
  the run below), and snappyHexMesh picks within it by a curvature check that depends on cell size. In the
  first real study (`grid_flap2_50`, 50° flap2, 20/26/34) the background scaled correctly, but the endplate
  had 234k, 761k and 621k faces (even refinement: 234k, 396k, 677k) and the mainplane 68k, 82k and 102k
  (even: 68k, 115k, 196k). `test_grid_study_refines_every_cell_size_by_the_same_ratio` compares settings,
  not meshes, so it doesn't catch this. The runs still work as a sensitivity check: from 20 to 34,
  downforce rose 0.9% and drag 0.7%.

## Feasibility and provenance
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
  - A new commit in either repo changes the hash. A resumed exploration still keeps its earlier
    trials: they count towards the budget and train the proposer whatever their hash
    (`StudyStore.count_cfd_trials`, `run_exploration`), and Sobol continues after them. A design runs
    again only if a proposer suggests exactly the same one after the commit.
  - Uncommitted edits do **not** change it: two trials can share a hash and differ in code. Commit
    before a real study.
  - Verify and multipoint trials also store a `setup_hash` (`compute_setup_hash`: design,
    CFD config and fidelity, no SHAs). `OptimizationDriver._find_existing` falls back to
    `StudyStore.find_same_setup` for those stages, so restarting after a commit reuses their
    `COMPLETE`/`RUNNING` runs instead of repeating them (1 to 2 days each at standard). Rows from
    before the column existed (NULL) match on design and fidelity alone. `CFD_FAILED` rows are
    not matched across commits, so new code retries them. A CFD config change still forces
    new runs. The column is added to old databases when `StudyStore` opens them.
- **SQLite on NFS:** the store uses `journal_mode=DELETE`, `synchronous=FULL` and
  `busy_timeout=30000`. Never switch it to WAL, because `study.db` lives on shared cluster
  filesystems. Only one optimizer may write to a DB.

## Physics guidance

_From the original design spec, which is not in the repo, so these points can't be checked here._

- At about 20 m/s the element Reynolds numbers are low (roughly 2–5×10⁵), where `s1223`/`e423`
  are sensitive to laminar separation. Before a large `fast` campaign, sweep one variable at
  `fast` and `standard` and check rank correlation (ρ ≥ 0.85) with `rapidwing sweep`.
- Low-aspect-ratio 3D wings stall several degrees later than 2D sections. When lifting
  Stage 0 2D bounds to 3D, add an upper AoA margin (+5° to +12°) and never clip 3D bounds
  at the 2D stall angle.
- Lap-time weighting `J = DF − k·Drag`: the report ranks winners at k = 0.5 (skidpad), the
  study's `lap_time_drag_weight_k` (default 2.0) and k = 3.0 (endurance). k only ranks finished designs and
  picks verify candidates; `ref_point` is what steers the search. `rear_wing_3elem` uses k = 0.5: a point-mass
  lap model with typical Formula Student values gave 0.2 to 0.7. It ignores aero balance and energy use.

## Glossary

| Term | Meaning |
| :--- | :--- |
| Mainplane / flap1 / flap2 | Elements of the multi-element stack, front to back |
| Slot gap | Shortest distance from the upstream element's TE to the next element's surface (m) |
| Slot overlap | Streamwise offset of the flap LE relative to the upstream TE (m, positive = forward/overlapping) |
| Gurney flap | Small vertical tab on the last element's TE (`gurney.height_mm`, 0 = off) |
| `rules_box` | FSAE/FSG legal volume. Also sets the endplate size and CFD domain |
| Keep-out box | Volume no geometry may enter (for example the tire envelope). Checked along the whole span, endplate and footplate included |
| Station | Spanwise section used to loft multi-station (front) wings |
| Footplate | Horizontal flange at the base of a front-wing endplate |
| `auto_pack` / `ride_height` / `fixed` | How the 2D stack is positioned: packed into the rear-top corner of the rules box, set at a ground clearance, or at an explicit LE anchor |
| Fidelity | RapidFOAM mesh preset: `fast` (exploration), `standard` (verification), `fine` |
| qLogNEHVI | BoTorch batch noisy expected hypervolume improvement acquisition |
| Feasibility GP | Classifier GP that learns which regions crash or fail in CFD |
| sem / drift / std | Standard error, half-window mean drift and oscillation of the force history, used for noise and convergence |
| GEO_INFEASIBLE / CFD_FAILED | Trial rejected by the geometry gate / CFD ran but failed the feasibility policy |
| JOB_LOST | Job cancelled or lost with its node before the solver finished: no verdict, no budget used, not shown to the optimizer |
| DRS | Drag Reduction System: rear-wing top flap opened, checked in multipoint stage |
| Braking dive | Front-wing off-design attitude: lower ride height plus nose-down pitch |
| C_L·A, C_D·A | Lift/drag coefficient × area. What RapidFOAM's `cl`/`cd` mean when `Aref = 1` |
