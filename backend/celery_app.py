"""Optional Celery + Redis worker entrypoint for distributed container deployments."""

from __future__ import annotations

import os
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from celery import Celery  # noqa: E402

from config import JOB_TIMEOUT_S, REDIS_URL, configure_logging  # noqa: E402
from db import DB_PATH, init_db  # noqa: E402
from services.job_runner import execute_prediction_job  # noqa: E402
from services.jobs_service import claim_specific_job, ensure_job_tables  # noqa: E402

logger = configure_logging("aig12-celery")

celery_app = Celery(
    "aig12_gis_worker",
    broker=REDIS_URL,
    backend=REDIS_URL,
)
celery_app.conf.update(
    task_default_queue="gis_predictions",
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    task_time_limit=JOB_TIMEOUT_S + 30,
    task_soft_time_limit=JOB_TIMEOUT_S,
    result_expires=86400,
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
)


@celery_app.task(name="aig12.run_prediction_job", bind=True)
def run_prediction_job_task(self, job_id: str) -> dict:
    """Celery task executing one queued GIS prediction job."""
    init_db(DB_PATH)
    ensure_job_tables(DB_PATH)
    worker_name = f"celery-{os.getpid()}"
    claimed = claim_specific_job(job_id, worker_id=worker_name, db_path=DB_PATH)
    if claimed is None:
        logger.info("Skipping Celery job %s (cancelled or already terminal).", job_id)
        return {"status": "skipped", "job_id": job_id}
    return execute_prediction_job(job_id, worker_id=worker_name, db_path=DB_PATH)
