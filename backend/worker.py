"""Dedicated background GIS worker process (SQLite WAL queue + crash recovery)."""

from __future__ import annotations

import os
import signal
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from config import WORKER_CONCURRENCY, WORKER_POLL_INTERVAL_S, configure_logging  # noqa: E402
from db import DB_PATH, init_db  # noqa: E402
from services.job_runner import execute_prediction_job  # noqa: E402
from services.jobs_service import (  # noqa: E402
    claim_next_job,
    ensure_job_tables,
    record_worker_heartbeat,
)

logger = configure_logging("landora-worker")
HEARTBEAT_STALE_S = int(os.getenv("HEARTBEAT_STALE_S", "25"))


def run_worker_forever(
    concurrency: int = WORKER_CONCURRENCY,
    poll_interval_s: float = WORKER_POLL_INTERVAL_S,
) -> None:
    """Poll SQLite WAL job queue with thread-pool concurrency and clean crash recovery."""
    init_db(DB_PATH)
    ensure_job_tables(DB_PATH)

    worker_base = f"worker-{os.getpid()}-{uuid4().hex[:6]}"
    stop_event = threading.Event()

    def _handle_signal(signum: int, _frame) -> None:
        logger.info("Received signal %s — draining active GIS jobs before shutdown.", signum)
        stop_event.set()

    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGINT, _handle_signal)
        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, _handle_signal)

    logger.info(
        "GIS Worker started: id=%s concurrency=%d poll=%.2fs stale_recovery=%ds db=%s",
        worker_base,
        concurrency,
        poll_interval_s,
        HEARTBEAT_STALE_S,
        DB_PATH,
    )

    in_flight: set = set()
    lock = threading.Lock()

    with ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix="gis-slot") as pool:
        slot_seq = 0
        last_hb = 0.0
        while not stop_event.is_set():
            with lock:
                done = {fut for fut in in_flight if fut.done()}
                in_flight.difference_update(done)
                active_cnt = len(in_flight)
                free_slots = max(0, concurrency - active_cnt)

            now_mono = time.monotonic()
            if now_mono - last_hb >= 5.0:
                try:
                    record_worker_heartbeat(worker_base, active_cnt, concurrency, db_path=DB_PATH)
                    last_hb = now_mono
                except Exception as hb_exc:
                    logger.warning("Failed to record worker heartbeat: %s", hb_exc)

            dispatched = 0
            for _ in range(free_slots):
                if stop_event.is_set():
                    break
                slot_seq += 1
                slot_id = f"{worker_base}-s{slot_seq % concurrency}"
                try:
                    job = claim_next_job(
                        worker_id=slot_id,
                        heartbeat_stale_s=HEARTBEAT_STALE_S,
                        db_path=DB_PATH,
                    )
                except Exception as exc:
                    logger.error("Error claiming job from SQLite queue: %s", exc)
                    break

                if job is None:
                    break

                logger.info(
                    "Claimed job=%s (AOI=%s, year=%s, attempt=%s)",
                    job["job_id"],
                    job.get("aoi_id"),
                    job.get("target_year"),
                    job.get("attempts"),
                )
                fut = pool.submit(execute_prediction_job, job["job_id"], slot_id, DB_PATH)
                with lock:
                    in_flight.add(fut)
                dispatched += 1

            if dispatched == 0:
                stop_event.wait(poll_interval_s)

        logger.info("Waiting for %d in-flight GIS jobs to finish cleanly...", len(in_flight))
        for fut in list(in_flight):
            try:
                fut.result(timeout=30.0)
            except Exception:
                pass
    logger.info("GIS Worker stopped cleanly.")


if __name__ == "__main__":
    run_worker_forever()
