"""Safe filesystem & optional S3-compatible object storage layer for rasters, overlays, and reports."""

from __future__ import annotations

import logging
import shutil
from pathlib import Path
from typing import Any

from config import DATA_DIR, S3_BUCKET, S3_ENDPOINT_URL, S3_PREFIX, S3_REGION, STORAGE_BACKEND

logger = logging.getLogger("landora-api.storage")


def resolve_safe_path(base_dir: Path, filename: str) -> Path:
    """Resolve filename strictly inside base_dir, rejecting any directory traversal attempts."""
    if not filename or "/" in filename or "\\" in filename or ".." in filename:
        raise ValueError("Invalid filename (path separators or traversal tokens prohibited).")
    base_resolved = base_dir.resolve()
    target = (base_resolved / filename).resolve()
    if target.parent != base_resolved:
        raise ValueError("Resolved path escapes storage directory.")
    return target


def get_disk_metrics() -> dict[str, Any]:
    """Return total, used, free storage metrics (GB/MB) for DATA_DIR plus cache breakdown."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    usage = shutil.disk_usage(DATA_DIR)

    folder_bytes: dict[str, int] = {}
    for sub in ("landcover", "roads", "buildings", "water", "protected", "historical", "elevation", "outputs", "cache"):
        p = DATA_DIR / sub
        if p.is_dir():
            folder_bytes[sub] = sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
        else:
            folder_bytes[sub] = 0

    return {
        "backend": STORAGE_BACKEND,
        "data_dir": str(DATA_DIR),
        "disk_total_gb": round(usage.total / (1024**3), 2),
        "disk_used_gb": round(usage.used / (1024**3), 2),
        "disk_free_gb": round(usage.free / (1024**3), 2),
        "disk_free_mb": round(usage.free / (1024**2), 1),
        "cache_total_mb": round(sum(folder_bytes.values()) / (1024**2), 2),
        "folder_sizes_mb": {k: round(v / (1024**2), 2) for k, v in folder_bytes.items()},
        "s3_configured": bool(STORAGE_BACKEND == "s3" and S3_BUCKET),
    }


def _s3_client():
    import boto3  # type: ignore[import-not-found]

    kwargs: dict[str, Any] = {"region_name": S3_REGION}
    if S3_ENDPOINT_URL:
        kwargs["endpoint_url"] = S3_ENDPOINT_URL
    return boto3.client("s3", **kwargs)


def archive_artifact_if_enabled(local_path: Path, key_suffix: str) -> str | None:
    """Upload a generated raster/overlay/report to S3/MinIO when STORAGE_BACKEND=s3."""
    if STORAGE_BACKEND != "s3" or not S3_BUCKET or not local_path.is_file():
        return None
    obj_key = f"{S3_PREFIX}/{key_suffix.lstrip('/')}"
    try:
        client = _s3_client()
        client.upload_file(str(local_path), S3_BUCKET, obj_key)
        return f"s3://{S3_BUCKET}/{obj_key}"
    except Exception as exc:
        logger.warning("S3 archive upload failed for %s (%s); local artifact preserved.", obj_key, exc)
        return None


def restore_artifact_from_s3(local_path: Path, key_suffix: str) -> bool:
    """Download a missing local output artifact from S3/MinIO if configured."""
    if STORAGE_BACKEND != "s3" or not S3_BUCKET:
        return False
    obj_key = f"{S3_PREFIX}/{key_suffix.lstrip('/')}"
    try:
        local_path.parent.mkdir(parents=True, exist_ok=True)
        client = _s3_client()
        client.download_file(S3_BUCKET, obj_key, str(local_path))
        return local_path.is_file() and local_path.stat().st_size > 0
    except Exception:
        return False


def check_storage_health() -> dict[str, Any]:
    """Verify writable storage and optional S3 bucket reachability for /ready probe."""
    probe = DATA_DIR / ".health_write_probe"
    writable = False
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        writable = True
    except Exception:
        writable = False

    s3_ok: bool | None = None
    if STORAGE_BACKEND == "s3":
        try:
            _s3_client().head_bucket(Bucket=S3_BUCKET)
            s3_ok = True
        except Exception:
            s3_ok = False

    disk = get_disk_metrics()
    return {
        "writable": writable,
        "disk_free_mb": disk["disk_free_mb"],
        "s3_reachable": s3_ok,
    }
