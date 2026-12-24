"""NFS-safe single-writer SQLite study store with trial provenance hashing & resumability."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rapidwing.cfd.evaluator import TrialResult
from rapidwing.schema import CfdConfig, WingDesign

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS studies (
    study_name      TEXT PRIMARY KEY,
    config_json     TEXT NOT NULL,
    rapidwing_sha   TEXT NOT NULL,
    rapidfoam_sha   TEXT NOT NULL,
    created_at      REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS trials (
    trial_id            INTEGER PRIMARY KEY AUTOINCREMENT,
    study_name          TEXT NOT NULL,
    stage               TEXT NOT NULL,       -- 'explore' | 'verify'
    fidelity            TEXT NOT NULL,       -- 'fast' | 'standard' | 'fine'
    state               TEXT NOT NULL,       -- 'PENDING' | 'RUNNING' | 'COMPLETE' | 'GEO_INFEASIBLE' |
                                         -- 'CFD_FAILED' | 'JOB_LOST'
    sampler             TEXT NOT NULL,
    params_json         TEXT NOT NULL,
    design_hash         TEXT NOT NULL,
    provenance_hash     TEXT NOT NULL,
    setup_hash          TEXT,                -- provenance without code SHAs (NULL on old rows)
    case_dir            TEXT,
    job_id              TEXT,
    feasible            INTEGER,             -- 1 feasible, 0 infeasible, NULL pending/running
    infeasible_reason   TEXT,
    downforce_N         REAL,
    drag_N              REAL,
    ld_ratio            REAL,
    cl_a                REAL,
    cd_a                REAL,
    cm                  REAL,
    cop_z               REAL,
    downforce_sem_N     REAL,
    drag_sem_N          REAL,
    downforce_drift_pct REAL,
    drag_drift_pct      REAL,
    downforce_std_pct   REAL,
    drag_std_pct        REAL,
    cell_count          INTEGER,
    yplus_mean          REAL,
    yplus_max           REAL,
    parts_json          TEXT,
    metrics_json        TEXT,
    created_at          REAL NOT NULL,
    updated_at          REAL NOT NULL,
    FOREIGN KEY (study_name) REFERENCES studies(study_name)
);

CREATE INDEX IF NOT EXISTS idx_trials_study_stage
    ON trials(study_name, stage, state);

CREATE INDEX IF NOT EXISTS idx_trials_provenance
    ON trials(study_name, stage, fidelity, provenance_hash);
"""

_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_trials_design
    ON trials(study_name, stage, fidelity, design_hash);
"""


@dataclass
class TrialRecord:
    """Persisted optimization trial row from RapidWing's SQLite store."""

    trial_id: int
    study_name: str
    stage: str
    fidelity: str
    state: str
    sampler: str
    params: dict[str, float]
    design_hash: str
    provenance_hash: str
    case_dir: str | None = None
    setup_hash: str | None = None
    job_id: str | None = None
    feasible: bool | None = None
    infeasible_reason: str | None = None
    downforce_N: float | None = None
    drag_N: float | None = None
    ld_ratio: float | None = None
    cl_a: float | None = None
    cd_a: float | None = None
    cm: float | None = None
    cop_z: float | None = None
    downforce_sem_N: float | None = None
    drag_sem_N: float | None = None
    downforce_drift_pct: float | None = None
    drag_drift_pct: float | None = None
    downforce_std_pct: float | None = None
    drag_std_pct: float | None = None
    cell_count: int | None = None
    yplus_mean: float | None = None
    yplus_max: float | None = None
    parts: dict[str, dict[str, float | None]] = field(default_factory=dict)
    metrics: dict[str, Any] = field(default_factory=dict)
    created_at: float = 0.0
    updated_at: float = 0.0

    def to_flat_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "trial_id": self.trial_id,
            "study_name": self.study_name,
            "stage": self.stage,
            "fidelity": self.fidelity,
            "state": self.state,
            "sampler": self.sampler,
            "design_hash": self.design_hash,
            "provenance_hash": self.provenance_hash,
            "feasible": self.feasible,
            "infeasible_reason": self.infeasible_reason,
            "downforce_N": self.downforce_N,
            "drag_N": self.drag_N,
            "ld_ratio": self.ld_ratio,
            "cl_a": self.cl_a,
            "cd_a": self.cd_a,
            "cm": self.cm,
            "cop_z": self.cop_z,
            "downforce_sem_N": self.downforce_sem_N,
            "drag_sem_N": self.drag_sem_N,
            "downforce_drift_pct": self.downforce_drift_pct,
            "drag_drift_pct": self.drag_drift_pct,
            "downforce_std_pct": self.downforce_std_pct,
            "drag_std_pct": self.drag_std_pct,
            "cell_count": self.cell_count,
            "yplus_mean": self.yplus_mean,
            "yplus_max": self.yplus_max,
            "case_dir": self.case_dir,
        }
        for k, v in sorted(self.params.items()):
            out[f"param.{k}"] = v
        for part, pdata in sorted(self.parts.items()):
            if isinstance(pdata, dict):
                out[f"part.{part}.downforce_N"] = pdata.get("downforce_N")
                out[f"part.{part}.drag_N"] = pdata.get("drag_N")
        return out


