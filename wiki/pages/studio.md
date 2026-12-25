# RapidWing Studio

_Updated: 2026-12-24 · Sources: `src/rapidwing/web/`, `src/rapidwing/cfd/launch.py`, `src/rapidwing/cfd/cluster_resources.py`, `tests/test_web_studio.py`_

## Server

- `app.py` (`create_app`): `LocalSecurityMiddleware`, CORS limited to localhost, four routers, the static UI mounted at
  `/`, and `Cache-Control: no-cache` on html/js/css. `rapidwing.web` lazy-loads
  `create_app` so `python -m rapidwing.web.app` doesn't trigger a runpy warning.
- Routers and their prefixes:
  - `designer` (`/api`): studies CRUD, airfoil upload, design preview, STL bundle/zip, build case, sync study to HPC
  - `cfd` (`/api/cfd`): plan preview, run a single case, grid study
  - `cluster` (`/api/cluster`): SSH connect/disconnect, auto-connect, key setup, saved profile, switch
    member, code sync, queue, resources, node speeds, cancel, tail log, remote runs
    - "Remember password" saves the SSH password in `.rapidwing_cluster.json` (gitignored),
      DPAPI-encrypted for the Windows user (`web/credentials.py`; plain text with owner-only
      permissions elsewhere). A blank password field reuses it, falling back to RapidFOAM's
      saved password for the same host/user. `saved-config` reports `has_saved_password` only.
  - `runs` (`/api/runs`): feasibility check, list/detail, start sweep or optimize, trial telemetry/log, jobs, archive, pull remote, delete local, bookmarks, compare
    - `trial-telemetry` also returns a `convergence` block from `evaluator.convergence_summary`:
      the monitor's stop verdict (`monitor_status.json`), RapidFOAM's ±% variation (total and
      per element), iterations vs `end_time`, and drift/std for both downforce and drag. The
      remote path runs this computer's code (see Code on the cluster).
- `state.py`: `StudioState` is a process-wide singleton that holds the SSH client and the
  `BackgroundJob` registry. Local sweeps and optimizations run in **daemon threads**, so
  they stop if the server stops. Paths come from `REPO_ROOT` (`studies/`, `runs/`, `airfoils/`).

## Local-only guard

The Studio has no login, so a page open in the same browser must not be able to drive it.
`LocalSecurityMiddleware` (`app.py`) refuses requests whose `Host` or `Origin` is not this
computer. Run names go through `_check_run_name` before they reach a path or a remote shell, and
`tail_remote_log` only reads logs inside the remote RapidWing folder.

## Cluster members

Several people can share one cluster account, as in RapidFOAM Studio. The login dialog
(`js/cluster_login.js`) is a port of RapidFOAM's, and the owner wants the two to stay the same: when
RapidFOAM's changes, port the change. You log in first, then choose or create a member;
`StudioState.remote_workspace` is then
`<team folder>/<member>/RapidWing`, beside that member's RapidFOAM `cases/`, and holds their `runs/`
and `studies/`.

- **Only the Python environment is shared.** `remote_rapidwing_root` is a folder with a `.venv`, used
  for `cd`/`activate`. Data and code go to `remote_workspace`.
- **No member** means `remote_workspace` is that environment folder itself, so its runs go to a `runs/`
  folder there that everybody shares.
- **Jobs:** the queue lists the whole account. `job_owner` reads each job's working directory, and
  the Studio only cancels jobs of the selected member.
- This separates work, it is not access control: anyone on the account can switch to any member.
- The team folder and member default to RapidFOAM's saved ones for the same host. Auto-connect is on
  by default and quiet when it fails, but waits for a first login in this dialog (`ready` in
  `load_saved_cluster_config`), so a name taken from RapidFOAM never moves runs unnoticed.
- With no key or password of its own, RapidWing offers the private key RapidFOAM saved for the same
  host and username.
- **Differences from RapidFOAM's dialog**, all because RapidWing's code and data are in separate
  folders: a Python environment folder field instead of the workspace override, a
  "Python ready" badge, and a "Shared folder" entry in the member list.
- **Profile file** (`*.rapidfoam-cluster.json`): RapidFOAM's format plus `remote_rapidwing_root`,
  which RapidFOAM ignores. It never holds a password. Importing one for another host or username
  drops the saved password, so it can't be sent to a different server. Its `slurm` block is merged
  into the open study as an unsaved edit.

