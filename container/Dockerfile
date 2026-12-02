# RapidWing environment image: the third-party libraries that cannot run on the cluster's
# CentOS 7 (glibc 2.17). Current torch/BoTorch for the qLogNEHVI proposer, and build123d
# with the OCP CAD kernel for SolidWorks STEP export. See container/README.md.
#
# RapidWing and RapidFOAM are NOT in the image: they are mounted from the host checkouts
# (optimize/container.py), so code changes need no rebuild. Rebuild only to change libraries.
#
# Debian trixie (glibc 2.41), CPython 3.13, CPU-only torch (the cluster has no GPUs for this).
FROM python:3.13-slim-trixie

LABEL org.opencontainers.image.source="https://github.com/tadtapongc/RapidWing" \
      org.opencontainers.image.description="RapidWing optimizer environment (BoTorch, build123d/OCP, gmsh) for Apptainer on CentOS 7"

# Shared libraries the gmsh and OCP wheels load even without a display.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      libgl1 libegl1 libglu1-mesa libgomp1 \
      libx11-6 libxext6 libxrender1 libxcursor1 libxft2 libxinerama1 libxi6 libsm6 libice6 \
      libfontconfig1 libfreetype6 \
 && rm -rf /var/lib/apt/lists/*

COPY requirements.lock /opt/rapidwing/requirements.lock
RUN pip install --no-cache-dir --disable-pip-version-check \
      --extra-index-url https://download.pytorch.org/whl/cpu \
      -r /opt/rapidwing/requirements.lock

# Login nodes are shared: keep BLAS/OpenMP from grabbing every core unless asked
# (pass e.g. --env OMP_NUM_THREADS=8 to apptainer to change it).
ENV OMP_NUM_THREADS=4 \
    MKL_NUM_THREADS=4 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

CMD ["python3"]
