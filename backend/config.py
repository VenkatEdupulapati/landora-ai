"""Centralized environment-driven configuration for API and background GIS workers."""

from __future__ import annotations

import logging
import os
from pathlib import Path

from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BACKEND_DIR.parent

load_dotenv(PROJECT_ROOT / ".env", override=False)
load_dotenv(BACKEND_DIR / ".env", override=False)

APP_NAME: str = os.getenv(
    "APP_NAME", "Landora Ai – Global Urban Growth & Land-Use Simulator"
).strip()
APP_VERSION: str = os.getenv("APP_VERSION", "1.0.0").strip()
APP_ENV: str = os.getenv("APP_ENV", "development").strip().lower()
LOG_LEVEL: str = os.getenv("LOG_LEVEL", "INFO").strip().upper()
JSON_LOGS: bool = os.getenv(
    "JSON_LOGS", "true" if APP_ENV == "production" else "false"
).strip().lower() in ("1", "true", "yes")

API_HOST: str = os.getenv("API_HOST", "0.0.0.0")
API_PORT: int = int(os.getenv("API_PORT", "8000"))

_DEFAULT_ORIGINS = (
    "http://localhost:5173,http://127.0.0.1:5173,"
    "http://localhost:3000,http://127.0.0.1:3000,"
    "http://localhost:8080,http://127.0.0.1:8080"
)
_raw_origins = os.getenv("CORS_ORIGINS", _DEFAULT_ORIGINS)
CORS_ORIGINS: list[str] = [o.strip().rstrip("/") for o in _raw_origins.split(",") if o.strip()]

DATA_DIR: Path = Path(os.getenv("DATA_DIR", str(BACKEND_DIR / "data"))).resolve()
DB_PATH: Path = Path(os.getenv("DB_PATH", str(BACKEND_DIR / "app.db"))).resolve()
DATABASE_URL: str = os.getenv("DATABASE_URL", "").strip()

# Production Object Storage ("local" or "s3" for AWS S3 / Cloudflare R2 / MinIO)
STORAGE_BACKEND: str = os.getenv("STORAGE_BACKEND", "local").strip().lower()
S3_BUCKET: str = os.getenv("S3_BUCKET", "").strip()
S3_ENDPOINT_URL: str = os.getenv("S3_ENDPOINT_URL", "").strip()
S3_REGION: str = os.getenv("S3_REGION", "auto").strip()
S3_PREFIX: str = os.getenv("S3_PREFIX", "landora-ai").strip().strip("/")

# Async Job & Worker settings
JOB_QUEUE_BACKEND: str = os.getenv("JOB_QUEUE_BACKEND", "sqlite_worker").strip().lower()
REDIS_URL: str = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0").strip()
WORKER_CONCURRENCY: int = max(1, min(16, int(os.getenv("WORKER_CONCURRENCY", "3"))))
WORKER_POLL_INTERVAL_S: float = max(0.2, float(os.getenv("WORKER_POLL_INTERVAL_S", "0.5")))
JOB_TIMEOUT_S: int = max(60, int(os.getenv("JOB_TIMEOUT_S", "600")))
JOB_MAX_RETRIES: int = max(0, min(5, int(os.getenv("JOB_MAX_RETRIES", "2"))))
STALE_JOB_TIMEOUT_S: int = max(JOB_TIMEOUT_S + 30, int(os.getenv("STALE_JOB_TIMEOUT_S", "660")))
ENABLE_INLINE_WORKER: bool = os.getenv("ENABLE_INLINE_WORKER", "false").strip().lower() in ("1", "true", "yes")

# Optimization settings
MAX_IO_WORKERS: int = max(2, min(8, int(os.getenv("MAX_IO_WORKERS", "4"))))
S2_MAX_SEASONAL_SCENES: int = max(2, min(6, int(os.getenv("S2_MAX_SEASONAL_SCENES", "3"))))
ENABLE_RESULT_CACHE: bool = os.getenv("ENABLE_RESULT_CACHE", "true").strip().lower() in ("1", "true", "yes")
ENABLE_REGIONAL_TILE_CACHE: bool = os.getenv("ENABLE_REGIONAL_TILE_CACHE", "true").strip().lower() in ("1", "true", "yes")

# Fast Metadata Catalogue & Timeout settings
METADATA_CACHE_TTL_S: int = max(60, int(os.getenv("METADATA_CACHE_TTL_S", "21600")))
CATALOGUE_CONNECT_TIMEOUT_S: float = max(1.0, float(os.getenv("CATALOGUE_CONNECT_TIMEOUT_S", "4.5")))
CATALOGUE_READ_TIMEOUT_S: float = max(2.0, float(os.getenv("CATALOGUE_READ_TIMEOUT_S", "8.0")))
CATALOGUE_MAX_RETRIES: int = max(1, min(4, int(os.getenv("CATALOGUE_MAX_RETRIES", "2"))))

# Security, Rate Limiting & Validation Guardrails
MAX_CONCURRENT_JOBS_PER_CLIENT: int = max(1, int(os.getenv("MAX_CONCURRENT_JOBS_PER_CLIENT", "4")))
RATE_LIMIT_RPM: int = max(20, int(os.getenv("RATE_LIMIT_RPM", "180")))
RATE_LIMIT_HEAVY_RPM: int = max(5, int(os.getenv("RATE_LIMIT_HEAVY_RPM", "30")))
MAX_REQUEST_BODY_BYTES: int = max(65536, int(os.getenv("MAX_REQUEST_BODY_BYTES", str(2 * 1024 * 1024))))
MAX_POLYGON_VERTICES: int = max(100, int(os.getenv("MAX_POLYGON_VERTICES", "2500")))
MAX_POLYGON_HOLES: int = max(1, int(os.getenv("MAX_POLYGON_HOLES", "20")))
MIN_DISK_FREE_MB: int = max(64, int(os.getenv("MIN_DISK_FREE_MB", "256")))
REQUIRE_CLIENT_OWNERSHIP: bool = os.getenv("REQUIRE_CLIENT_OWNERSHIP", "false").strip().lower() in ("1", "true", "yes")


def configure_logging(service_name: str = "landora-api") -> logging.Logger:
    """Configure human-readable dev or JSON-structured production console logging."""
    import json
    from datetime import datetime, timezone

    level = getattr(logging, LOG_LEVEL, logging.INFO)
    root = logging.getLogger()
    root.setLevel(level)
    if not root.handlers:
        handler = logging.StreamHandler()
        if JSON_LOGS:
            class _JsonFmt(logging.Formatter):
                def format(self, record: logging.LogRecord) -> str:
                    payload = {
                        "ts": datetime.now(timezone.utc).isoformat(),
                        "service": service_name,
                        "level": record.levelname,
                        "logger": record.name,
                        "msg": record.getMessage(),
                    }
                    if record.exc_info:
                        payload["exc"] = self.formatException(record.exc_info)
                    return json.dumps(payload, separators=(",", ":"))

            handler.setFormatter(_JsonFmt())
        else:
            handler.setFormatter(
                logging.Formatter(f"%(asctime)s [{service_name}] %(levelname)s %(name)s: %(message)s")
            )
        root.addHandler(handler)
    return logging.getLogger(service_name)
