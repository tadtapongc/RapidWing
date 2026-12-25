# Changelog

All notable changes to RapidWing will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). There are no
releases yet; users install from git. Earlier changes are in the git history.

## [Unreleased]

### Added
- Studio: cluster members, as in RapidFOAM. Each member's runs and studies live in
  `<team folder>/<member>/RapidWing`, the queue shows whose job is whose, and you can only cancel
  your own. Leave the member blank for the old shared folder.
- Studio: RapidFOAM Studio's cluster login: import or export the team's profile file (the same file
  works in both), password or private key, one-click passwordless login, status badges, and a list to
  choose or create your member folder. RapidFOAM's private key is offered for the same login. It reconnects when the Studio opens, unless you untick that.
- Studio: "Cluster & jobs" tab, as in RapidFOAM: the queue with owners, cores, memory and wait reasons,
  how much of the QoS limit is in use, free capacity and measured solver speed per node, and whether a case of the open study
  fits now. The queue moved here from the Pareto tab.
- Studio: "Can I trust this result?" panel for each trial: run outcome, drift and spread, mesh
  limits, y+ and the optimizer's own gate, with one verdict.
- Studio: requests from other websites or a non-local host are refused.
- `report.md` and `summary.json` compare each verified winner with its off-design run (DRS open or
  braking dive).
- Studies: a warning lists unknown keys, and an unknown design variable or `--set` key stops with an
  error instead of being ignored.
- Golden snapshots of the generated RapidFOAM config (`tests/golden/`).
- `AGENTS.md`, `wiki/` and this changelog replace the old agent notes and `docs/KNOWLEDGE_BASE.md`.

### Changed
- Studio: every cluster run (single case, grid study, sweep, optimization) is generated on the cluster
  with the same code as on this computer. The Studio syncs RapidWing and RapidFOAM to
  `<member folder>/.code/` when it connects and before each launch, and the Cluster & jobs tab shows
  the synced version. The cluster needs no checkout of its own, only a folder with a Python `.venv`.
  A sweep now continues if the Studio closes.
- Studio: redesigned to match RapidFOAM Studio: graphite surfaces, one accent for data, sentence
  case, docked action bars, and one colour per wing part in every chart, the 2D section and 3D.
- Studio: deleting, discarding edits and cancelling a SLURM job ask first, in the app's own dialogs.
- Studio: Three.js and Chart.js ship with the app, so 3D and charts work offline.
- Keep-out boxes are checked along the whole span, including the endplate and footplate.
- `rear_wing_3elem` study: 1 N of drag now counts as 0.5 N of downforce when picking the best wing (was 2),
  and the optimizer's reference point is 350 N downforce and 220 N drag (was 60 and 180). Both come from a
  simple lap time model with typical Formula Student values, not from a measured car.

### Removed
- Studio: the "Optimizer on this computer → SSH SLURM" mode, which generated its cases here. Use "On
  the cluster, detached"; the CLI's `--runner ssh` is unchanged.
- Studio: the light theme. The exported design report stays white for printing.

### Fixed
- SLURM: the automatic time limit is now based on the slowest cluster node, so a full run fits there with a
  margin. On 16 cores, `standard` goes from 38 to 52 hours and `fast` from 9 to 12. Before, a `standard`
  run on that node could hit the limit and count as a failed design.
- Optimizer: a cancelled job, or one lost to node failures, no longer counts as a bad design. The trial is
  marked `JOB_LOST`, uses no trial from the budget and is not shown to the optimizer, so another design
  runs in its place. Exploration stops with the reason when several jobs in a row are lost (at least 3, or
  `max_concurrent` if larger), so cancelling every job stops the study; start it again to continue. Jobs
  that hit the time or memory limit still count as failed designs.
- Optimizer on the cluster: BoTorch in the container could not see the airfoil files, so it rejected every
  design and the study quietly continued with random (Sobol) designs only. The airfoil folder is now
  mounted, and a container that cannot build an already finished design stops the study with the reason.
- Grid study: every mesh now keeps the refinement level settings of the coarsest one. Before, the wing
  surface could get coarser on a finer mesh, and the finest mesh passed the cell limit before the wing
  was refined. The cell, time and memory limits now grow with the mesh. Known problem: the background
  cells shrink by the same ratio, but the wing surface cells do not, because snappyHexMesh still chooses
  within each surface's level range. Don't calculate a Richardson estimate from these meshes yet. The
  default is `fast` with 20, 26 and 34 cells per length. The "Co-refine surface levels" option is gone,
  because the surface is always refined. Results of earlier grid studies are not reliable.
- Studio: a sweep on the cluster uses the study and code on this computer, not older copies there.
- Studio: the cluster queue shows each job's time and node; both columns were empty.
- SSH runs: trials no longer share a folder on the cluster, and studies sharing a remote root don't
  collide.
- SLURM: a failed `squeue` or `sacct` call no longer counts as a finished job, and the id of a
  resubmitted job is saved, so a restart finds it.
- Off-design cases run on the same mesh fidelity as the design they are compared with.
- Exploration stops with the last rejection reason when no valid design can be found, instead of
  looping forever.
- A flap set by `chord_ratio` follows a varied mainplane chord.
- STEP files are written in millimetres.
- Studio: names from studies, runs, logs and the cluster are escaped before they are shown, and
  remote logs can only be read inside the RapidWing folder.
