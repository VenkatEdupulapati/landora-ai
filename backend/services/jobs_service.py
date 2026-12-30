"""SQLite WAL asynchronous GIS job queue and SHA-256 simulation result cache."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from config import JOB_MAX_RETRIES, MAX_CONCURRENT_JOBS_PER_CLIENT, STALE_JOB_TIMEOUT_S
from db import DB_PATH, get_connection, utc_now_iso

PIPELINE_CACHE_VERSION = "v2.3"

JOB_STATES = (
    "queued",
    "downloading_data",
    "preparing_data",
    "historical_analysis",
    "suitability_analysis",
    "simulation",
    "generating_results",
    "completed",
    "failed",
    "cancelled",
)
ACTIVE_STATES = {
    "queued",
    "downloading_data",
    "preparing_data",
    "historical_analysis",
    "suitability_analysis",
    "simulation",
    "generating_results",
}
TERMINAL_STATES = {"completed", "failed", "cancelled"}


class TooManyJobsError(RuntimeError):
    """Raised when one client exceeds active concurrent job quota."""


def ensure_job_tables(db_path: Path = DB_PATH) -> None:
    """Create prediction_jobs and prediction_result_cache tables if missing."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with get_connection(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS prediction_jobs (
                job_id TEXT PRIMARY KEY,
                client_id TEXT NOT NULL,
                aoi_id TEXT,
                cache_key TEXT NOT NULL,
                request_json TEXT NOT NULL,
                status TEXT NOT NULL,
                stage TEXT NOT NULL,
                progress_pct INTEGER NOT NULL DEFAULT 0,
                message TEXT NOT NULL DEFAULT '',
                timings_json TEXT NOT NULL DEFAULT '{}',
                result_sim_id TEXT,
                result_aoi_id TEXT,
                cache_hit INTEGER NOT NULL DEFAULT 0,
                error_text TEXT,
                attempts INTEGER NOT NULL DEFAULT 0,
                max_attempts INTEGER NOT NULL DEFAULT 2,
                cancel_requested INTEGER NOT NULL DEFAULT 0,
                worker_id TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                started_at TEXT,
                heartbeat_at TEXT,
                completed_at TEXT
            );

            CREATE TABLE IF NOT EXISTS prediction_result_cache (
                cache_key TEXT PRIMARY KEY,
                aoi_id TEXT NOT NULL,
                sim_id TEXT NOT NULL,
                baseline_year INTEGER,
                baseline_source TEXT,
                target_year INTEGER NOT NULL,
                result_json TEXT NOT NULL,
                timings_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_jobs_status_created
                ON prediction_jobs(status, created_at);
            CREATE INDEX IF NOT EXISTS idx_jobs_client_status
                ON prediction_jobs(client_id, status);

            CREATE TABLE IF NOT EXISTS worker_heartbeats (
                worker_id TEXT PRIMARY KEY,
                active_slots INTEGER NOT NULL DEFAULT 0,
                concurrency INTEGER NOT NULL DEFAULT 1,
                last_seen_at TEXT NOT NULL
            );
            """
        )


def compute_prediction_cache_key(
    aoi_id: str,
    utm_epsg: int,
    target_year: int,
    growth_profile: str,
    annual_growth_rate_pct: float | None,
    neighborhood_weight: float,
    weights_cfg: dict[str, Any] | None,
    include_dem: bool,
    include_buildings: bool,
) -> str:
    """Compute a deterministic SHA-256 key covering geometry, year, weights, and pipeline version."""
    norm_weights = {
        str(k): round(float(v), 5)
        for k, v in sorted((weights_cfg or {}).items())
        if v is not None
    }
    canonical = {
        "v": PIPELINE_CACHE_VERSION,
        "aoi_id": aoi_id,
        "utm_epsg": int(utm_epsg),
        "target_year": int(target_year),
        "growth_profile": str(growth_profile or "moderate").strip().lower(),
        "annual_growth_rate_pct": (
            round(float(annual_growth_rate_pct), 5)
            if annual_growth_rate_pct is not None
            else None
        ),
        "neighborhood_weight": round(float(neighborhood_weight), 5),
        "weights": norm_weights,
        "include_dem": bool(include_dem),
        "include_buildings": bool(include_buildings),
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:32]


def _serialize_job_row(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    try:
        req = json.loads(d.pop("request_json") or "{}")
    except Exception:
        req = {}
    try:
        timings = json.loads(d.pop("timings_json") or "{}")
    except Exception:
        timings = {}
    created = datetime.fromisoformat(d["created_at"])
    now = datetime.now(timezone.utc)
    if d.get("completed_at"):
        try:
            end_dt = datetime.fromisoformat(d["completed_at"])
            elapsed_s = round(max(0.0, (end_dt - created).total_seconds()), 2)
        except Exception:
            elapsed_s = 0.0
    else:
        elapsed_s = round(max(0.0, (now - created).total_seconds()), 2)

    return {
        "job_id": d["job_id"],
        "client_id": d["client_id"],
        "aoi_id": d["aoi_id"],
        "cache_key": d["cache_key"],
        "target_year": req.get("year"),
        "aoi_name": req.get("name"),
        "growth_profile": req.get("growth_profile", "moderate"),
        "status": d["status"],
        "stage": d["stage"],
        "progress_pct": int(d["progress_pct"]),
        "message": d["message"],
        "timings": timings,
        "elapsed_s": elapsed_s,
        "result_sim_id": d["result_sim_id"],
        "result_aoi_id": d["result_aoi_id"],
        "cache_hit": bool(d["cache_hit"]),
        "error": d["error_text"],
        "attempts": int(d["attempts"]),
        "max_attempts": int(d["max_attempts"]),
        "cancel_requested": bool(d["cancel_requested"]),
        "worker_id": d["worker_id"],
        "is_active": d["status"] in ACTIVE_STATES,
        "is_terminal": d["status"] in TERMINAL_STATES,
        "created_at": d["created_at"],
        "updated_at": d["updated_at"],
        "started_at": d["started_at"],
        "completed_at": d["completed_at"],
    }


def submit_job(
    client_id: str,
    aoi_id: str,
    cache_key: str,
    request_payload: dict[str, Any],
    max_attempts: int = JOB_MAX_RETRIES,
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    """Insert a new queued prediction job, enforcing per-client concurrency limits."""
    ensure_job_tables(db_path)
    job_id = f"job_{uuid4().hex[:14]}"
    now = utc_now_iso()
    clean_client = (client_id or "anonymous").strip()[:64] or "anonymous"

    conn = get_connection(db_path)
    try:
        conn.isolation_level = None
        conn.execute("BEGIN IMMEDIATE;")
        active_placeholders = ",".join("?" for _ in ACTIVE_STATES)
        active_count = conn.execute(
            f"SELECT COUNT(*) FROM prediction_jobs WHERE client_id = ? AND status IN ({active_placeholders});",
            (clean_client, *tuple(ACTIVE_STATES)),
        ).fetchone()[0]
        if active_count >= MAX_CONCURRENT_JOBS_PER_CLIENT:
            conn.execute("ROLLBACK;")
            raise TooManyJobsError(
                f"Maximum concurrent jobs ({MAX_CONCURRENT_JOBS_PER_CLIENT}) reached for this session. "
                "Wait for an active simulation to finish or cancel it first."
            )

        conn.execute(
            """
            INSERT INTO prediction_jobs (
                job_id, client_id, aoi_id, cache_key, request_json,
                status, stage, progress_pct, message, timings_json,
                attempts, max_attempts, cancel_requested,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 'queued', 'queued', 0, ?, '{}', 0, ?, 0, ?, ?);
            """,
            (
                job_id,
                clean_client,
                aoi_id,
                cache_key,
                json.dumps(request_payload),
                "Queued — awaiting available GIS background worker",
                int(max_attempts),
                now,
                now,
            ),
        )
        conn.execute("COMMIT;")
        row = conn.execute(
            "SELECT * FROM prediction_jobs WHERE job_id = ?;", (job_id,)
        ).fetchone()
        return _serialize_job_row(row)
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise
    finally:
        conn.close()


def get_job(job_id: str, db_path: Path = DB_PATH) -> dict[str, Any] | None:
    """Return status metadata for one background prediction job."""
    ensure_job_tables(db_path)
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM prediction_jobs WHERE job_id = ?;", (job_id,)
        ).fetchone()
    return _serialize_job_row(row) if row is not None else None


def get_job_raw(job_id: str, db_path: Path = DB_PATH) -> dict[str, Any] | None:
    """Return full job record including request_payload for worker execution."""
    ensure_job_tables(db_path)
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM prediction_jobs WHERE job_id = ?;", (job_id,)
        ).fetchone()
    if row is None:
        return None
    meta = _serialize_job_row(row)
    meta["request"] = json.loads(row["request_json"])
    return meta


def list_jobs(
    client_id: str | None = None,
    limit: int = 20,
    db_path: Path = DB_PATH,
) -> list[dict[str, Any]]:
    """List recent prediction jobs, optionally scoped to one client session."""
    ensure_job_tables(db_path)
    with get_connection(db_path) as conn:
        if client_id:
            rows = conn.execute(
                "SELECT * FROM prediction_jobs WHERE client_id = ? ORDER BY created_at DESC LIMIT ?;",
                (client_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM prediction_jobs ORDER BY created_at DESC LIMIT ?;",
                (limit,),
            ).fetchall()
    return [_serialize_job_row(r) for r in rows]


def claim_next_job(
    worker_id: str,
    heartbeat_stale_s: int = 25,
    db_path: Path = DB_PATH,
) -> dict[str, Any] | None:
    """Atomically recover crashed stale jobs and claim the oldest queued job."""
    ensure_job_tables(db_path)
    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()
    stale_cutoff = (now_dt - timedelta(seconds=max(10, heartbeat_stale_s))).isoformat()
    hard_cutoff = (now_dt - timedelta(seconds=max(60, STALE_JOB_TIMEOUT_S))).isoformat()

    running_states = (
        "downloading_data",
        "preparing_data",
        "historical_analysis",
        "suitability_analysis",
        "simulation",
        "generating_results",
    )
    placeholders = ",".join("?" for _ in running_states)

    conn = get_connection(db_path)
    try:
        conn.isolation_level = None
        conn.execute("BEGIN IMMEDIATE;")

        # 1. Recover jobs orphaned by crashed/restarted workers (heartbeat stale or hard timeout).
        stale_rows = conn.execute(
            f"""
            SELECT job_id, attempts, max_attempts, cancel_requested
            FROM prediction_jobs
            WHERE status IN ({placeholders})
              AND (
                (heartbeat_at IS NOT NULL AND heartbeat_at < ?)
                OR (heartbeat_at IS NULL AND updated_at < ?)
              );
            """,
            (*running_states, stale_cutoff, hard_cutoff),
        ).fetchall()

        for sr in stale_rows:
            if int(sr["cancel_requested"]) == 1:
                conn.execute(
                    """
                    UPDATE prediction_jobs
                    SET status = 'cancelled', stage = 'cancelled', worker_id = NULL,
                        message = 'Cancelled by user.', updated_at = ?, completed_at = ?
                    WHERE job_id = ?;
                    """,
                    (now_iso, now_iso, sr["job_id"]),
                )
            elif int(sr["attempts"]) <= int(sr["max_attempts"]):
                conn.execute(
                    """
                    UPDATE prediction_jobs
                    SET status = 'queued', stage = 'queued', progress_pct = 0, worker_id = NULL,
                        message = 'Recovered interrupted job after worker restart — re-queued automatically.',
                        updated_at = ?
                    WHERE job_id = ?;
                    """,
                    (now_iso, sr["job_id"]),
                )
            else:
                conn.execute(
                    """
                    UPDATE prediction_jobs
                    SET status = 'failed', stage = 'failed', worker_id = NULL,
                        error_text = 'Job interrupted repeatedly across worker restarts.',
                        message = 'Job failed after worker restart recovery limit.',
                        updated_at = ?, completed_at = ?
                    WHERE job_id = ?;
                    """,
                    (now_iso, now_iso, sr["job_id"]),
                )

        # 2. Claim the oldest queued job.
        next_row = conn.execute(
            """
            SELECT job_id FROM prediction_jobs
            WHERE status = 'queued' AND cancel_requested = 0
            ORDER BY created_at ASC
            LIMIT 1;
            """
        ).fetchone()
        if next_row is None:
            conn.execute("COMMIT;")
            return None

        job_id = next_row["job_id"]
        conn.execute(
            """
            UPDATE prediction_jobs
            SET status = 'downloading_data',
                stage = 'downloading_data',
                progress_pct = 5,
                message = 'Assigned to GIS background worker...',
                worker_id = ?,
                attempts = attempts + 1,
                started_at = COALESCE(started_at, ?),
                heartbeat_at = ?,
                updated_at = ?
            WHERE job_id = ?;
            """,
            (worker_id, now_iso, now_iso, now_iso, job_id),
        )
        conn.execute("COMMIT;")
        return get_job_raw(job_id, db_path=db_path)
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise
    finally:
        conn.close()


def claim_specific_job(
    job_id: str, worker_id: str, db_path: Path = DB_PATH
) -> dict[str, Any] | None:
    """Atomically claim a specific job by ID (used by Celery worker entrypoint)."""
    ensure_job_tables(db_path)
    now_iso = utc_now_iso()
    conn = get_connection(db_path)
    try:
        conn.isolation_level = None
        conn.execute("BEGIN IMMEDIATE;")
        row = conn.execute(
            "SELECT status, cancel_requested FROM prediction_jobs WHERE job_id = ?;",
            (job_id,),
        ).fetchone()
        if row is None or row["status"] in TERMINAL_STATES or int(row["cancel_requested"]) == 1:
            conn.execute("ROLLBACK;")
            return None
        conn.execute(
            """
            UPDATE prediction_jobs
            SET status = 'downloading_data',
                stage = 'downloading_data',
                progress_pct = 5,
                worker_id = ?,
                attempts = attempts + 1,
                started_at = COALESCE(started_at, ?),
                heartbeat_at = ?,
                updated_at = ?
            WHERE job_id = ?;
            """,
            (worker_id, now_iso, now_iso, now_iso, job_id),
        )
        conn.execute("COMMIT;")
        return get_job_raw(job_id, db_path=db_path)
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise
    finally:
        conn.close()


def update_job_progress(
    job_id: str,
    status: str,
    progress_pct: int,
    message: str,
    timings: dict[str, Any] | None = None,
    db_path: Path = DB_PATH,
) -> bool:
    """Update real stage, percent, timings, and heartbeat. Returns False if cancelled."""
    now_iso = utc_now_iso()
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT cancel_requested, status, timings_json FROM prediction_jobs WHERE job_id = ?;",
            (job_id,),
        ).fetchone()
        if row is None or int(row["cancel_requested"]) == 1 or row["status"] == "cancelled":
            return False

        merged_timings = json.loads(row["timings_json"] or "{}")
        if timings:
            merged_timings.update(timings)

        conn.execute(
            """
            UPDATE prediction_jobs
            SET status = ?, stage = ?, progress_pct = ?, message = ?,
                timings_json = ?, heartbeat_at = ?, updated_at = ?
            WHERE job_id = ?;
            """,
            (
                status,
                status,
                max(0, min(99, int(progress_pct))),
                message,
                json.dumps(merged_timings),
                now_iso,
                now_iso,
                job_id,
            ),
        )
    return True


def touch_job_heartbeat(
    job_id: str, db_path: Path = DB_PATH
) -> bool:
    """Update worker heartbeat timestamp; returns False if cancellation was requested."""
    now_iso = utc_now_iso()
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT cancel_requested, status FROM prediction_jobs WHERE job_id = ?;",
            (job_id,),
        ).fetchone()
        if row is None or int(row["cancel_requested"]) == 1 or row["status"] == "cancelled":
            return False
        conn.execute(
            "UPDATE prediction_jobs SET heartbeat_at = ?, updated_at = ? WHERE job_id = ?;",
            (now_iso, now_iso, job_id),
        )
    return True


def mark_job_completed(
    job_id: str,
    result_sim_id: str,
    result_aoi_id: str,
    timings: dict[str, Any],
    cache_hit: bool = False,
    message: str = "Simulation complete",
    db_path: Path = DB_PATH,
) -> None:
    """Mark job as completed and attach result sim_id + measured timings."""
    now_iso = utc_now_iso()
    with get_connection(db_path) as conn:
        conn.execute(
            """
            UPDATE prediction_jobs
            SET status = 'completed', stage = 'completed', progress_pct = 100,
                message = ?, timings_json = ?, result_sim_id = ?, result_aoi_id = ?,
                cache_hit = ?, error_text = NULL, worker_id = NULL,
                heartbeat_at = ?, updated_at = ?, completed_at = ?
            WHERE job_id = ?;
            """,
            (
                message,
                json.dumps(timings),
                result_sim_id,
                result_aoi_id,
                1 if cache_hit else 0,
                now_iso,
                now_iso,
                now_iso,
                job_id,
            ),
        )


def mark_job_cancelled(
    job_id: str,
    message: str = "Job cancelled by user.",
    timings: dict[str, Any] | None = None,
    db_path: Path = DB_PATH,
) -> None:
    """Transition job to terminal cancelled state."""
    now_iso = utc_now_iso()
    with get_connection(db_path) as conn:
        conn.execute(
            """
            UPDATE prediction_jobs
            SET status = 'cancelled', stage = 'cancelled', message = ?,
                timings_json = COALESCE(?, timings_json),
                worker_id = NULL, updated_at = ?, completed_at = ?
            WHERE job_id = ?;
            """,
            (
                message,
                json.dumps(timings) if timings is not None else None,
                now_iso,
                now_iso,
                job_id,
            ),
        )


def mark_job_failed(
    job_id: str,
    error_text: str,
    timings: dict[str, Any] | None = None,
    db_path: Path = DB_PATH,
) -> None:
    """Transition job to failed state with readable diagnostic message."""
    now_iso = utc_now_iso()
    with get_connection(db_path) as conn:
        conn.execute(
            """
            UPDATE prediction_jobs
            SET status = 'failed', stage = 'failed', error_text = ?,
                message = ?, timings_json = COALESCE(?, timings_json),
                worker_id = NULL, updated_at = ?, completed_at = ?
            WHERE job_id = ?;
            """,
            (
                error_text[:2000],
                f"Processing failed: {error_text[:180]}",
                json.dumps(timings) if timings is not None else None,
                now_iso,
                now_iso,
                job_id,
            ),
        )


def request_cancel_job(
    job_id: str, client_id: str | None = None, db_path: Path = DB_PATH
) -> dict[str, Any] | None:
    """Cancel a queued job immediately or flag an active job to abort between stages."""
    ensure_job_tables(db_path)
    now_iso = utc_now_iso()
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM prediction_jobs WHERE job_id = ?;", (job_id,)
        ).fetchone()
        if row is None:
            return None
        if client_id and row["client_id"] not in (client_id, "anonymous") and client_id != "admin":
            raise PermissionError("This job belongs to another user session.")
        if row["status"] == "queued":
            conn.execute(
                """
                UPDATE prediction_jobs
                SET status = 'cancelled', stage = 'cancelled', cancel_requested = 1,
                    message = 'Cancelled before processing started.',
                    updated_at = ?, completed_at = ?
                WHERE job_id = ?;
                """,
                (now_iso, now_iso, job_id),
            )
        elif row["status"] in ACTIVE_STATES:
            conn.execute(
                """
                UPDATE prediction_jobs
                SET cancel_requested = 1,
                    message = 'Cancellation requested — stopping after current stage...',
                    updated_at = ?
                WHERE job_id = ?;
                """,
                (now_iso, job_id),
            )
    return get_job(job_id, db_path=db_path)


def retry_job(
    job_id: str, db_path: Path = DB_PATH
) -> dict[str, Any] | None:
    """Re-queue a failed or cancelled job cleanly."""
    ensure_job_tables(db_path)
    now_iso = utc_now_iso()
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM prediction_jobs WHERE job_id = ?;", (job_id,)
        ).fetchone()
        if row is None:
            return None
        if row["status"] in ACTIVE_STATES:
            return _serialize_job_row(row)
        conn.execute(
            """
            UPDATE prediction_jobs
            SET status = 'queued', stage = 'queued', progress_pct = 0,
                message = 'Re-queued for execution...', timings_json = '{}',
                error_text = NULL, cancel_requested = 0, attempts = 0,
                worker_id = NULL, cache_hit = 0,
                started_at = NULL, completed_at = NULL, updated_at = ?
            WHERE job_id = ?;
            """,
            (now_iso, job_id),
        )
    return get_job(job_id, db_path=db_path)


def get_cached_result(
    cache_key: str, db_path: Path = DB_PATH
) -> dict[str, Any] | None:
    """Return cached prediction + historical result payload if valid and uncorrupted."""
    ensure_job_tables(db_path)
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM prediction_result_cache WHERE cache_key = ?;",
            (cache_key,),
        ).fetchone()
    if row is None:
        return None
    try:
        payload = json.loads(row["result_json"])
        timings = json.loads(row["timings_json"] or "{}")
        return {
            "cache_key": row["cache_key"],
            "aoi_id": row["aoi_id"],
            "sim_id": row["sim_id"],
            "baseline_year": row["baseline_year"],
            "baseline_source": row["baseline_source"],
            "target_year": row["target_year"],
            "payload": payload,
            "timings": timings,
            "created_at": row["created_at"],
        }
    except Exception:
        return None


def save_cached_result(
    cache_key: str,
    aoi_id: str,
    sim_id: str,
    baseline_year: int | None,
    baseline_source: str | None,
    target_year: int,
    result_payload: dict[str, Any],
    timings: dict[str, Any],
    db_path: Path = DB_PATH,
) -> None:
    """Persist full prediction + historical payload in deterministic result cache."""
    ensure_job_tables(db_path)
    now_iso = utc_now_iso()
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO prediction_result_cache (
                cache_key, aoi_id, sim_id, baseline_year, baseline_source,
                target_year, result_json, timings_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(cache_key) DO UPDATE SET
                sim_id = excluded.sim_id,
                baseline_year = excluded.baseline_year,
                baseline_source = excluded.baseline_source,
                result_json = excluded.result_json,
                timings_json = excluded.timings_json,
                created_at = excluded.created_at;
            """,
            (
                cache_key,
                aoi_id,
                sim_id,
                baseline_year,
                baseline_source,
                int(target_year),
                json.dumps(result_payload),
                json.dumps(timings),
                now_iso,
            ),
        )


