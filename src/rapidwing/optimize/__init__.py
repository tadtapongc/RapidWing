"""Multi-objective Bayesian optimization, SQLite provenance store, and Pareto reporting."""

from __future__ import annotations

from rapidwing.optimize.driver import OptimizationDriver
from rapidwing.optimize.objectives import (
    compute_hypervolume_2d,
    fidelity_rank_correlation,
    lap_time_score,
    pareto_front,
    select_top_k_for_verification,
)
from rapidwing.optimize.report import generate_study_report
from rapidwing.optimize.store import StudyStore, TrialRecord

__all__ = [
    "OptimizationDriver",
    "StudyStore",
    "TrialRecord",
    "compute_hypervolume_2d",
    "fidelity_rank_correlation",
    "generate_study_report",
    "lap_time_score",
    "pareto_front",
    "select_top_k_for_verification",
]
