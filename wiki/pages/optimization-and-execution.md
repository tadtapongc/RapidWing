# Optimization and execution

_Updated: 2026-12-24 · Sources: `src/rapidwing/optimize/`, `src/rapidwing/cfd/runner.py`, `container/README.md`_

## Stages (`optimize/driver.py`)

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
  report per nominal, in nominal order. Each off-design case runs at its nominal's own
  fidelity, so the change between the two is not a mesh effect. `report.md` and `summary.json`
  list the comparison (`report.multipoint_rows`). Off-design trials are found again by provenance
  hash, so a re-run or resume never resubmits a finished or re-attached case.

Proposer selection (`build_proposer`):

| `--sampler` | Uses | If the dependency is missing |
| :--- | :--- | :--- |
| `auto` (CLI default) | BoTorch → Optuna → SciPy, first one available | — |
| `qlognehvi` | `BoTorchQLogNEHVIProposer` (`ModelListGP`, `train_Yvar = sem²`, feasibility GP) | `SciPySurrogateProposer` + warning |
| `optuna` | `OptunaProposer` (multivariate TPE; CFD failures as a constraint) | `SciPySurrogateProposer` + warning |
| `scipy` | `SciPySurrogateProposer` (RBF surrogate + hypervolume) | — |

"BoTorch" in `auto` and `qlognehvi` means in-process if torch/BoTorch import, else
`ContainerProposer` when a container is configured and has them (see Execution modes); only then the
fallbacks above.

`OptunaProposer` rebuilds its Optuna study from the store on every call, so its sampler must
be stateless. Don't switch it to NSGA-II: rebuilt trials carry no generation, so NSGA-II never
leaves its random first generation (population 50) within a CFD-sized budget.

If a proposer returns no valid candidate, the driver falls back to Sobol, and those trials are
recorded with sampler `sobol`, not the proposer's name. One exception: with fewer than two feasible
results, `BoTorchQLogNEHVIProposer` itself returns a Sobol design, recorded under BoTorch's name. If several rounds in a row submit
nothing and no case is running, exploration raises `RuntimeError` with the last rejection reason
(`_MAX_FRUITLESS_ROUNDS`).

**Resuming after an interruption.** Each stage starts with `_recover_orphans(stage)`, which
handles trials that an earlier, interrupted process left `PENDING` or `RUNNING`:
- `PENDING` (never submitted): the row is discarded so the design can be retried.
- `RUNNING`, and the runner can `reattach()` (both SLURM runners): polling resumes as if
  the job had just been submitted.
- `RUNNING`, and the runner cannot reattach (`LocalRunner`): the case is evaluated as it
  is on disk. A finished or diverged run is recorded. Anything else (the run was killed)
  is discarded, so it neither counts as a CFD failure nor uses up budget.

**Lost jobs.** A job that was cancelled, or that still failed on a node after the runner's one retry
(`runner.job_was_lost`), says nothing about the design. `_collect_finished` evaluates the case first,
since the solver may already have finished; otherwise the trial becomes `JOB_LOST`. Those rows stay
visible but use no budget, never reach a proposer, and don't block the same design. Because lost jobs are
replaced, exploration stops submitting after `max(3, max_concurrent)` lost jobs in a row, waits for what
is running, and raises `RuntimeError`; so cancelling every job stops the study, and restarting it
continues. Verify and multipoint don't replace a lost job in the same run, but a restart does.
`TIMEOUT` and `OUT_OF_MEMORY` still become `CFD_FAILED`, because the design can cause them.

## Execution modes

- **Mode A (workstation → cluster):** `rapidwing optimize --runner ssh ...`, CLI only (the
  Studio generates cluster runs on the cluster). `SshSlurmRunner` uploads each case directory, runs
  `sbatch` remotely, polls `squeue`/`sacct`, then downloads only `postProcessing/` and the key logs
  (`monitor_status.json`, `case_config.json`, `log.*`). A trial goes to
  `<remote root>/<trial>/case`; the CLI adds the `--out` folder name to `--ssh-remote-root`, so
  studies sharing a root don't collide.
- **Mode B (on the cluster head node):** `--runner slurm` inside tmux. The Studio's
  "remote detached" launch (`/api/runs/start-optimize`, `mode="remote_detached"`) uploads
  the study JSON and starts `python -m rapidwing.cli optimize` on the cluster as a detached
  process (`Popen(start_new_session=True, close_fds=True)`). The process logs to
  `<remote>/runs/<name>/optimizer.log`.
- Both SLURM runners pass `--exclude` (default `cpu-dx360m4-[01-02]`, nodes without AVX2) and
  resubmit once on `NODE_FAIL`/`BOOT_FAIL`/`PREEMPTED` or exit code 132/4 (SIGILL).
  The driver stores the new job id. If `squeue` fails and `sacct` has no record, the job's state
  is unknown and it is polled again, never taken as finished.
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
  libraries only; RapidWing/RapidFOAM are mounted from the host (from the Studio: the copy it
  uploads, see [studio](studio.md)), so code changes need no rebuild. `airfoils/` is outside `src/` and
  is mounted separately: without it every geometry check in the image fails. The worker refuses
  (`ContainerError`) when it finds no candidate and cannot build an already finished design.
  `--cleanenv` keeps the host module environment (`LD_LIBRARY_PATH`) out.
  `ContainerProposer` raises on any failure, and the worker refuses when BoTorch can't import
  in the image, rather than letting a silent fallback be recorded as `qlognehvi@container`.
  Use an unpacked sandbox (`apptainer build --sandbox`), not a `.sif`: the cluster has no
  squashfuse, so a `.sif` is unpacked on every call (measured 67 s per call vs 2 s; `resolve`
  warns on `.sif`). `RAPIDWING_APPTAINER` names the executable, because login node frontend-01
  has none on `PATH` (`/work/utils/apptainer/app/bin/apptainer` works on all three).
  Measured on frontend-01 with 48 trials of history (2026-12-03): image check 25 s once,
  a 2-candidate qLogNEHVI proposal 43 s, a STEP export 18 s (the measurement log is not in the repo).