def record_worker_heartbeat(
    worker_id: str,
    active_slots: int,
    concurrency: int,
    db_path: Path = DB_PATH,
) -> None:
    """Persist liveness heartbeat for standby or busy GIS workers."""
    ensure_job_tables(db_path)
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO worker_heartbeats (worker_id, active_slots, concurrency, last_seen_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(worker_id) DO UPDATE SET
                active_slots = excluded.active_slots,
                concurrency = excluded.concurrency,
                last_seen_at = excluded.last_seen_at;
            """,
            (worker_id, int(active_slots), int(concurrency), utc_now_iso()),
        )


def get_active_workers(max_age_s: int = 35, db_path: Path = DB_PATH) -> list[dict[str, Any]]:
    """Return GIS workers whose heartbeat updated within max_age_s seconds."""
    ensure_job_tables(db_path)
    cutoff = (datetime.now(timezone.utc) - timedelta(seconds=max(5, max_age_s))).isoformat()
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT worker_id, active_slots, concurrency, last_seen_at
            FROM worker_heartbeats
            WHERE last_seen_at >= ?
            ORDER BY last_seen_at DESC;
            """,
            (cutoff,),
        ).fetchall()
    return [dict(r) for r in rows]


def get_queue_health_stats(db_path: Path = DB_PATH) -> dict[str, Any]:
    """Return job queue counters, worker heartbeats, and average stage durations."""
    ensure_job_tables(db_path)
    with get_connection(db_path) as conn:
        queued = conn.execute(
            "SELECT COUNT(*) FROM prediction_jobs WHERE status = 'queued';"
        ).fetchone()[0]
        running_placeholders = ",".join(
            "?" for s in ACTIVE_STATES if s != "queued"
        )
        running_tuple = tuple(s for s in ACTIVE_STATES if s != "queued")
        running = conn.execute(
            f"SELECT COUNT(*) FROM prediction_jobs WHERE status IN ({running_placeholders});",
            running_tuple,
        ).fetchone()[0]
        completed = conn.execute(
            "SELECT COUNT(*) FROM prediction_jobs WHERE status = 'completed';"
        ).fetchone()[0]
        failed = conn.execute(
            "SELECT COUNT(*) FROM prediction_jobs WHERE status = 'failed';"
        ).fetchone()[0]
        cached = conn.execute(
            "SELECT COUNT(*) FROM prediction_result_cache;"
        ).fetchone()[0]
        timing_rows = conn.execute(
            """
            SELECT timings_json FROM prediction_jobs
            WHERE status = 'completed' AND cache_hit = 0
            ORDER BY completed_at DESC LIMIT 20;
            """
        ).fetchall()

    totals: list[float] = []
    for tr in timing_rows:
        try:
            td = json.loads(tr["timings_json"] or "{}")
            if td.get("total_s"):
                totals.append(float(td["total_s"]))
        except Exception:
            continue

    workers = get_active_workers(db_path=db_path)
    return {
        "queued_jobs": int(queued),
        "running_jobs": int(running),
        "completed_jobs": int(completed),
        "failed_jobs": int(failed),
        "cached_results": int(cached),
        "active_workers": len(workers),
        "workers": workers,
        "avg_cold_total_s": round(sum(totals) / len(totals), 2) if totals else None,
    }