## Code on the cluster

Everything that runs on the cluster is also generated there, by the same code as on this computer
(owner's decision, 2026-12-22: one place, no version mismatch). Nobody maintains a checkout there.

- **Sync:** `web/remote_code.py` copies the installed `rapidwing` and `rapidfoam` modules (without
  `web/`) and the airfoils to `<workspace>/.code/<content hash>/`. It runs when the Studio connects,
  when the Cluster tab opens (`POST /api/cluster/sync-code`) and before every launch or remote read,
  and costs nothing when nothing changed. This computer is always the source; edits on the cluster
  are ignored. `.code/current` links to the latest version for use in a terminal.
- The copy goes first on `PYTHONPATH`, and the Apptainer image mounts the same copy. The `.venv` must
  hold libraries only: don't install `rapidwing` or `rapidfoam` there, so a missing copy fails loudly
  instead of running old code.
- **Commit before a real study.** Uncommitted edits reach the cluster as a new version, but a trial's
  provenance records only the commits, so such trials look the same as unedited ones
  ([provenance](domain-conventions.md#feasibility-and-provenance)).
- **Not `git pull`:** that would need a commit and push for every edit, and changing files under a
  running optimizer breaks it. A version folder is written once (unpacked beside it, then renamed)
  and never changed or deleted.
- **Launches:** single cases and grid studies run `python -m rapidwing.cfd.launch` with a
  `launch.json`, which refuses to submit if the wing's hash differs from the Studio's. Sweeps and
  optimizations run the CLI detached (`_launch_detached` in `routers/runs.py`), so the Studio may
  close. Only the "local" targets generate cases on this computer.
- The copy has no git history, so `.revision` files carry the commits that `detect_repo_shas` records.
  Without them the hashes would no longer say which code a trial ran with.

## User interface (`web/static/`)

Plain HTML, CSS and JavaScript with **no build step**. Three.js r128, its loaders
and Chart.js are vendored in `static/vendor/`; never add a CDN script. Only the fonts come from
Google Fonts, and the CSS falls back to system fonts offline.

- **Tabs:** Wing designer, CFD setup, Optimization, Cluster & jobs, Pareto & sweeps, Archive & compare.
- **Cluster & jobs** (`js/cluster_tab.js`, `cfd/cluster_resources.py`) follows RapidFOAM's tab and
  reuses its `web/services/slurm.py` parsers. While the tab is open, the queue refreshes every 5 s
  and the node table every 30 s. "Fits" compares one case of the open study with free cores and
  memory; it does not predict queue priority. Node speed is read from the solver logs of the
  member's runs on the cluster when the tab opens, and needs three runs on a node.
- **Other scripts:** `designer2d.js` draws the 2D section, `viewer3d.js` the 3D view, `wing_builder.js`
  is the visual editor of the study, and `studio_ux.js` has the resizers, the Ctrl+K palette, the
  activity pill and the printable report.
- **Dark only.** The owner had the light theme removed on 2026-12-22. The exported design report
  stays white because it is made to be printed.
- **Design system**, same as RapidFOAM Studio (`css/style.css`): graphite surfaces and primary
  buttons; blue only for data, focus and links; green, amber and red only for state. Sentence
  case; the mono font is for names, paths and code. Use the CSS tokens, not literal colours.
- **`js/ui.js` loads first, `js/app.js` last.** `ui.js` holds what every script shares:
  - `partColor(name)` and `SERIES_COLORS`: a wing part keeps its colour in every chart, the 2D
    section and the 3D view. The palette was checked for colour-blind separation on the dark
    surface.
  - `esc(value)`: every string from a study, run, log or the cluster goes through it before
    `innerHTML`.
  - `showConfirmDialog` / `showPromptDialog`: used instead of the browser's own dialogs. A
    destructive dialog starts focused on Cancel.
- **"Can I trust this result?"** (`trustChecks` in `app.js`) lists run outcome, drift and spread,
  mesh limits (checkMesh's defaults: 70° non-orthogonality, skewness 4), y+ and the optimizer's
  own gate. It is display only: whether a trial counts is still decided by `evaluate_trial`.
- `tests/test_web_studio.py::test_studio_frontend_static_contract` checks load order, missing
  element ids, native dialogs and outside scripts. Nothing runs the JavaScript in tests, so open
  the Studio after a UI change.
