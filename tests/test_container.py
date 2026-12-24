"""Tests for running BoTorch / STEP export inside an Apptainer image (``optimize/container.py``).

No Apptainer here: ``_LocalEnv`` runs the worker with this interpreter instead, so the
request/response round trip through a real subprocess is still exercised.
"""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path
from typing import Sequence

import pytest

from rapidwing.geometry.airfoil import DEFAULT_AIRFOIL_DIR
from rapidwing.optimize.container import (
    APPTAINER_ENV_VAR,
    ENV_VAR,
    ContainerEnv,
    ContainerError,
    export_step_in_container,
)
from rapidwing.optimize.driver import (
    ContainerProposer,
    DesignSpaceCodec,
    OptimizationDriver,
    SciPySurrogateProposer,
    SobolProposer,
    build_proposer,
)
from rapidwing.optimize.store import TrialRecord
from rapidwing.schema import StudyConfig
from tests.test_optimizer import MockAsyncRunner, _mock_aero_evaluator, _mock_case_builder

STUDIES = Path(__file__).resolve().parents[1] / "studies"
STUDY_PATH = STUDIES / "rear_wing_3elem.json"


class _LocalEnv(ContainerEnv):
    """A ``ContainerEnv`` whose 'container' is just this Python interpreter."""

    def command(self, args: Sequence[str], *, binds: Sequence[str] = ()) -> list[str]:
        return [sys.executable, *args]


class _FailingEnv(ContainerEnv):
    def command(self, args: Sequence[str], *, binds: Sequence[str] = ()) -> list[str]:
        return [sys.executable, "-c", "import sys; print('boom', file=sys.stderr); sys.exit(3)"]


def _history(study: StudyConfig, n: int = 8) -> list[TrialRecord]:
    codec = DesignSpaceCodec(study.design_space)
    rows = []
    for i in range(n):
        u = [(i + 1) / (n + 1)] * codec.dim
        rows.append(
            TrialRecord(
                trial_id=i + 1, study_name=study.study_name, stage="explore", fidelity="fast",
                state="COMPLETE", sampler="sobol", params=codec.decode(u),
                design_hash=f"d{i}", provenance_hash=f"p{i}", feasible=True,
                downforce_N=150.0 + 10.0 * i, drag_N=60.0 + 3.0 * i,
                downforce_sem_N=1.0, drag_sem_N=0.4, metrics={"note": "x"},
            )
        )
    return rows


@pytest.mark.parametrize("path", sorted(STUDIES.glob("*.json")), ids=lambda p: p.stem)
def test_study_config_round_trips_through_json(path: Path) -> None:
    study = StudyConfig.from_json(path)
    again = StudyConfig.from_dict(json.loads(json.dumps(study.to_dict())))
    assert again == study


def test_study_config_round_trip_keeps_ride_height() -> None:
    study = replace(StudyConfig.from_json(STUDY_PATH), ride_height_m=0.04, anchor_mode="ride_height")
    assert StudyConfig.from_dict(json.loads(json.dumps(study.to_dict()))) == study


def test_resolve_prefers_argument_then_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_VAR, raising=False)
    assert ContainerEnv.resolve(None) is None
    monkeypatch.setenv(ENV_VAR, "/work/env.sif")
    assert ContainerEnv.resolve(None) == ContainerEnv(image="/work/env.sif")
    assert ContainerEnv.resolve("/other/sandbox") == ContainerEnv(image="/other/sandbox")
    monkeypatch.setenv(ENV_VAR, "  ")
    assert ContainerEnv.resolve(None) is None
    monkeypatch.setenv(APPTAINER_ENV_VAR, "/opt/apptainer/bin/apptainer")
    assert ContainerEnv.resolve("/x").apptainer == "/opt/apptainer/bin/apptainer"


def test_missing_apptainer_names_the_setting() -> None:
    env = ContainerEnv(image="/x", apptainer="rapidwing-no-such-apptainer")
    with pytest.raises(ContainerError, match=APPTAINER_ENV_VAR):
        env.run(["-c", "pass"])