# Written into code copied to the cluster, which has no git history (web/remote_code.py).
REVISION_FILE = ".revision"


def _git_short_sha(repo_dir: Path) -> str:
    revision = repo_dir / REVISION_FILE
    if revision.is_file():
        return revision.read_text(encoding="utf-8").strip()
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--short=12", "HEAD"],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except Exception:
        pass
    return "unknown"


def detect_repo_shas() -> tuple[str, str]:
    """Return ``(rapidwing_sha, rapidfoam_sha)`` for deterministic provenance hashing."""
    rw_root = Path(__file__).resolve().parents[3]
    rw_sha = _git_short_sha(rw_root)
    rf_sha = "unknown"
    try:
        import rapidfoam

        rf_root = Path(rapidfoam.__file__).resolve().parents[2]
        rf_sha = _git_short_sha(rf_root)
    except Exception:
        sibling = rw_root.parent / "RapidFOAM"
        if sibling.is_dir():
            rf_sha = _git_short_sha(sibling)
    return rw_sha, rf_sha


def compute_provenance_hash(
    design: WingDesign,
    cfd_cfg: CfdConfig,
    *,
    fidelity: str,
    rapidwing_sha: str,
    rapidfoam_sha: str,
) -> str:
    """Deterministic content hash covering geometry, CFD setup, fidelity, and code SHAs."""
    design_dict = design.to_dict()
    design_dict.pop("name", None)
    payload = {
        "design": design_dict,
        "cfd": cfd_cfg.to_dict(),
        "fidelity": fidelity,
        "rapidwing_sha": rapidwing_sha,
        "rapidfoam_sha": rapidfoam_sha,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def compute_setup_hash(design: WingDesign, cfd_cfg: CfdConfig, *, fidelity: str) -> str:
    """Code-independent hash of geometry, CFD setup and fidelity.

    ``compute_provenance_hash`` also covers the git SHAs, so after any commit a restarted
    optimizer no longer recognises verify / multipoint runs it already did and repeats
    them (~1 day each at standard fidelity). Those stages also match on this hash.
    """
    design_dict = design.to_dict()
    design_dict.pop("name", None)
    payload = {"design": design_dict, "cfd": cfd_cfg.to_dict(), "fidelity": fidelity}
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def _row_to_record(row: sqlite3.Row) -> TrialRecord:
    feas_raw = row["feasible"]
    feasible = None if feas_raw is None else bool(feas_raw)
    return TrialRecord(
        trial_id=int(row["trial_id"]),
        study_name=str(row["study_name"]),
        stage=str(row["stage"]),
        fidelity=str(row["fidelity"]),
        state=str(row["state"]),
        sampler=str(row["sampler"]),
        params=json.loads(row["params_json"]),
        design_hash=str(row["design_hash"]),
        provenance_hash=str(row["provenance_hash"]),
        setup_hash=row["setup_hash"] if "setup_hash" in row.keys() else None,
        case_dir=row["case_dir"],
        job_id=row["job_id"],
        feasible=feasible,
        infeasible_reason=row["infeasible_reason"],
        downforce_N=row["downforce_N"],
        drag_N=row["drag_N"],
        ld_ratio=row["ld_ratio"],
        cl_a=row["cl_a"],
        cd_a=row["cd_a"],
        cm=row["cm"],
        cop_z=row["cop_z"],
        downforce_sem_N=row["downforce_sem_N"],
        drag_sem_N=row["drag_sem_N"],
        downforce_drift_pct=row["downforce_drift_pct"],
        drag_drift_pct=row["drag_drift_pct"],
        downforce_std_pct=row["downforce_std_pct"],
        drag_std_pct=row["drag_std_pct"],
        cell_count=row["cell_count"],
        yplus_mean=row["yplus_mean"],
        yplus_max=row["yplus_max"],
        parts=json.loads(row["parts_json"]) if row["parts_json"] else {},
        metrics=json.loads(row["metrics_json"]) if row["metrics_json"] else {},
        created_at=float(row["created_at"]),
        updated_at=float(row["updated_at"]),
    )


class StudyStore:
    """Single-writer NFS-safe SQLite persistence for RapidWing optimization studies."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        self._conn.row_factory = sqlite3.Row
        # NFS-safe rollback journal (avoid WAL corruption across shared HPC filesystems)
        self._conn.execute("PRAGMA journal_mode=DELETE;")
        self._conn.execute("PRAGMA synchronous=FULL;")
        self._conn.execute("PRAGMA busy_timeout=30000;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._conn.executescript(_SCHEMA_SQL)
        cols = {r[1] for r in self._conn.execute("PRAGMA table_info(trials);")}
        if "setup_hash" not in cols:  # databases created before setup_hash existed
            self._conn.execute("ALTER TABLE trials ADD COLUMN setup_hash TEXT;")
        self._conn.executescript(_INDEX_SQL)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> StudyStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @property
    def journal_mode(self) -> str:
        row = self._conn.execute("PRAGMA journal_mode;").fetchone()
        return str(row[0]).upper() if row else "UNKNOWN"

    def ensure_study(
        self,
        study_name: str,
        config_dict: dict[str, Any],
        *,
        rapidwing_sha: str,
        rapidfoam_sha: str,
    ) -> None:
        self._conn.execute(
            """
            INSERT OR IGNORE INTO studies (study_name, config_json, rapidwing_sha, rapidfoam_sha, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (study_name, json.dumps(config_dict, sort_keys=True), rapidwing_sha, rapidfoam_sha, time.time()),
        )
        self._conn.commit()

    def find_by_provenance(
        self,
        study_name: str,
        provenance_hash: str,
        *,
        stage: str,
        fidelity: str,
    ) -> TrialRecord | None:
        row = self._conn.execute(
            """
            SELECT * FROM trials
            WHERE study_name = ? AND stage = ? AND fidelity = ? AND provenance_hash = ?
              AND state IN ('COMPLETE', 'CFD_FAILED', 'RUNNING', 'PENDING')
            ORDER BY trial_id DESC LIMIT 1
            """,
            (study_name, stage, fidelity, provenance_hash),
        ).fetchone()
        return _row_to_record(row) if row is not None else None

    def find_same_setup(
        self,
        study_name: str,
        *,
        stage: str,
        fidelity: str,
        design_hash: str,
        setup_hash: str,
    ) -> TrialRecord | None:
        """Latest finished or live trial of the same design and setup, from any code version.

        Rows written before ``setup_hash`` existed (NULL) match on design and fidelity alone.
        ``CFD_FAILED`` rows are not matched, so a failure under older code is retried.
        """
        row = self._conn.execute(
            """
            SELECT * FROM trials
            WHERE study_name = ? AND stage = ? AND fidelity = ? AND design_hash = ?
              AND (setup_hash = ? OR setup_hash IS NULL)
              AND state IN ('COMPLETE', 'RUNNING', 'PENDING')
            ORDER BY trial_id DESC LIMIT 1
            """,
            (study_name, stage, fidelity, design_hash, setup_hash),
        ).fetchone()
        return _row_to_record(row) if row is not None else None

    def create_trial(
        self,
        *,
        study_name: str,
        stage: str,
        fidelity: str,
        state: str,
        sampler: str,
        params: dict[str, float],
        design_hash: str,
        provenance_hash: str,
        case_dir: str | None = None,
        job_id: str | None = None,
        feasible: bool | None = None,
        infeasible_reason: str | None = None,
        metrics: dict[str, Any] | None = None,
        setup_hash: str | None = None,
    ) -> TrialRecord:
        now = time.time()
        cur = self._conn.execute(
            """
            INSERT INTO trials (
                study_name, stage, fidelity, state, sampler, params_json,
                design_hash, provenance_hash, setup_hash, case_dir, job_id, feasible,
                infeasible_reason, metrics_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                study_name,
                stage,
                fidelity,
                state,
                sampler,
                json.dumps(params, sort_keys=True),
                design_hash,
                provenance_hash,
                setup_hash,
                case_dir,
                job_id,
                None if feasible is None else int(feasible),
                infeasible_reason,
                json.dumps(metrics or {}, sort_keys=True),
                now,
                now,
            ),
        )
        self._conn.commit()
        trial_id = int(cur.lastrowid)  # type: ignore[arg-type]
        return self.get_trial(trial_id)

    def get_trial(self, trial_id: int) -> TrialRecord:
        row = self._conn.execute("SELECT * FROM trials WHERE trial_id = ?", (trial_id,)).fetchone()
        if row is None:
            raise KeyError(f"Trial {trial_id} not found")
        return _row_to_record(row)

    def mark_running(self, trial_id: int, *, case_dir: str, job_id: str) -> TrialRecord:
        self._conn.execute(
            """
            UPDATE trials SET state = 'RUNNING', case_dir = ?, job_id = ?, updated_at = ?
            WHERE trial_id = ?
            """,
            (case_dir, job_id, time.time(), trial_id),
        )
        self._conn.commit()
        return self.get_trial(trial_id)

    def discard_trial(self, trial_id: int) -> None:
        """Delete a trial row that never produced a usable verdict (e.g. interrupted mid-run).

        Frees its CFD budget slot and its provenance hash so the design can be retried.
        """
        self._conn.execute("DELETE FROM trials WHERE trial_id = ?", (trial_id,))
        self._conn.commit()

    def record_lost_job(self, trial_id: int, reason: str) -> TrialRecord:
        """Mark a trial whose job was cancelled or died with its node: no verdict on the design.

        The row stays visible, but ``JOB_LOST`` uses no CFD budget, is not shown to the
        proposers, and does not stop the same design from being submitted again.
        """
        self._conn.execute(
            "UPDATE trials SET state = 'JOB_LOST', infeasible_reason = ?, updated_at = ? WHERE trial_id = ?",
            (reason, time.time(), trial_id),
        )
        self._conn.commit()
        return self.get_trial(trial_id)

    def record_cfd_result(self, trial_id: int, result: TrialResult) -> TrialRecord:
        state = "COMPLETE" if result.feasible else "CFD_FAILED"
        self._conn.execute(
            """
            UPDATE trials SET
                state = ?,
                feasible = ?,
                infeasible_reason = ?,
                downforce_N = ?,
                drag_N = ?,
                ld_ratio = ?,
                cl_a = ?,
                cd_a = ?,
                cm = ?,
                cop_z = ?,
                downforce_sem_N = ?,
                drag_sem_N = ?,
                downforce_drift_pct = ?,
                drag_drift_pct = ?,
                downforce_std_pct = ?,
                drag_std_pct = ?,
                cell_count = ?,
                yplus_mean = ?,
                yplus_max = ?,
                parts_json = ?,
                updated_at = ?
            WHERE trial_id = ?
            """,
            (
                state,
                int(result.feasible),
                result.infeasible_reason,
                result.downforce_N,
                result.drag_N,
                result.ld_ratio,
                result.cl_a,
                result.cd_a,
                result.cm,
                result.cop_z,
                result.downforce_sem_N,
                result.drag_sem_N,
                result.downforce_drift_pct,
                result.drag_drift_pct,
                result.downforce_std_pct,
                result.drag_std_pct,
                result.cell_count,
                result.yplus_mean,
                result.yplus_max,
                json.dumps(result.parts, sort_keys=True),
                time.time(),
                trial_id,
            ),
        )
        self._conn.commit()
        return self.get_trial(trial_id)

    def list_trials(
        self,
        study_name: str,
        *,
        stage: str | None = None,
        states: tuple[str, ...] | None = None,
    ) -> list[TrialRecord]:
        clauses = ["study_name = ?"]
        args: list[Any] = [study_name]
        if stage is not None:
            clauses.append("stage = ?")
            args.append(stage)
        if states:
            ph = ",".join("?" for _ in states)
            clauses.append(f"state IN ({ph})")
            args.extend(states)
        sql = f"SELECT * FROM trials WHERE {' AND '.join(clauses)} ORDER BY trial_id ASC"
        rows = self._conn.execute(sql, args).fetchall()
        return [_row_to_record(r) for r in rows]

    def count_cfd_trials(self, study_name: str, *, stage: str = "explore") -> int:
        """Count trials that consumed (or are consuming) a CFD budget slot."""
        row = self._conn.execute(
            """
            SELECT COUNT(*) FROM trials
            WHERE study_name = ? AND stage = ? AND state IN ('RUNNING', 'COMPLETE', 'CFD_FAILED')
            """,
            (study_name, stage),
        ).fetchone()
        return int(row[0]) if row else 0
