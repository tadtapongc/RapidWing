# RapidWing environment image (Apptainer on the cluster)

The cluster runs CentOS 7 with glibc 2.17. Two things RapidWing wants cannot run there:

- **BoTorch qLogNEHVI** needs a current torch. glibc 2.17 stops at torch 2.6, and the
  study then falls back to the Optuna or SciPy proposer.
- **SolidWorks STEP export** needs build123d and its OCP CAD kernel, which has no wheel for
  glibc 2.17 at all.

This image is a current Debian (glibc 2.41, Python 3.13) with those libraries. Apptainer
runs it on the cluster without root. RapidWing uses it only for those two steps, each as a
short subprocess. Everything else, including `sbatch` (absent inside the image) and the
`study.db` writes, stays on the host. See `src/rapidwing/optimize/container.py`.

The image holds **libraries only**. RapidWing and RapidFOAM are mounted from your checkouts,
so code changes take effect without a rebuild.

| File | What it is |
|---|---|
| `Dockerfile` | The image: `python:3.13-slim-trixie`, the GL/X libraries gmsh and OCP load, then `requirements.lock`. |
| `requirements.txt` | The libraries we choose, pinned. Edit this one. |
| `requirements.lock` | Everything installed, all pinned (regenerate after editing `requirements.txt`). |
| `smoke_test.py` | Runs inside the image: imports, a BoTorch proposal, a STEP export. CI runs it on every build. |

## Where it is built

`.github/workflows/container.yml` builds the image and runs `smoke_test.py` in it. It then
pushes it to `ghcr.io/tadtapongc/rapidwing-env`: `:latest` from `main`, `:pr-N` from a pull
request, and `:sha-xxxxxxx` from every build. It runs only when files under `container/`,
`optimize/container*.py` or the workflow itself change, or when started by hand (Actions → Container
→ Run workflow).

The package must be **public** for the cluster to pull it without a login: on GitHub, open
the package under your profile → Packages → `rapidwing-env` → Package settings → Change
visibility.

## One-time setup on the cluster

```bash
# Keep Apptainer's cache and temp files on /work, not in the node's small /tmp.
export APPTAINER_CACHEDIR=/work/home/$USER/.apptainer/cache
export APPTAINER_TMPDIR=/work/home/$USER/.apptainer/tmp
mkdir -p "$APPTAINER_CACHEDIR" "$APPTAINER_TMPDIR" /work/home/$USER/containers
cd /work/home/$USER/containers

apptainer pull rapidwing-env.sif docker://ghcr.io/tadtapongc/rapidwing-env:latest
# The cluster has no squashfuse, so running a .sif unpacks the whole image every time.
# Unpack it once into a sandbox directory and use that instead:
apptainer build --sandbox rapidwing-env rapidwing-env.sif

# Check it (from the RapidWing checkout):
cd ~/Rapidamente/cfd/RapidWing
apptainer exec --cleanenv --env PYTHONPATH=$PWD/src --bind $PWD \
  /work/home/$USER/containers/rapidwing-env python3 container/smoke_test.py
```

On the cluster one call (importing torch and BoTorch) took 2 s from the sandbox and 67 s
from the `.sif` (frontend-03, 2026-12-03). RapidWing warns if you give it a `.sif`.

The `chula` login lands on frontend-01, -02 or -03 at random. Only -02 and -03 have
`apptainer` on `PATH`. On -01, call `/work/utils/apptainer/app/bin/apptainer`, which works
there.

To update later, pull and build the sandbox again under a new name, then point
`RAPIDWING_CONTAINER` at it. Don't overwrite a sandbox that a running study is using.

## Using it

Give RapidWing the sandbox with `--container PATH` or the `RAPIDWING_CONTAINER`
environment variable:

```bash
export RAPIDWING_CONTAINER=/work/home/$USER/containers/rapidwing-env
export RAPIDWING_APPTAINER=/work/utils/apptainer/app/bin/apptainer   # works on every login node
python -m rapidwing.cli optimize studies/rear_wing_3elem.json --out runs/my_study --sampler qlognehvi --export-step
python -m rapidwing.cli export studies/rear_wing_3elem.json --step wing.step --set flap1.aoa_deg=30
```

- `optimize --sampler qlognehvi` (or `auto`) uses BoTorch in the image when the host has no
  BoTorch. Its trials are recorded with sampler `qlognehvi@container`. If the image fails,
  the study stops with the error instead of silently switching proposer; resume it after fixing.
- `export`, `report` and `optimize --export-step` write STEP files through the image when the
  host has no build123d.
- With neither set, nothing changes: RapidWing behaves exactly as before.

Each BoTorch proposal starts a fresh process, so it pays torch's start-up time (a few
seconds) and refits the model from the trial history. That is small next to a CFD trial.
The image limits BLAS/OpenMP to 4 threads because the optimizer runs on a shared login
node; raise it with `--env OMP_NUM_THREADS=N` only on a compute node.

## Changing the libraries

1. Edit the pins in `requirements.txt`.
2. Regenerate `requirements.lock` for Linux and Python 3.13. From any machine with pip:

   ```bash
   pip install --dry-run --quiet --ignore-installed --only-binary=:all: \
     --python-version 3.13 --implementation cp \
     --platform manylinux_2_28_x86_64 --platform manylinux_2_17_x86_64 --platform manylinux2014_x86_64 \
     --platform linux_x86_64 --target /tmp/x \
     --extra-index-url https://download.pytorch.org/whl/cpu --report report.json \
     "torch==<version>+cpu" -r container/requirements.txt
   python -c "import json; print('\n'.join(sorted(f\"{i['metadata']['name']}=={i['metadata']['version']}\" for i in json.load(open('report.json'))['install'])))"
   ```

   Keep the two comment lines at the top of the lock file and the `torch==…+cpu` line.
3. Open a pull request. CI builds and smoke-tests the image and publishes `:pr-N`, which you
   can pull on the cluster before merging.
