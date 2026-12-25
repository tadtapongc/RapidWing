# Wiki log

## [2026-12-22] init | Initialized wiki

## [2026-12-22] auto | Move the knowledge base into the wiki

Split `docs/KNOWLEDGE_BASE.md` into six pages and deleted it, following RapidFOAM's layout. Corrected
what had gone stale: unknown study keys now warn, Three.js and Chart.js are vendored, and the
Studio page describes the redesigned dark-only UI and the local-only guard.

## [2026-12-22] auto | Document cluster members

Added the per-member cluster folders, job ownership and auto-connect to the Studio page.

## [2026-12-22] auto | Cluster login ported from RapidFOAM

Rewrote the login part of the Studio page: same dialog and profile file as RapidFOAM Studio, with the
three differences and the auto-connect rule.

## [2026-12-22] auto | Cluster tab and code on the cluster

Added the Cluster & jobs tab and a "Code on the cluster" section to the Studio page: every cluster
run is generated there, with code synced from this computer per version.

## [2026-12-22] lint | Fix stale cluster notes and import exceptions

Corrected the shared-folder, `.venv`, node speed and CI lint notes, and the list of RapidFOAM import
exceptions. Added the uncommitted-edits warning, the missing modules, scripts and folders.

## [2026-12-22] auto | Grid studies pin refinement levels

Added to the domain conventions why a grid study keeps the coarsest mesh's levels, and how its cell
limit and memory grow.

## [2026-12-24] auto | Grid studies don't refine the surface evenly

Corrected the domain conventions after the first real grid study: pinned level ranges still give uneven
wing surface cells, so no Richardson estimate can be taken from them yet.

## [2026-12-24] auto | Airfoil files in the container

Added to optimization and execution that `airfoils/` is mounted in the image, and that the worker refuses
when it cannot build a finished design. Found in the first detached optimizer run.

## [2026-12-24] auto | Lost jobs are not bad designs

Added the `JOB_LOST` state and the stop rule to optimization and execution, the architecture tables and
the glossary.

## [2026-12-24] auto | Time limits fit the slowest node

Updated the walltime note in the domain conventions with speeds measured on cpu-x3850x6-01.

## [2026-12-24] auto | Drag weight for the rear wing study

Noted in the domain conventions what `lap_time_drag_weight_k` and `ref_point` affect, and why the study uses 0.5.

## [2026-12-24] lint | Fix the resume, fallback and run time notes

A resumed exploration keeps its earlier trials after a commit; the page said it re-runs them. Added the case
where BoTorch returns a Sobol design under its own name, the slowest node's run time, the `screen_2d.py` layer
exception, the missing study and folder, and which claims have no source in the repo.
