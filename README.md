# RapidWing

[![CI](https://github.com/tadtapongc/RapidWing/actions/workflows/ci.yml/badge.svg)](https://github.com/tadtapongc/RapidWing/actions/workflows/ci.yml)

Parametric **Formula Student (FSAE / FSG) multi-element Front & Rear Wing** CAD generator and multi-objective CFD optimization framework, cleanly coupled to [RapidFOAM](https://github.com/tadtapongc/RapidFOAM) (OpenFOAM v2606).

![RapidWing Web Studio — 3D Multi-Element Front Wing Designer](docs/screenshots/studio_front_wing_3d.png)

<table>
  <tr>
    <td align="center" width="50%">
      <img alt="2D Airfoil Cross-Section and FSAE Rules Gate" src="docs/screenshots/studio_wing_2d.png" />
      <br /><sub><b>2D Airfoil &amp; Rules Gate</b> (exact slot gap/overlap &amp; FSAE rules box in &lt;30 ms)</sub>
    </td>
    <td align="center" width="50%">
      <img alt="3D Rear Wing Designer" src="docs/screenshots/studio_wing_3d.png" />
      <br /><sub><b>3D Rear Wing Builder</b> (3-element B-spline lofting, endplates &amp; Gurney flap)</sub>
    </td>
  </tr>
  <tr>
    <td align="center" width="50%">
      <img alt="CFD Setup — Wind Tunnel and RapidFOAM Mesh Plan" src="docs/screenshots/studio_cfd_setup.png" />
      <br /><sub><b>CFD Setup &amp; Mesh Plan</b> (live RapidFOAM wind tunnel, wake boxes &amp; y+ preview)</sub>
    </td>
    <td align="center" width="50%">
      <img alt="Optimization and Sweep Launcher" src="docs/screenshots/studio_launcher.png" />
      <br /><sub><b>Optimization Launcher</b> (design bounds, Sobol pre-check, BoTorch/Optuna &amp; SLURM)</sub>
    </td>
  </tr>
</table>

---

## Key Features

- **Single-source smooth B-spline geometry (`WingGeometry`):**
  - Curated UIUC/FSAE airfoil library (`s1223`, `e423`, `ch10`, `fx74cl5140`, `goe417a`, `naca0012`), camber-thickness morphing, Kulfan CST perturbations, finite TE closure, and optional FSAE LE radius blending.
  - Exact TE-relative multi-element 2D placement via bracketed 1D bisection (`slot_gap` + `slot_overlap`), `auto_pack` / `ride_height` anchoring, Gurney flap fusion, and multi-station 3D lofting with ground-effect footplates.
- **Pure-NumPy watertight STL engine + smooth NURBS SolidWorks `.step` export:**
  - Zero OCCT/glibc dependency on HPC clusters; every per-part STL (`mainplane.stl`, `flap1.stl`, `flap2.stl`, `endplate.stl`, `footplate.stl`) and optional zero-overlap planar-trimmed combined STL is verified for `0` open edges, `0` degenerate triangles, and positive outward volume.
  - Optional workstation `build123d` exporter lofts smooth NURBS surfaces (3 analytical faces per element in SolidWorks) verified to `< 0.1 mm` STL-vs-STEP Hausdorff parity.
- **Fast pre-CFD geometry & rules gate (`< 15 ms`):** Rejects collisions, narrow slot gaps, sub-cell TEs, thin spars, FSAE/FSG rules-box violations, and tire keep-out intrusions at zero CFD cost.
- **Closed-loop multi-objective optimization & resumable HPC execution:**
  - **Mode A (Workstation → SSH SLURM):** Direct BoTorch `qLogNEHVI` with per-trial observation noise (`train_Yvar = sem²`), a separate **Feasibility GP** for hidden CFD failures, and asynchronous `X_pending` SLURM dispatch.
  - **Mode B (On-HPC Head Node):** Lightweight pure-Python `optuna` (or built-in SciPy RBF-HVI fallback) sharing the same NFS-safe SQLite study database with provenance hashing.
  - Stage 2 `fast → standard` verification with Spearman rank-correlation checks, plus multi-point **DRS-open** (Rear Wing) and **braking-dive** (Front Wing) checks.
  - Optional **Stage 0 2D `Gmsh` + OpenFOAM pre-screener** with explicit `+5°–12°` low-AR 3D downwash AoA margin lifting.

---

## Installation

RapidWing imports `rapidfoam` as a standard editable sibling dependency (`../RapidFOAM`):

```bash
python3 -m venv .venv
source .venv/bin/activate

pip install -e ../RapidFOAM
pip install -e .
```

Install optional extras as needed:

```bash
# Workstation: BoTorch qLogNEHVI + SolidWorks .step export
pip install -e ".[bo,step]"

# HPC head node (lightweight pure-Python, no PyTorch/OCCT)
pip install -e ".[hpc]"

# Stage 0 2D Gmsh meshing + pytest
pip install -e ".[2d,dev]"
```

---

## Quick Start

### Launch RapidWing Web Studio (1-Click)

Double-click **`run_app.bat`** (Windows) or run **`./run_app.sh`** (Linux/macOS). It automatically sets up `.venv`, installs dependencies, and opens **RapidWing Studio** at `http://127.0.0.1:8001` with six tabs: Wing designer, CFD setup, Optimization, Cluster & jobs, Pareto & sweeps, and Archive & compare.

### 1. Validate a baseline wing (`< 15 ms`)

```bash
rapidwing validate studies/rear_wing_3elem.json

# Override parameters on the fly
rapidwing validate studies/rear_wing_3elem.json \
  --set flap2.aoa_deg=58 --set flap2.slot_gap=0.014 --set gurney.height_mm=8
```

### 2. Generate watertight STLs + a RapidFOAM OpenFOAM case

```bash
# 3-element Rear Wing
rapidwing generate studies/rear_wing_3elem.json \
  --out runs/rw_baseline --combined --build-case --fidelity fast

# Multi-station ground-effect Front Wing (moving ground + footplate)
rapidwing generate studies/front_wing_ground.json \
  --out runs/fw_baseline --build-case --fidelity fast
```

### 3. Run a 1D parameter sweep (fidelity rank-correlation check)

```bash
rapidwing sweep studies/rear_wing_3elem.json \
  --param flap2.aoa_deg \
  --values 44,50,56,62,68 \
  --out runs/sweep_flap2_fast \
  --build-cases \
  --fidelity fast
# Add --run slurm on HPC to submit automatically via sbatch
```

### 4. Run closed-loop multi-objective optimization

Resumable across interruptions via `runs/<study>/study.db` (zero duplicate CFD runs):

```bash
# Mode A: Local workstation (BoTorch qLogNEHVI) -> SSH SLURM on escience0
rapidwing optimize studies/rear_wing_3elem.json \
  --out runs/rw26_opt \
  --runner ssh \
  --sampler qlognehvi \
  --verify \
  --multipoint \
  --export-step \
  --ssh-host escience0 \
  --ssh-user <your_hpc_user> \
  --ssh-remote-root /work/home/<your_hpc_user>/rapidwing_runs

# Mode B: Directly on HPC head node inside tmux (pure-Python Optuna)
rapidwing optimize studies/rear_wing_3elem.json \
  --out runs/rw26_opt \
  --runner slurm \
  --sampler optuna \
  --verify \
  --multipoint
```

### 5. Generate Pareto report & SolidWorks `.step` winners

```bash
rapidwing report studies/rear_wing_3elem.json --run-dir runs/rw26_opt --export-step
```

Outputs in `runs/rw26_opt/report/`:
- `report.md` — Pareto frontier table, Skidpad (`k=0.5`) / Autocross (`k=2.0`) / Endurance (`k=3.0`) discipline winners, and `fast → standard` Spearman correlation
- `pareto_iso_laptime.svg` — vector Downforce vs. Drag Pareto plot with iso-lap-time contours ($J = \text{DF} - k \cdot \text{Drag}$)
- `pareto.csv`, `all_trials.csv`, `summary.json`
- `winners/` — top-$K$ design JSONs, watertight STLs, and smooth NURBS SolidWorks `.step` assemblies

Export a single `.step` directly (requires `pip install -e ".[step]"`):

```bash
rapidwing export studies/rear_wing_3elem.json \
  --step runs/winner.step \
  --set flap2.aoa_deg=56 --set gurney.height_mm=8
```

### 6. Optional Stage 0 2D Pre-Screening

```bash
rapidwing screen2d studies/rear_wing_3elem.json \
  --out runs/rw_screen2d \
  --n-samples 32 \
  --aoa-margin-deg 8.0
```

---

## Development & Tests

```bash
PYTHONPATH=src:../RapidFOAM/src pytest -v
```

The [wiki](wiki/index.md) covers the architecture, conventions and developer guide. Changes are listed in
[CHANGELOG.md](CHANGELOG.md), and [AGENTS.md](AGENTS.md) holds the rules for AI coding agents.

## License

MIT. See [LICENSE](LICENSE).