def test_resolve_warns_about_sif_files(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level("WARNING", logger="rapidwing.optimize.container"):
        ContainerEnv.resolve("/work/containers/rapidwing-env")
        assert not caplog.records
        ContainerEnv.resolve("/work/containers/rapidwing-env.sif")
    assert "build --sandbox" in caplog.text


def test_command_isolates_host_environment_and_mounts_sources() -> None:
    env = ContainerEnv(image="/work/rw-env")
    cmd = env.command(["-m", "x"], binds=["/tmp/req"])
    assert cmd[:3] == ["apptainer", "exec", "--cleanenv"]
    pythonpath = cmd[cmd.index("--env") + 1]
    src_dirs = env.source_dirs()
    assert src_dirs and pythonpath == "PYTHONPATH=" + ":".join(src_dirs)
    binds = [cmd[i + 1] for i, a in enumerate(cmd) if a == "--bind"]
    # The airfoil files are outside src/. Without them every design fails its geometry check in the image.
    assert binds == [*src_dirs, str(DEFAULT_AIRFOIL_DIR), "/tmp/req"]
    assert cmd[-4:] == ["/work/rw-env", "python3", "-m", "x"]


def test_check_reports_versions_and_missing_modules() -> None:
    found = _LocalEnv(image="local").available_modules(["json", "rapidwing_no_such_module"])
    assert found["json"] and found["rapidwing_no_such_module"] is None
    assert _LocalEnv(image="local").has_modules(["json"])
    assert not _LocalEnv(image="local").has_modules(["json", "rapidwing_no_such_module"])


def test_container_proposer_round_trip() -> None:
    study = StudyConfig.from_json(STUDY_PATH)
    codec = DesignSpaceCodec(study.design_space)
    prop = ContainerProposer(_LocalEnv(image="local"), inner="scipy", seed=3)
    assert prop.name == "scipy@container"
    cands = prop.propose(study, codec, _history(study), [], n_candidates=2)
    assert len(cands) == 2
    for c in cands:
        assert set(c) == set(codec.keys)
        for k, (lo, hi) in study.design_space.items():
            assert lo - 1e-9 <= c[k] <= hi + 1e-9


def test_container_failure_is_loud_not_a_silent_fallback() -> None:
    study = StudyConfig.from_json(STUDY_PATH)
    prop = ContainerProposer(_FailingEnv(image="bad"), inner="scipy")
    with pytest.raises(ContainerError, match="boom"):
        prop.propose(study, DesignSpaceCodec(study.design_space), _history(study), [], n_candidates=1)


def test_container_that_cannot_build_a_finished_design_is_an_error() -> None:
    # As when the airfoil files are missing in the image: every design is rejected there, and an empty
    # answer would let the driver carry on with Sobol designs only.
    raw = json.loads(STUDY_PATH.read_text(encoding="utf-8"))
    raw["elements"][0]["airfoil"] = "rapidwing_no_such_airfoil"
    study = StudyConfig.from_dict(raw)
    prop = ContainerProposer(_LocalEnv(image="local"), inner="scipy")
    with pytest.raises(ContainerError, match="rapidwing_no_such_airfoil"):
        prop.propose(study, DesignSpaceCodec(study.design_space), _history(study), [], n_candidates=1)


def test_container_without_botorch_refuses_instead_of_falling_back() -> None:
    # This interpreter has no BoTorch, so the worker's build_proposer would fall back to SciPy;
    # those trials would then be recorded as "qlognehvi@container".
    import rapidwing.optimize.driver as drv

    if drv.botorch_available():
        pytest.skip("BoTorch is installed here, so there is no fallback to catch")
    study = StudyConfig.from_json(STUDY_PATH)
    prop = ContainerProposer(_LocalEnv(image="local"), inner="qlognehvi")
    with pytest.raises(ContainerError, match="BoTorch is not usable"):
        prop.propose(study, DesignSpaceCodec(study.design_space), _history(study), [], n_candidates=1)


def test_build_proposer_uses_container_only_when_it_has_botorch(monkeypatch: pytest.MonkeyPatch) -> None:
    import rapidwing.optimize.driver as drv

    monkeypatch.setattr(drv, "botorch_available", lambda: False)

    class _WithBotorch(_LocalEnv):
        def has_modules(self, modules: Sequence[str]) -> bool:
            return True

    prop = build_proposer("qlognehvi", seed=1, container=_WithBotorch(image="x"))
    assert isinstance(prop, ContainerProposer) and prop.inner == "qlognehvi"

    # _LocalEnv is this interpreter, which has no torch/BoTorch: fall back as before.
    assert isinstance(build_proposer("qlognehvi", container=_LocalEnv(image="x")), SciPySurrogateProposer)
    assert isinstance(build_proposer("qlognehvi"), SciPySurrogateProposer)


def test_export_step_in_container_fails_when_no_file_is_written(tmp_path: Path) -> None:
    class _NoOpEnv(ContainerEnv):
        def command(self, args: Sequence[str], *, binds: Sequence[str] = ()) -> list[str]:
            return [sys.executable, "-c", "pass"]

    study = StudyConfig.from_json(STUDY_PATH)
    with pytest.raises(ContainerError, match="wrote no"):
        export_step_in_container(_NoOpEnv(image="x"), study, {}, "w", tmp_path / "w.step")


class _EmptyProposer(SobolProposer):
    name = "always_empty"

    def propose(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        return []


def test_sobol_fallback_is_recorded_as_sobol(tmp_path: Path) -> None:
    # Regression: when the active proposer returned nothing, the Sobol fallback trials were
    # recorded under the active proposer's name, so they looked like optimizer trials.
    base = StudyConfig.from_json(STUDY_PATH)
    study = replace(base, optimization=replace(base.optimization, warmup_sobol_trials=2, max_concurrent=2))
    with OptimizationDriver(
        study, tmp_path / "run", MockAsyncRunner(polls_to_finish=1), sampler="scipy", seed=5,
        poll_interval_s=0.0, case_builder_fn=_mock_case_builder, evaluator_fn=_mock_aero_evaluator,
    ) as drv:
        drv.active_proposer = _EmptyProposer()
        trials = drv.run_exploration(n_trials=4)
    samplers = [t.sampler for t in trials]
    assert len(samplers) == 4
    assert "always_empty" not in samplers
    assert set(samplers) == {"sobol"}


def test_describe_sampler_says_when_botorch_is_missing_and_why(monkeypatch: pytest.MonkeyPatch) -> None:
    import rapidwing.optimize.driver as drv

    monkeypatch.setattr(drv, "botorch_available", lambda: False)
    plain = drv.describe_sampler("auto")
    assert plain["best"] is False and plain["proposer"] in ("optuna", "scipy_hvi")
    assert "RAPIDWING_CONTAINER" in plain["hint"]

    class _WithBotorch(_LocalEnv):
        def has_modules(self, modules: Sequence[str]) -> bool:
            return True

    via_image = drv.describe_sampler("auto", container=_WithBotorch(image="/work/rw-env"))
    assert via_image["proposer"] == "qlognehvi@container" and via_image["best"] is True
    assert via_image["hint"] is None and via_image["container"] == "/work/rw-env"

    broken = drv.describe_sampler("qlognehvi", container=_FailingEnv(image="/bad"))
    assert broken["best"] is False and "/bad" in broken["hint"]
