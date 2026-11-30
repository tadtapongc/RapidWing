# RapidWing — Architecture & Design Specification

> **Purpose:** A standalone Python repository for automated **Formula Student (FSAE / FSG) multi-element Front & Rear Wing** parametric CAD generation and CFD-driven aerodynamic optimization, cleanly coupled to **RapidFOAM** (`../RapidFOAM`) as its OpenFOAM v2606 execution and post-processing engine.

---

## 1. Core Principles & Boundaries

- **Single-source smooth spline geometry (`WingGeometry`) driving both STL and STEP:** Store every station airfoil as smooth upper/lower cubic B-splines (vertical LE tangent + finite TE segment).
  - **Pure-NumPy watertight STL engine for CFD (zero OCCT / glibc risk on HPC):** Cosine-sample the exact B-splines to generate deterministic, strictly manifold, 0-self-intersection per-part ASCII STLs in pure Python/NumPy (`~5 ms/design`, works identically on laptops and older CentOS 7 / RHEL 7 HPC clusters like CU HPC `escience0`).
  - **Clean SolidWorks `.step` handoff via optional `build123d`:** Install `build123d` as an optional workstation extra (`pip install -e ".[step]"`) used for `rapidwing export --step`. Loft smooth NURBS `Spline(...)` curves (producing **3 clean analytical faces per element** in SolidWorks—never 200 faceted polyline faces—so fillets, molds, and FEA work cleanly) verified by an automated STL-vs-STEP Hausdorff parity test (`< 0.1 mm`).
- **Zero edits required in RapidFOAM:** Import `rapidfoam` as a standard editable dependency (`pip install -e ../RapidFOAM`) and isolate all CFD coupling inside `src/rapidwing/cfd/rapidfoam_adapter.py`.
- **Clean per-element aerodynamic visibility & healthy `addLayers` junctions:** Export separate named patches (`mainplane`, `flap1`, `flap2`, `endplate`) so RapidFOAM automatically records per-part forces (`forces_<part>`) and immediately reveals which element stalls first, while trimming the wing-endplate junction cleanly at the planar inner endplate face (zero internal overlap) so `snappyHexMesh` prism layers (`addLayers`) grow cleanly at the 90° corner.
- **Fast rejection before meshing:** Validate collisions, exact slot gaps, trailing-edge meshability, interior/spar thickness, FSAE/FSG edge radii, endplate containment, stepped rules boxes, and tire keep-out zones in `< 10 ms` before ever invoking OpenFOAM.
- **Resumable, dual-mode HPC execution with hidden-constraint learning:**
  - **Mode A — Local Orchestrator → SSH SLURM (`SshSlurmRunner`):** Run **direct BoTorch `qLogNEHVI`** (`ModelListGP` with per-trial `train_Yvar = sem**2` + a separate feasibility GP for black-box CFD failures) on your local workstation, dispatching **asynchronous `X_pending` SLURM jobs** on `escience0` over SSH (via RapidFOAM's `ClusterSSHClient`), avoiding PyTorch/glibc issues on older HPC login nodes.
  - **Mode B — On-HPC Head-Node Runner (`SlurmRunner`):** Run directly on `escience0` inside `tmux` overnight using lightweight pure-Python `optuna` (`QMCSampler` → `NSGA-II` / `TPESampler`, no PyTorch/OCCT required). Both modes read/write the same RapidWing SQLite study DB (single-writer rollback journal safe on HPC NFS) and automatically exclude non-AVX2 `cpu-dx360m4-[01-02]` nodes.

---

## 2. System Architecture

```mermaid
flowchart TD
    Study["study.json (FSAE box, keep-outs, elements, morphing/CST, ref_point, k)"] --> S0["Stage 0 (Phase 3, Optional): 2D Gmsh + OpenFOAM Screen (~30 s/eval)"]
    S0 -->|"airfoil pairings & gap trends (+5-12 deg 3D AoA margin)"| BO["Stage 1: Async Multi-Objective BO (BoTorch qLogNEHVI + Feasibility GP, or Optuna on-HPC)"]
    Study -->|"direct 3D"| BO
    BO -->|"candidate vector x (conditioned on X_pending)"| Geom["WingGeometry (Smooth B-Splines + TE-relative bisection + Airfoil Morph/CST + fixed endplate)"]
    Geom --> Gate{"Pre-CFD Gate (<10 ms: collision, gap, TE/LE/spar, endplate, FSAE box & keep-outs)"}
    Gate -->|"invalid geometry"| GeoFail["Reject Cheaply (0 CFD cost; resample)"]
    GeoFail --> BO
    Gate -->|"valid"| STL["Pure-NumPy Watertight STL Builder (zero-overlap planar endplate junction, per-part patches)"]
    STL --> Adapter["RapidFOAM Adapter (build_case_from_dict, fixed domain/base_cell, Aref=1.0, auto_gap=true, reconstruct=none)"]
    Adapter --> Runner["Executor (LocalRunner | SshSlurmRunner | SlurmRunner, async slots, --exclude bad nodes)"]
    Runner --> Eval["Evaluator (evaluate_case() + forces time-series drift/sem + Cm/CoP + separation diagnostic)"]
    Eval -->|"converged or low-drift limit cycle (with sem)"| Feas["Record Feasible (Objective GPs + Feasibility GP=1)"]
    Eval -->|"diverged / fatal mesh / high drift"| CfdFail["Record Hidden-Constraint Failure (Feasibility GP=0 only)"]
    Feas --> BO
    CfdFail --> BO
    BO -->|"Top-K Pareto + iso-lap-time"| Verify["Stage 2: Standard / Fine (y+~1) 3D Verification + Multi-Point (DRS / Braking Dive)"]
    Verify --> Export["Export Pareto Report + build123d Smooth NURBS SolidWorks .step Winners"]
```

---

## 3. Repository Layout

```text
RapidWing/
├── pyproject.toml                   # core: numpy, scipy, optuna, rapidfoam
│                                    # optional extras: [bo] botorch/torch, [step] build123d, [2d] gmsh
├── docs/
│   └── DESIGN.md                    # this specification
├── airfoils/                        # curated FSAE .dat library (s1223, e423, ch10, fx74cl5140, goe417a)
├── studies/
│   ├── rear_wing_3elem.json         # Phase 1–2: 3-element rear wing study
│   └── front_wing_ground.json       # Phase 3: ground-effect multi-station front wing study
├── runs/                            # gitignored workspaces (SQLite DB, STLs, RapidFOAM cases)
├── tests/
│   ├── test_airfoil.py              # .dat parsing, B-spline fit, camber-thickness morphing, finite TE, LE radius, CST
│   ├── test_section.py              # exact bisection slot_gap placement, auto_pack, collision-free checks
│   ├── test_constraints.py          # collision, gap/TE/LE/spar, Gurney deadband, endplate, FSAE box & keep-outs
│   ├── test_stl_builder.py          # watertightness (0 open edges), 0 self-intersections, planar junction, volume > 0
│   ├── test_stl_step_parity.py      # (optional when build123d installed) <0.1 mm STL vs NURBS STEP parity
│   ├── test_rapidfoam_adapter.py    # build_case_from_dict + evaluate_case + drift/sem/Cm/CoP tests
│   └── test_optimizer.py            # mock-CFD async qLogNEHVI + feasibility GP + sem noise + Optuna fallback
└── src/rapidwing/
    ├── __init__.py
    ├── cli.py                       # rapidwing generate | validate | sweep | optimize | export
    ├── schema.py                    # WingDesign, ElementSpec, StationSpec, WingGeometry, StudyConfig
    ├── geometry/
    │   ├── airfoil.py               # .dat loader, B-spline fit, camber-thickness morphing, finite TE, LE radius, CST
    │   ├── section.py               # TE-relative 2D placement via bracketed 1D bisection + rules-box auto_pack
    │   ├── wing.py                  # single-source smooth WingGeometry (stations, Gurney, rounded endplate)
    │   └── constraints.py           # <10 ms collision, gap/TE/LE/spar, endplate, FSAE rules box & keep-out gate
    ├── cad/
    │   ├── stl_builder.py           # pure-NumPy watertight per-part ASCII STL + planar-trimmed endplate junction
    │   └── step_exporter.py         # optional build123d smooth NURBS SolidWorks .step exporter (from WingGeometry)
    ├── cfd/
    │   ├── rapidfoam_adapter.py     # single seam to rapidfoam.casegen & rapidfoam.postproc
    │   ├── runner.py                # LocalRunner, SlurmRunner, SshSlurmRunner (async slots + node-fail retry)
    │   ├── evaluator.py             # evaluate_case() + raw force-series drift/std/sem, Cm/CoP, separation
    │   └── screen_2d.py             # Phase 3: Gmsh Python API hybrid BL mesh + 2D simpleFoam
    └── optimize/
        ├── store.py                 # RapidWing SQLite store (provenance hashes, NFS-safe single-writer journal)
        ├── driver.py                # Direct BoTorch qLogNEHVI + Feasibility GP + async X_pending / Optuna fallback
        ├── objectives.py            # Downforce, Drag, CL*A, CD*A, L/D, lap-time J = DF - k*Drag, Cm/CoP, DRS
        └── report.py                # Pareto CSV, iso-lap-time plots, fidelity rank-corr report, top-K STEP bundle
```

---

## 4. Coordinate System & Wing Parameterization

### 4.1 Coordinate Convention (Matches RapidFOAM Defaults Directly)
- **`-z`**: Freestream flow direction (leading edge toward `+z`, trailing edge toward `-z`).
- **`+y`**: Vertical up (`-y` is downforce; `y = 0` is ground plane for front wings).
- **`+x`**: Spanwise half-wing from symmetry plane `x = 0` to `x = half_span` (uses `symmetry_plane: 0.0` in RapidFOAM to halve cell count).

### 4.2 Airfoil Shape Representation (Smooth B-Splines + Camber-Thickness Morphing + Optional CST)
Inspired by **`UCBCFD/AirDbM`** (Design-by-Morphing) and **`mlau154/pymead`**:
- **Canonical smooth representation:** Every loaded or synthesized airfoil is stored as **two smooth cubic B-splines** (upper surface + lower surface, with vertical LE tangent constraint) joined by a clean finite trailing-edge segment (`te_thickness_mm`).
  - `stl_builder.py` evaluates these B-splines on a cosine-clustered distribution (~160–200 points, dense at LE and TE).
  - `step_exporter.py` passes the B-spline curve points/tangents to `build123d` `Spline(...)` → `Loft()`, yielding 3 smooth NURBS faces per element in SolidWorks.
- **Mode A — Named airfoil:** Load curated `.dat` profiles (`s1223`, `e423`, `ch10`, `fx74cl5140`, `goe417a`), fit canonical upper/lower B-splines, enforce finite TE closure, and optionally blend to meet `min_le_radius_mm`.
- **Mode B — Camber-thickness airfoil morphing (recommended for shape optimization):** Decompose 2–4 curated high-lift profiles into normalized **camber line $y_c(s)$** and **thickness distribution $t(s)$**, then blend via simplex weights `w` (**1–3 extra dimensions** per element vs. 16+ CST weights). Blending camber and thickness separately (rather than raw `(x, y)` coordinates) prevents aft-section self-intersections on thin reflex airfoils like `s1223` and guarantees strictly positive interior thickness everywhere.
- **Mode C — CST (Class-Shape Transformation):** Optional Bernstein-polynomial weights for fine local shape tuning.

### 4.3 Exact TE-Relative Multi-Element 2D Layout
Chain each downstream element relative to the **upstream element's trailing edge (TE)** (informed by Zerihan & Zhang 2001–2003 and FSAE multi-element studies):

- **Mainplane (Element 0):**
  - `airfoil` (name, morph weights, or CST), `chord` ($c_0$), `aoa_deg` ($\alpha_0$), `te_thickness_mm` (default `1.5–1.8 mm`).
  - **`anchor_mode`:**
    - `"auto_pack"` *(recommended for Rear Wings)*: After laying out the full multi-element stack in relative coordinates, translate the stack inside `rules_box` so the aft-most / top-most point packs cleanly against the rear-top corner (with configurable margin). This prevents sweeping high `flap1`/`flap2` AoAs from needlessly pushing valid stacks out of `rules_box`.
    - `"fixed"` *(default for Front Wings with explicit `ride_height`)*: Anchor mainplane LE at explicit `(z0, y0)` (or include `(z0, y0)` in `design_space`).
- **Flap $i$ ($i = 1, 2, \dots$):**
  - `airfoil`, `chord_ratio` ($c_i / c_0$) or explicit `chord`, `te_thickness_mm` (default `1.5 mm`).
  - `aoa_deg` ($\alpha_i$, monotonically increasing: $\alpha_0 < \alpha_1 < \alpha_2$).
  - `slot_overlap` ($o_i$): streamwise LE placement `z_le = te_z + slot_overlap` (typical optimum: **-1.0% to +2.5%** of upstream chord).
  - `slot_gap` ($g_i$): **exact** shortest Euclidean distance from Element $i-1$'s TE to Element $i$'s surface (typical optimum: **1.0%–3.0%** of upstream chord; hard floor **$\ge 8\text{ mm}$**).
  - **Exact placement solver:** Fix `z_le = te_z + slot_overlap` and solve `y_le` by **bracketed 1D bisection (`< 0.2 ms`)** strictly on the valid suction-side half-space (above upstream TE for inverted wings) until exact point-to-curve distance equals `slot_gap` with zero polygon intersection.
- **Optional Gurney Flap** on final element TE:
  - `height_mm` (`0` = off, typical `4–12 mm`).
  - **Meshability deadband:** Values below `gurney_min_height_mm` (default `3.0 mm`) are snapped cleanly to `0.0` (off), and active Gurney flaps enforce `gurney_thickness_mm >= 1.5 mm` so tiny sub-cell stubs never spike `snappyHexMesh` skewness.

### 4.4 Unified Multi-Station 3D Model, Fair Endplate Policy & Clean Junction Rule
Both Rear and Front Wings share a single `WingGeometry` dataclass built from `stations: list[StationSpec]`:
- **Rear Wing (Phase 1):** 2 identical stations at `x = 0` and `x = half_span` → structured extrusion + endplate at `x = half_span`.
- **Front Wing (Phase 3):** 3–4 spanwise stations (inboard nose section, mid-span downforce section, outboard tire-outwash section) lofted smoothly along `+x`, plus endplate and footplate.
- **Endplate sizing & FSAE edge-radius policy (`endplate_mode`):**
  - **`"fixed_box"` (default — scientifically fair):** Fixed regulation-filling endplate sized to the study's `rules_box` `(z, y)` bounds so endplate area stays **constant across all trials** (prevents high-AoA designs from getting "free" extra endplate area, and matches real FSAE practice).
  - **`"auto_envelope"` (opt-in):** Endplate tightly envelopes all elements + margin (clipped to `rules_box`), useful when explicitly minimizing endplate mass/area.
  - **Scrutineering-legal leading edge:** Round the forward-facing endplate edge with radius `thickness_m / 2` (default `thickness_m = 0.006 m` → `3 mm` vertical edge radius, matching FSAE/FSG `T.7`/`T.8`).
- **Zero-Overlap Wing-Endplate Junction Rule (for healthy `snappyHexMesh` `addLayers`):**
  - Naive overlapping closed STLs (extending wings 2–3 mm *into* the endplate) confuse `snappyHexMesh` medial-axis normal smoothing and collapse prism layers at the 90° wing-endplate corner.
  - Because the inner face of a flat endplate is a single plane `x = x_ep_in`, `stl_builder.py` performs an exact **pure-NumPy planar trim**: wing elements terminate cleanly *at* `x = x_ep_in` (no cap inside the endplate), and the inner endplate face is triangulated around the exact matching airfoil cutouts (constrained 2D triangulation) so the combined multi-region ASCII STL (`solid mainplane`, `solid flap1`, `solid flap2`, `solid endplate`) is **strictly watertight with 0 internal overlaps, 0 open edges, and exact shared junction edges**.
  - Set RapidFOAM's `snap.multiRegionFeatureSnap: true` so `snappyHexMesh` snaps explicitly to the inter-region wing-endplate junction curves, and verify prism layer coverage at the junction in Phase 1.

---

## 5. Pre-CFD Geometry, Rules & Meshability Gate (`< 10 ms`)

Every candidate passes `geometry/constraints.py` before STL export or OpenFOAM runs:
1. **Element collision & minimum clearance:** Exact 2D polygon-to-polygon minimum distance between all adjacent elements (`>= min_element_clearance_m`, e.g. `6 mm`).
2. **Slot-gap feasibility:** `slot_gap >= min_slot_gap_m` (default `8 mm`; RapidFOAM's `auto_gap: true` automatically refines narrow slots).
3. **Interior thickness, structural spar & trailing-edge meshability:**
   - **Vectorized positive thickness:** `y_upper(s) - y_lower(s) >= t_min(s)` across the entire chord (eliminates morphing/CST crossovers).
   - **Structural spar floor:** `max_thickness >= min_spar_thickness_mm` per element (e.g. `>= 12 mm` on flaps / `>= 25 mm` on mainplane) so optimized wings remain buildable and can pass FSAE `T.8.3` 200 N / 10 mm rigidity tests.
   - **Trailing-edge meshability rule (validated on OpenFOAM v2606):** Enforce `te_thickness >= max(1.5 mm, 1.5 * finest_edge_cell)` — our live `naca0012_wing_a8` benchmark proved sub-cell TEs (`0.5 mm` vs `0.94 mm` edge cell) spike skewness (`1.97 → 4.57`) and degrade `Cl`.
   - **FSAE/FSG safety edge radii (configurable):** Enforce vertical forward-facing endplate radius `>= 3.0 mm` and optional horizontal LE radius check/floor (`min_le_radius_mm`, e.g. `5.0 mm` for scrutineering-ready CAD or `0.0` during raw airfoil screening).
4. **Endplate containment, stepped FSAE rules box & tire keep-out zones:** Every element vertex must lie inside the endplate `(z, y)` outline (for Rear Wings), every element + endplate vertex must lie strictly inside `rules_box` (supporting stepped height-dependent zones for FSAE `1.2 m` vs FSG `1.1 m` / width rules), and zero vertices may intersect any configured `keepout_boxes` (e.g. `75 mm` wheel/tire keep-out zones).
5. **Watertight STL self-check:** Every generated multi-region STL is verified to have **0 unmatched half-edges**, **0 degenerate triangles**, **0 self-intersections**, and positive outward signed volume before writing.

---

## 6. RapidFOAM Integration Contract

All RapidFOAM calls live in `src/rapidwing/cfd/rapidfoam_adapter.py` and `evaluator.py`, matching RapidFOAM's shipped public APIs (`../RapidFOAM/src/rapidfoam`):

1. **Case generation (`rapidfoam.casegen.builder.build_case_from_dict`):**
   - Call `build_case_from_dict(cfg, project_dir=study_dir, stl_paths=stl_map, case_dir=trial_case_dir)` with:
     - **Proportioned fixed `domain_box`** and **fixed `base_cell_size`** across trials (prevents `blockMesh` grid shifts from injecting discretization noise while keeping `fast` runs at **~1.8–2.5M cells / ~15–20 min on 16 cores**).
     - **`force_refs: {"Aref": 1.0, "lRef": 1.0, "CofR": [...]}`** fixed across all trials so `cl`/`cd` represent true **$C_L A$ and $C_D A$** (directly comparable if chord/span vary and plug-and-play for lap-time simulators).
     - **`snap.multiRegionFeatureSnap: true`** to cleanly capture inter-region wing-endplate junctions.
     - **`mesh_params.auto_gap: true`** (refines narrow wing slots automatically; `evaluator.py` logs `cell_count` and achieved refinement level per trial to flag any discrete `L5 → L6` mesh-level jumps).
     - **`flow.ground_mode`:** `"slip"` for standalone Rear Wings; **`"moving"`** (plus `layers.ground_layers: true`) **mandatory** for Phase 3 ground-effect Front Wings so a stationary floor boundary layer never chokes suction.
     - **`turbulence.intensity`:** Configurable (default `0.005` clean freestream; configurable up to `0.05–0.10` for dirty-air rear-wing robustness checks).
     - **`field_outputs.wall_shear_stress: true`** (RapidFOAM default) for 3D suction-side stall/separation diagnostics.
     - **`solver.reconstruct: "none"`** during Stage 1 exploration (zero reconstruction overhead, minimal HPC disk usage while keeping all `postProcessing/` forces and logs), and **`"latest"`** during Stage 2 verification.
     - **`monitor.fail_on_divergence: true`** (RapidFOAM default — exits code `2` and writes `monitor_status.json` immediately on blow-up).
     - **`slurm.exclude`** configured (e.g. `"cpu-dx360m4-[01-02]"` to skip non-AVX2 nodes) + automatic single retry on SLURM `NODE_FAIL` / `SIGILL`.

2. **Evaluation (`rapidfoam.postproc.summary.evaluate_case` + RapidWing `evaluator.py`):**
   - `evaluate_case(trial_case_dir)` provides `usable`, `status`, full-model `forces.drag_N`, `forces.downforce_N`, `forces.ld_ratio`, `forces.cd` ($C_D A$), `forces.cl` ($C_L A$), `forces.parts[elem]`, `mesh` (`stats`, `layers`, `fatal_issues`), `yplus`, and `surface`.
   - RapidWing's `evaluator.py` computes the optimization-specific statistics directly from RapidFOAM's `postProcessing/` files (zero edits to RapidFOAM):
     - Rolling window **`std_pct`**, half-window **`drift_pct`**, and autocorrelation-aware **`sem`** (standard error of the mean) from raw `forces` time series via `rapidfoam.postproc.forces` helpers.
     - Pitching moment **`cm`** and center of pressure **`cop_z`** from `forceCoeffs` / `forces` moment columns.
     - Optional **separated surface area fraction** (suction-side streamwise backflow `wallShearStress_z > 0`) to detect mid-span 3D stall before global downforce rolls over.

3. **Convergence, Observation-Noise & Hidden-Constraint Policy:**
   - **`status == "converged"`** (`usable == True`) → **Feasible** (`feasible = 1`). Update objective GPs with measured `(DF, Drag)` and observation variance `train_Yvar = sem**2`, and update feasibility GP with `1`.
   - **`status == "completed"`** (`usable == True`) with **`drift_pct < 1.5%` and `std_pct < 5.0%`** (stationary steady-RANS limit-cycle oscillation around a stable mean) → **Feasible** (`feasible = 1`). Pass actual `sem**2` so `qLogNEHVI` weights noisy high-AoA points appropriately instead of discarding them.
   - **`status == "diverged"`**, **`usable == False`**, or **`drift_pct >= 1.5%`** (monotonically drifting — biased mean) → **Hidden-Constraint Failure** (`feasible = 0`). **Do NOT insert into the objective GPs** (never poisons force surrogates), **DO insert into the feasibility GP** so `qLogNEHVI` actively avoids re-sampling crashed/stalled regions (optionally auto-extending `end_time` on high-potential drifting points).

4. **Mandatory Phase 1 Low-Re Fidelity Rank-Correlation Gate:**
   - At `20 m/s`, element Reynolds numbers are low (`mainplane` $Re \approx 4.5\times 10^5$, `flap1` $Re \approx 2.7\times 10^5$, `flap2` $Re \approx 1.9\times 10^5$), where `s1223`/`e423` are sensitive to laminar separation bubbles and slot-jet mixing.
   - RapidFOAM's `fast` preset targets `y+ ~ 50` (5 layers, Spalding wall functions), `standard` targets `y+ ~ 30` (8 layers), and `fine` targets `y+ ~ 1` (20 layers).
   - **Before launching any 48-trial `fast` BO campaign**, Phase 1 runs the 5-point `flap2.aoa_deg` sweep at both `fast` and `standard` (and spot-checks `fine` / $y^+ \approx 1$) to verify Spearman rank correlation ($\rho \ge 0.85$) on Downforce, Drag, and stall AoA.

5. **Provenance & NFS-Safe SQLite Persistence (`optimize/store.py`):**
   - Every trial stores a deterministic content hash of `(WingDesign, cfd_config, rapidwing_git_sha, rapidfoam_git_sha)` so resumes skip duplicate work and every result is fully reproducible.
   - RapidWing owns a single-writer SQLite study database using rollback journal (`PRAGMA journal_mode=DELETE; PRAGMA busy_timeout=30000;`) to stay corruption-free on HPC NFS/Lustre filesystems.

---

## 7. Optimization Strategy & Objectives

### 7.1 Optimizer: Direct BoTorch `qLogNEHVI` + Feasibility GP (with Async SLURM Dispatch)
- **Mode A — Primary engine (local workstation + `SshSlurmRunner`):**
  - **Direct BoTorch `qLogNoisyExpectedHypervolumeImprovement` (`qLogNEHVI`, Ament et al. 2023):** Avoids classic `qNEHVI` vanishing gradients and Optuna `BoTorchSampler`'s lack of native `train_Yvar` / joint batch support.
  - **Surrogate model:** `ModelListGP` with independent Matérn-5/2 `SingleTaskGP(train_X, train_Y, train_Yvar=sem**2)` per objective, plus a **feasibility GP** modeling black-box CFD viability (`feasible ∈ {0, 1}`) passed as an outcome constraint.
  - **Reference point (`ref_point`) & minimum downforce floor:** Anchored explicitly in `study.json` (or auto-derived from the nadir of feasible Sobol warmup trials minus margin, combined with `min_downforce_N`) so hypervolume optimization focuses on race-relevant high-downforce trade-offs instead of near-zero-drag flat plates.
  - **Asynchronous SLURM dispatch (default):** Maintain up to `max_concurrent` (`2–4`) active SLURM jobs; whenever a slot frees up, generate the next candidate conditioned on currently running `X_pending` designs so slow/queued jobs never stall the whole batch. Synchronous batching (`q = 4`) remains available as an opt-in mode.
  - Maps a tight 3D Pareto front in **30–60 total CFD runs** (e.g. 16 Sobol warmup + 32 `qLogNEHVI`).
- **Mode B — Lightweight on-HPC engine (`SlurmRunner` in `tmux`):**
  - Pure-Python `optuna` (`QMCSampler` Sobol warmup → `NSGA-II` / `TPESampler`, zero PyTorch dependency) reading/writing the exact same RapidWing SQLite store.

### 7.2 Objectives & Lap-Time Selection
- Always optimize the **2-objective Pareto front**: maximize `downforce_N` ($C_L A$), minimize `drag_N` ($C_D A$), while logging `cm`, `cop_z`, per-element forces, and suction-side separation on every trial.
- Overlay **iso-lap-time contours** on the Pareto report using team-calibrated sensitivity weights:
  $$J = \text{Downforce} - k \cdot \text{Drag}$$
  *(Typical FSAE values: $k \approx 0.5$ Skidpad, $k \approx 1.5\text{–}3.0$ Autocross/Endurance.)*
- **Optional aero-balance & robustness constraints:** Support optional `cop_z` bounds or ride-height pitch-sensitivity limits (`|dCoP/dh|`) in `study.json`.
- **Multi-point Stage 2 robustness checks** on top-$K$ Pareto winners:
  - **Rear Wing:** DRS closed (max Downforce) + DRS open (max Drag reduction) + optional dirty-air elevated turbulence check.
  - **Front Wing:** Nominal ride height + braking dive (`-10 mm` / `+1°` pitch) with moving ground to guard against Zerihan & Zhang ground-effect stall.

### 7.3 Multi-Fidelity Pipeline
| Stage | Fidelity / Solver | Budget | Purpose |
| :--- | :--- | :--- | :--- |
| **Stage 0** *(Phase 3, optional)* | 2D `Gmsh` hybrid BL + OpenFOAM `simpleFoam` (`~30 s/eval`) | 100–200 evals | Screen airfoil pairings and relative slot gap/overlap trends. **Note:** Low-AR 3D FSAE wings ($AR \approx 1.5$) stall **5°–15° later** than 2D due to induced downwash—always apply a `+5° to +12°` upper AoA margin when lifting 2D bounds to 3D; never hard-clip 3D AoA bounds at 2D stall. |
| **Stage 1: 3D Exploration** | RapidFOAM `fidelity: "fast"`, `reconstruct: "none"` (`~2M cells`, `~15–20 min`) | 12–16 Sobol warmup + 24–44 async `qLogNEHVI` (`max_concurrent = 4`) | Map 3D Downforce-vs-Drag Pareto front with real tip vortices & endplates (gated by Phase 1 fidelity rank-correlation check). |
| **Stage 2: 3D Verification** | RapidFOAM `fidelity: "standard"` (`y+ ~ 30`) + optional `fine` (`y+ ~ 1`) spot-check, `reconstruct: "latest"` | Top 3–5 Pareto candidates (+ DRS / braking-dive checks) | Remove coarse-mesh bias, confirm `y+`, boundary-layer coverage & separation, export smooth NURBS SolidWorks `.step`. |

---

## 8. Example `study.json`

```json
{
  "study_name": "rw26_3elem_opt",
  "wing_type": "rear",
  "half_span": 0.48,
  "anchor_mode": "auto_pack",
  "endplate": {
    "mode": "fixed_box",
    "thickness_m": 0.006,
    "junction_mode": "planar_trim",
    "le_radius_m": 0.003
  },
  "rules_box": {
    "min": [0.0, 0.50, -0.50],
    "max": [0.50, 1.20, 0.25]
  },
  "keepout_boxes": [],
  "constraints": {
    "min_slot_gap_m": 0.008,
    "min_element_clearance_m": 0.006,
    "min_te_thickness_mm": 1.5,
    "min_le_radius_mm": 0.0,
    "min_spar_thickness_mm": 12.0,
    "gurney_min_height_mm": 3.0,
    "gurney_thickness_mm": 1.5,
    "min_monotone_aoa_deg": 5.0
  },
  "elements": [
    { "name": "mainplane", "airfoil": "s1223", "chord": 0.34, "te_thickness_mm": 1.8, "min_spar_thickness_mm": 24.0 },
    { "name": "flap1",     "airfoil": "e423",  "chord": 0.20, "te_thickness_mm": 1.5, "min_spar_thickness_mm": 14.0 },
    { "name": "flap2",     "airfoil": "e423",  "chord": 0.14, "te_thickness_mm": 1.5, "min_spar_thickness_mm": 10.0 }
  ],
  "design_space": {
    "mainplane.aoa_deg":  [0.0, 14.0],
    "flap1.aoa_deg":      [18.0, 42.0],
    "flap1.slot_gap":     [0.010, 0.030],
    "flap1.slot_overlap": [-0.005, 0.025],
    "flap2.aoa_deg":      [40.0, 68.0],
    "flap2.slot_gap":     [0.008, 0.025],
    "flap2.slot_overlap": [-0.005, 0.020],
    "gurney.height_mm":   [0.0, 12.0]
  },
  "cfd": {
    "explore_fidelity": "fast",
    "verify_fidelity": "standard",
    "verify_top_k": 5,
    "velocity": 20.0,
    "ground_mode": "slip",
    "turbulence_intensity": 0.005,
    "force_refs": { "Aref": 1.0, "lRef": 1.0, "CofR": [0.0, 0.85, -0.15] },
    "domain_box": { "min": [0.0, -1.5, -4.5], "max": [2.0, 2.5, 2.0] },
    "base_cell_size": 0.045,
    "mesh_params": { "auto_gap": true, "max_surface_level": 6 },
    "snap": { "multiRegionFeatureSnap": true },
    "n_procs": 16,
    "slurm": { "exclude": "cpu-dx360m4-[01-02]" }
  },
  "optimization": {
    "sampler": "qlognehvi",
    "dispatch": "async",
    "max_concurrent": 4,
    "warmup_sobol_trials": 16,
    "n_trials": 48,
    "min_downforce_N": 80.0,
    "ref_point": { "downforce_N": 60.0, "drag_N": 180.0 },
    "lap_time_drag_weight_k": 2.0,
    "max_accept_drift_pct": 1.5,
    "max_accept_std_pct": 5.0,
    "objectives": [
      { "metric": "downforce_N", "direction": "maximize" },
      { "metric": "drag_N",      "direction": "minimize" }
    ]
  }
}
```

---

## 9. Phased Implementation Roadmap

### Phase 1 — Parametric 3-Element Rear Wing Generator, Clean STL/STEP & RapidFOAM Verification
- Curated FSAE `.dat` airfoil library + smooth cubic B-spline fit + camber-thickness morphing + finite TE / optional LE radius (`geometry/airfoil.py`).
- Exact bracketed-bisection TE-relative 2D layout + `auto_pack` (`geometry/section.py`), unified smooth `WingGeometry` (`geometry/wing.py`), and `< 10 ms` pre-CFD gate including spar thickness, Gurney deadband, FSAE boxes & keep-outs (`geometry/constraints.py`).
- Pure-NumPy watertight multi-region ASCII STL generator with **planar-trimmed zero-overlap wing-endplate junction** (`cad/stl_builder.py`, verified with 0 open edges & live OpenFOAM `surfaceCheck -checkSelfIntersection` + `addLayers` junction coverage) + optional `build123d` **smooth NURBS** SolidWorks `.step` exporter (`cad/step_exporter.py`) with `< 0.1 mm` STL-vs-STEP parity test.
- `rapidfoam_adapter.py` (fixed `Aref=1.0`, `multiRegionFeatureSnap=true`), `LocalRunner` + `SlurmRunner` + `SshSlurmRunner`, and `evaluator.py` (computing `drift_pct`/`std_pct`/`sem`, `Cm`/`CoP`, separation, and mesh-level diagnostics).
- CLI: `rapidwing generate`, `rapidwing validate`, `rapidwing sweep`, `rapidwing export --step`.
- **Phase 1 Exit Gate:** Run a 5-point `flap2.aoa_deg` sweep on HPC at both `fast` and `standard` fidelity (verify Spearman rank correlation $\rho \ge 0.85$ and healthy `addLayers` coverage at the endplate junction) + inspect smooth NURBS `.step` in SolidWorks.

### Phase 2 — Closed-Loop Async `qLogNEHVI` Optimizer & Reporting
- Resumable NFS-safe RapidWing SQLite store with trial provenance hashing (`optimize/store.py`).
- Direct BoTorch `qLogNEHVI` driver with `ModelListGP(SingleTaskGP(..., train_Yvar=sem**2))`, separate **feasibility GP** for hidden CFD failures, `ref_point` / `min_downforce_N`, and **asynchronous `X_pending` SLURM dispatch** + pure-Python `optuna` on-HPC fallback (`optimize/driver.py`).
- Pareto report with iso-lap-time contours (`DF - k·Drag`), $C_L A$ / $C_D A$, per-element force & `CoP` breakdown, automatic `fast → standard` (and optional `fine` $y^+ \approx 1$) verification of top-$K$ winners, and `.step` bundle export (`optimize/report.py`).

### Phase 3 — Fast 2D `Gmsh`+OpenFOAM Pre-Screener, Front Wing Ground Effect & DRS
- Stage 0 2D hybrid quad-BL `Gmsh` → `gmshToFoam` → `simpleFoam` pre-screener (`cfd/screen_2d.py`) with automatic `+5° to +12°` 3D low-AR downwash AoA margin.
- Multi-station 3D lofting for ground-effect Front Wings (spanwise twist/chord/sweep + footplate + mandatory `ground_mode: "moving"` + `ground_layers: true`) + 2-point braking-dive ride-height robustness check.
- 2-point Rear Wing DRS (open vs. closed) + dirty-air turbulence optimization and optional CST shape refinement.
