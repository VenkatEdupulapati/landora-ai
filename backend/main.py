"""FastAPI entry point for Landora Ai – Global Urban Growth & Land-Use Simulator."""

from __future__ import annotations

import importlib
import logging
import os
import platform
import re
import threading
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response

from config import (
    APP_ENV,
    APP_NAME,
    APP_VERSION,
    CORS_ORIGINS,
    ENABLE_INLINE_WORKER,
    JOB_QUEUE_BACKEND,
    MAX_REQUEST_BODY_BYTES,
    MIN_DISK_FREE_MB,
    RATE_LIMIT_HEAVY_RPM,
    RATE_LIMIT_RPM,
    REDIS_URL,
    REQUIRE_CLIENT_OWNERSHIP,
    configure_logging,
)
from db import (
    DATA_DIR,
    DB_PATH,
    get_aoi,
    get_connection,
    get_latest_future_simulation,
    get_saved_prediction_by_id,
    get_workspace_overview,
    init_db,
    upsert_aoi,
)
from models import (
    AOIResponse,
    CreateBBoxAOIRequest,
    CreatePolygonAOIRequest,
    CreateSquareAOIRequest,
    DatasetRecord,
    FetchDataRequest,
    FetchDataResponse,
    FutureSimulationRequest,
    FutureSimulationResponse,
    HealthResponse,
    LandUseAnalysisResponse,
    LocationResult,
    PredictionJobRequest,
    PredictionJobStatusResponse,
    ReadinessResponse,
    SimplePredictionRequest,
    SimplePredictionResponse,
    SimulationRequest,
    SimulationResponse,
    SuitabilityResponse,
    SuitabilityWeights,
)
from services.aoi_service import (
    create_bbox_aoi,
    create_polygon_aoi,
    create_square_aoi,
    reverse_geocode_location,
    search_locations,
)
from services.availability_service import (
    check_data_availability_fast,
    get_availability_job,
    start_availability_job,
)
from services.data_fetcher import assess_and_resolve_baseline, fetch_all_aoi_datasets
from services.future_simulation_service import (
    DEFAULT_BASELINE_YEAR,
    SUPPORTED_FUTURE_YEARS,
    SUPPORTED_SCENARIOS,
    run_future_urban_simulation,
    validate_future_years,
)
from services.historical_service import analyze_historical_ghsl, analyze_historical_timeline
from services.landuse_service import analyze_baseline_landuse, load_aoi_vector_geojson
from services.report_service import generate_aoi_report
from services.simulation_service import run_growth_simulation
from services.suitability_service import compute_suitability
from services.symbol_service import generate_landuse_symbols, inspect_classification_point
from services.year_prediction_service import (
    ALL_SUPPORTED_YEARS,
    PREFERRED_BASELINE_YEAR,
    get_year_options,
    resolve_aoi_for_prediction,
    run_single_year_prediction,
)
from services.jobs_service import (
    TooManyJobsError,
    compute_prediction_cache_key,
    ensure_job_tables,
    get_active_workers,
    get_cached_result,
    get_job,
    get_queue_health_stats,
    list_jobs,
    request_cancel_job,
    retry_job,
    submit_job,
)
from services.postgres_sync import check_postgres_health, ensure_postgres_schema
from services.storage_service import (
    check_storage_health,
    get_disk_metrics,
    resolve_safe_path,
    restore_artifact_from_s3,
)

logger = configure_logging("landora-api")

_SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{4,64}$")
_RATE_LOCK = threading.Lock()
_RATE_BUCKETS: dict[str, deque[float]] = defaultdict(deque)
_HEAVY_PREFIXES = (
    "/api/predict",
    "/api/predictions/jobs",
    "/api/locations/search",
)


def _validate_safe_id(val: str, label: str = "Identifier") -> str:
    if not val or not _SAFE_ID_RE.match(val):
        raise HTTPException(status_code=400, detail=f"Invalid {label} format.")
    return val


def _safe_error_detail(prefix: str, exc: Exception) -> str:
    if APP_ENV == "production":
        return f"{prefix}. Check server logs for request details."
    return f"{prefix}: {exc}"


def _read_system_metrics() -> dict[str, Any]:
    """Read host CPU load and memory usage cleanly without hard dependencies."""
    cpu_count = os.cpu_count() or 1
    load_1m: float | None = None
    mem_total_mb: float | None = None
    mem_avail_mb: float | None = None

    try:
        if hasattr(os, "getloadavg"):
            load_1m = round(os.getloadavg()[0], 2)
    except Exception:
        load_1m = None

    proc_mem = Path("/proc/meminfo")
    if proc_mem.is_file():
        try:
            vals: dict[str, int] = {}
            for line in proc_mem.read_text(encoding="utf-8").splitlines():
                parts = line.split(":")
                if len(parts) == 2:
                    num = parts[1].strip().split()[0]
                    if num.isdigit():
                        vals[parts[0]] = int(num)
            if "MemTotal" in vals:
                mem_total_mb = round(vals["MemTotal"] / 1024.0, 1)
            if "MemAvailable" in vals:
                mem_avail_mb = round(vals["MemAvailable"] / 1024.0, 1)
        except Exception:
            pass
    elif platform.system() == "Windows":
        try:
            import ctypes

            class _MEMSTAT(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = _MEMSTAT()
            stat.dwLength = ctypes.sizeof(_MEMSTAT)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                mem_total_mb = round(stat.ullTotalPhys / (1024**2), 1)
                mem_avail_mb = round(stat.ullAvailPhys / (1024**2), 1)
        except Exception:
            pass

    return {
        "cpu_cores": cpu_count,
        "load_avg_1m": load_1m,
        "memory_total_mb": mem_total_mb,
        "memory_available_mb": mem_avail_mb,
    }

REQUIRED_SUBDIRS = (
    "landcover",
    "roads",
    "buildings",
    "water",
    "protected",
    "historical",
    "elevation",
    "outputs",
    "cache",
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Initialize data folders, SQLite WAL tables, and optional inline fallback worker."""
    for folder in REQUIRED_SUBDIRS:
        (DATA_DIR / folder).mkdir(parents=True, exist_ok=True)
    init_db(DB_PATH)
    ensure_job_tables(DB_PATH)
    ensure_postgres_schema()

    if APP_ENV == "production" and any("localhost" in o or "127.0.0.1" in o or o == "*" for o in CORS_ORIGINS):
        logger.warning(
            "Production startup notice: CORS_ORIGINS contains wildcard or localhost entries (%s).",
            CORS_ORIGINS,
        )

    if ENABLE_INLINE_WORKER and JOB_QUEUE_BACKEND == "sqlite_worker":
        from worker import run_worker_forever

        logger.warning("ENABLE_INLINE_WORKER=true — launching inline background GIS worker thread.")
        t = threading.Thread(target=run_worker_forever, name="inline-gis-worker", daemon=True)
        t.start()
    yield


app = FastAPI(
    title=APP_NAME,
    version=APP_VERSION,
    description=(
        "Independent asynchronous GIS land-use analysis and scenario-driven urban growth "
        "simulator using Sentinel-2, ESA WorldCover, IO LULC, OpenStreetMap, and Copernicus DEM."
    ),
    docs_url="/docs" if APP_ENV != "production" else None,
    redoc_url="/redoc" if APP_ENV != "production" else None,
    lifespan=lifespan,
)

_ALLOW_CREDS = "*" not in CORS_ORIGINS
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=_ALLOW_CREDS,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "X-Client-ID", "X-Request-ID", "Authorization"],
    expose_headers=["X-Request-ID", "Retry-After"],
)


@app.middleware("http")
async def security_ratelimit_and_logging_middleware(request: Request, call_next):
    """Enforce body limits, sliding-window rate limits, request IDs, and security headers."""
    req_id = (request.headers.get("X-Request-ID") or uuid4().hex[:12]).strip()[:64]
    path = request.url.path

    # Reject oversized JSON payloads upfront
    c_len = request.headers.get("content-length")
    if c_len and c_len.isdigit() and int(c_len) > MAX_REQUEST_BODY_BYTES:
        return JSONResponse(
            status_code=413,
            content={"detail": f"Request payload exceeds {MAX_REQUEST_BODY_BYTES // 1024} KB limit."},
            headers={"X-Request-ID": req_id},
        )

    # Exempt orchestration probes and static map asset reads from API write/heavy rate caps
    is_probe = path in ("/health", "/ready", "/api/health", "/api/ready")
    if not is_probe and request.method in ("GET", "POST"):
        forwarded = request.headers.get("x-forwarded-for")
        client_ip = (
            forwarded.split(",")[0].strip()
            if forwarded
            else (request.client.host if request.client else "unknown")
        )
        is_heavy = (
            request.method == "POST"
            and (
                any(path.startswith(p) for p in _HEAVY_PREFIXES)
                or path.endswith(("/fetch-data", "/assess-baseline", "/check-availability", "/historical/analyze", "/future-simulation"))
            )
        )
        bucket_type = "heavy" if is_heavy else "std"
        limit_rpm = RATE_LIMIT_HEAVY_RPM if is_heavy else RATE_LIMIT_RPM
        now_t = time.monotonic()
        b_key = f"{client_ip}:{bucket_type}"
        with _RATE_LOCK:
            dq = _RATE_BUCKETS[b_key]
            cutoff = now_t - 60.0
            while dq and dq[0] < cutoff:
                dq.popleft()
            if len(dq) >= limit_rpm:
                retry_after = max(1, int(round(60.0 - (now_t - dq[0]))))
                return JSONResponse(
                    status_code=429,
                    content={"detail": "Too many requests. Please wait and retry shortly."},
                    headers={"Retry-After": str(retry_after), "X-Request-ID": req_id},
                )
            dq.append(now_t)

    t0 = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        logger.exception("Unhandled error [%s] %s %s", req_id, request.method, path)
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal server error.", "request_id": req_id},
            headers={"X-Request-ID": req_id},
        )

    dur_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    if not is_probe:
        logger.info(
            "req_id=%s method=%s path=%s status=%s duration_ms=%.1f",
            req_id,
            request.method,
            path,
            response.status_code,
            dur_ms,
        )

    response.headers["X-Request-ID"] = req_id
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "geolocation=(), camera=(), microphone=()"
    if APP_ENV == "production":
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response


@app.exception_handler(Exception)
async def _global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    req_id = request.headers.get("X-Request-ID") or uuid4().hex[:12]
    logger.exception("Unhandled exception [%s] on %s", req_id, request.url.path)
    return JSONResponse(
        status_code=500,
        content={"detail": _safe_error_detail("Unexpected server error", exc), "request_id": req_id},
        headers={"X-Request-ID": req_id},
    )


def _check_gis_packages() -> dict[str, str]:
    """Check runtime availability and versions of core GIS/scientific libraries."""
    results: dict[str, str] = {}
    for pkg in ("geopandas", "rasterio", "shapely", "pyproj", "numpy", "scipy"):
        try:
            mod = importlib.import_module(pkg)
            results[pkg] = getattr(mod, "__version__", "installed")
        except Exception as exc:  # pragma: no cover - diagnostic fallback
            results[pkg] = f"missing ({exc})"
    return results


@app.get("/health", response_model=HealthResponse, tags=["System"])
@app.get("/api/health", response_model=HealthResponse, tags=["System"])
def health_check() -> HealthResponse:
    """Verify FastAPI server liveness, database connectivity, folders, and GIS libraries."""
    db_ok = False
    try:
        with get_connection(DB_PATH) as conn:
            conn.execute("SELECT 1;").fetchone()
        db_ok = True
    except Exception:
        db_ok = False

    dirs_ready = all((DATA_DIR / folder).is_dir() for folder in REQUIRED_SUBDIRS)
    gis_status = _check_gis_packages()
    all_gis_ok = all(not v.startswith("missing") for v in gis_status.values())
    q_stats = get_queue_health_stats(DB_PATH) if db_ok else {}

    return HealthResponse(
        status="ok" if (db_ok and dirs_ready and all_gis_ok) else "degraded",
        app_name=APP_NAME,
        app_version=APP_VERSION,
        app_env=APP_ENV,
        database_connected=db_ok,
        gis_libraries=gis_status,
        data_directories_ready=dirs_ready,
        queue_backend=JOB_QUEUE_BACKEND,
        queue_stats=q_stats,
    )


def _evaluate_readiness() -> tuple[bool, dict[str, Any], list[str]]:
    checks: dict[str, Any] = {}
    warnings: list[str] = []

    db_rw = False
    try:
        with get_connection(DB_PATH) as conn:
            conn.execute("SELECT COUNT(*) FROM aois;").fetchone()
        db_rw = True
    except Exception:
        db_rw = False
    checks["sqlite_db"] = {"ok": db_rw}

    pg_status = check_postgres_health()
    if pg_status.get("configured"):
        checks["postgres"] = {"ok": bool(pg_status.get("reachable")), **pg_status}
    else:
        checks["postgres"] = {"ok": True, **pg_status}

    storage = check_storage_health()
    disk_ok = bool(storage["writable"]) and float(storage["disk_free_mb"]) >= MIN_DISK_FREE_MB
    if storage.get("s3_reachable") is False:
        disk_ok = False
    checks["storage"] = {"ok": disk_ok, **storage, "min_free_mb": MIN_DISK_FREE_MB}

    gis_pkgs = _check_gis_packages()
    gis_ok = all(not v.startswith("missing") for v in gis_pkgs.values())
    checks["gis_dependencies"] = {"ok": gis_ok, "versions": gis_pkgs}

    # Verify Queue Broker / Background GIS Worker Readiness
    worker_ok = False
    worker_detail: dict[str, Any] = {"backend": JOB_QUEUE_BACKEND}
    if JOB_QUEUE_BACKEND == "celery":
        redis_ok = False
        celery_workers: list[str] = []
        try:
            import redis  # type: ignore[import-not-found]

            r_client = redis.from_url(REDIS_URL, socket_connect_timeout=2, socket_timeout=2)
            redis_ok = bool(r_client.ping())
        except Exception as exc:
            worker_detail["redis_error"] = str(exc)
        if redis_ok:
            try:
                from celery_app import celery_app

                pong = celery_app.control.inspect(timeout=1.5).ping() or {}
                celery_workers = list(pong.keys())
            except Exception as exc:
                worker_detail["celery_error"] = str(exc)
        worker_ok = redis_ok and len(celery_workers) > 0
        worker_detail.update({"redis_ok": redis_ok, "workers": celery_workers})
    else:
        active_w = get_active_workers(max_age_s=35, db_path=DB_PATH) if db_rw else []
        worker_ok = len(active_w) > 0 or ENABLE_INLINE_WORKER
        worker_detail.update(
            {
                "active_workers": len(active_w),
                "workers": active_w,
                "inline_worker": ENABLE_INLINE_WORKER,
            }
        )
    if not worker_ok:
        warnings.append("No active background GIS worker heartbeat detected.")
    checks["worker"] = {"ok": worker_ok, **worker_detail}

    ready = all(
        bool(checks[k]["ok"])
        for k in ("sqlite_db", "postgres", "storage", "gis_dependencies", "worker")
    )
    return ready, checks, warnings


@app.get("/ready", response_model=ReadinessResponse, tags=["System"])
@app.get("/api/ready", response_model=ReadinessResponse, tags=["System"])
def readiness_check(response: Response) -> ReadinessResponse:
    """Strict production readiness probe checking dependencies, storage, DB, Redis, and workers."""
    ready, checks, warnings = _evaluate_readiness()
    if not ready:
        response.status_code = 503
    return ReadinessResponse(
        ready=ready,
        status="ready" if ready else "not_ready",
        app_name=APP_NAME,
        app_env=APP_ENV,
        checks=checks,
        warnings=warnings,
    )


@app.get("/api/metrics", tags=["System"])
def system_metrics() -> dict[str, Any]:
    """Operational telemetry covering CPU, memory, storage disk usage, workers, and job durations."""
    q_stats = get_queue_health_stats(DB_PATH)
    with get_connection(DB_PATH) as conn:
        recent_failed = [
            dict(r)
            for r in conn.execute(
                """
                SELECT job_id, aoi_id, error_text, attempts, updated_at
                FROM prediction_jobs
                WHERE status = 'failed'
                ORDER BY updated_at DESC LIMIT 10;
                """
            ).fetchall()
        ]
    return {
        "service": APP_NAME,
        "version": APP_VERSION,
        "env": APP_ENV,
        "compute": _read_system_metrics(),
        "storage": get_disk_metrics(),
        "queue": q_stats,
        "recent_failures": recent_failed,
    }


@app.get("/api/locations/search", response_model=list[LocationResult], tags=["AOI"])
def api_search_locations(
    q: str = Query(..., min_length=2, description="City, town, or address to search"),
    limit: int = Query(default=5, ge=1, le=10),
) -> list[LocationResult]:
    """Search any global location via OpenStreetMap Nominatim."""
    try:
        return [LocationResult(**item) for item in search_locations(q, limit=limit)]
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/locations/reverse", tags=["AOI"])
def api_reverse_geocode(
    lat: float = Query(..., ge=-85.0, le=85.0),
    lon: float = Query(..., ge=-180.0, le=180.0),
) -> dict:
    """Resolve any clicked globe or map coordinates worldwide to a human-readable location."""
    try:
        return reverse_geocode_location(lat, lon)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/aoi/{aoi_id}/check-availability", tags=["Datasets"])
def api_check_aoi_availability(
    aoi_id: str, payload: FetchDataRequest | None = None
) -> dict:
    """Fast local-cache + concurrent STAC metadata-only availability check (<1-3s)."""
    aoi = get_aoi(aoi_id, DB_PATH)
    if aoi is None:
        raise HTTPException(status_code=404, detail=f"Study area '{aoi_id}' was not found.")
    opts = payload or FetchDataRequest()
    try:
        return check_data_availability_fast(
            aoi, force_refresh=bool(opts.force_refresh), db_path=DB_PATH
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Availability check failed: {exc}") from exc


@app.post("/api/aoi/{aoi_id}/check-availability/jobs", status_code=202, tags=["Datasets"])
def api_start_aoi_availability_job(
    aoi_id: str, payload: FetchDataRequest | None = None
) -> dict:
    """Queue a fast background STAC availability check returning progressive real stages."""
    aoi = get_aoi(aoi_id, DB_PATH)
    if aoi is None:
        raise HTTPException(status_code=404, detail=f"Study area '{aoi_id}' was not found.")
    opts = payload or FetchDataRequest()
    return start_availability_job(
        aoi, force_refresh=bool(opts.force_refresh), db_path=DB_PATH
    )


@app.get("/api/aoi/{aoi_id}/check-availability/jobs/{job_id}", tags=["Datasets"])
def api_get_aoi_availability_job(aoi_id: str, job_id: str) -> dict:
    """Poll real backend stage progress, timings, and result for an availability check job."""
    job = get_availability_job(job_id, db_path=DB_PATH)
    if job is None or job.get("aoi_id") != aoi_id:
        raise HTTPException(status_code=404, detail=f"Availability job '{job_id}' was not found.")
    return job


@app.post("/api/aoi/{aoi_id}/assess-baseline", tags=["Datasets"])
def api_assess_aoi_baseline(
    aoi_id: str, payload: FetchDataRequest | None = None
) -> dict:
    """Check 2026 baseline satellite availability, cloud cover, quality & compute land-cover stats."""
    aoi = get_aoi(aoi_id, DB_PATH)
    if aoi is None:
        raise HTTPException(status_code=404, detail=f"Study area '{aoi_id}' was not found.")
    opts = payload or FetchDataRequest()
    try:
        ds_res = assess_and_resolve_baseline(
            aoi,
            include_dem=opts.include_dem,
            include_buildings=opts.include_buildings,
            force_refresh=opts.force_refresh,
            db_path=DB_PATH,
        )
        landuse_res = analyze_baseline_landuse(aoi, db_path=DB_PATH)
        return {
            "aoi": aoi,
            "baseline_year": landuse_res["baseline_year"],
            "baseline_source": landuse_res["baseline_source"],
            "baseline_quality": landuse_res["baseline_quality"],
            "landuse": landuse_res,
            "warnings": ds_res["warnings"],
        }
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Baseline assessment failed: {exc}") from exc


@app.post("/api/aoi/square", response_model=AOIResponse, tags=["AOI"])
def api_create_square_aoi(payload: CreateSquareAOIRequest) -> AOIResponse:
    """Generate and persist an accurate UTM square/rectangle AOI in EPSG:4326 GeoJSON."""
    try:
        aoi = create_square_aoi(
            name=payload.name,
            center_lat=payload.center_lat,
            center_lon=payload.center_lon,
            width_km=payload.width_km,
            height_km=payload.height_km,
        )
        upsert_aoi(aoi, DB_PATH)
        return AOIResponse(**aoi)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/aoi/bbox", response_model=AOIResponse, tags=["AOI"])
def api_create_bbox_aoi(payload: CreateBBoxAOIRequest) -> AOIResponse:
    """Generate and persist a custom bounding box AOI selected by the user."""
    try:
        aoi = create_bbox_aoi(
            name=payload.name,
            min_lon=payload.min_lon,
            min_lat=payload.min_lat,
            max_lon=payload.max_lon,
            max_lat=payload.max_lat,
        )
        upsert_aoi(aoi, DB_PATH)
        return AOIResponse(**aoi)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/aoi/polygon", response_model=AOIResponse, tags=["AOI"])
def api_create_polygon_aoi(payload: CreatePolygonAOIRequest) -> AOIResponse:
    """Validate and persist a custom polygon drawn on the Leaflet map."""
    try:
        aoi = create_polygon_aoi(
            name=payload.name,
            polygon_geojson=payload.polygon_geojson,
        )
        upsert_aoi(aoi, DB_PATH)
        return AOIResponse(**aoi)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/aoi/{aoi_id}", response_model=AOIResponse, tags=["AOI"])
def api_get_aoi(aoi_id: str) -> AOIResponse:
    """Fetch a previously created AOI from SQLite."""
    record = get_aoi(aoi_id, DB_PATH)
    if record is None:
        raise HTTPException(status_code=404, detail=f"Study area '{aoi_id}' was not found.")
    return AOIResponse(**record)


@app.post("/api/aoi/{aoi_id}/fetch-data", response_model=FetchDataResponse, tags=["Datasets"])
def api_fetch_aoi_data(
    aoi_id: str, payload: FetchDataRequest | None = None
) -> FetchDataResponse:
    """Download (if not cached) and validate real public geospatial datasets for an AOI."""
    aoi = get_aoi(aoi_id, DB_PATH)
    if aoi is None:
        raise HTTPException(
            status_code=404,
            detail=f"Study area '{aoi_id}' was not found. Create the study area first.",
        )

    opts = payload or FetchDataRequest()
    try:
        result = fetch_all_aoi_datasets(
            aoi,
            include_dem=opts.include_dem,
            include_buildings=opts.include_buildings,
            force_refresh=opts.force_refresh,
            db_path=DB_PATH,
        )
        return FetchDataResponse(
            aoi_id=result["aoi_id"],
            datasets={k: DatasetRecord(**v) for k, v in result["datasets"].items()},
            warnings=result["warnings"],
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Data ingestion error: {exc}") from exc


@app.post("/api/aoi/{aoi_id}/analyze-landuse", response_model=LandUseAnalysisResponse, tags=["Land Use"])
def api_analyze_landuse(aoi_id: str) -> LandUseAnalysisResponse:
    """Standardize datasets to a 10m UTM grid and compute baseline land-use statistics."""
    aoi = get_aoi(aoi_id, DB_PATH)
    if aoi is None:
        raise HTTPException(status_code=404, detail=f"Study area '{aoi_id}' was not found.")
    try:
        result = analyze_baseline_landuse(aoi, db_path=DB_PATH)
        return LandUseAnalysisResponse(**result)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Land-use analysis failed: {exc}") from exc


@app.get("/api/aoi/{aoi_id}/vectors/{layer}", tags=["Land Use"])
def api_get_aoi_vectors(
    aoi_id: str,
    layer: str,
    max_features: int = Query(default=3000, ge=50, le=15000),
) -> dict:
    """Return AOI-clipped GeoJSON vectors (roads, water, or buildings) for map display."""
    aoi = get_aoi(aoi_id, DB_PATH)
    if aoi is None:
        raise HTTPException(status_code=404, detail=f"Study area '{aoi_id}' was not found.")
    try:
        return load_aoi_vector_geojson(
            aoi, layer=layer, max_features=max_features, db_path=DB_PATH
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/aoi/{aoi_id}/overlays/{filename}", tags=["Overlays"])
def api_get_overlay(aoi_id: str, filename: str) -> FileResponse:
    """Serve generated transparent PNG raster overlays securely with traversal protection."""
    _validate_safe_id(aoi_id, "aoi_id")
    if not filename.startswith(f"{aoi_id}_") or not filename.endswith(".png"):
        raise HTTPException(status_code=400, detail="Invalid overlay filename.")
    try:
        target = resolve_safe_path(DATA_DIR / "outputs", filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not target.is_file():
        restore_artifact_from_s3(target, f"outputs/{filename}")
    if not target.is_file():
        raise HTTPException(status_code=404, detail="Overlay image not found. Run analysis first.")
    return FileResponse(target, media_type="image/png")


@app.get("/api/aoi/{aoi_id}/raster-grid", tags=["Overlays"])
def api_get_aoi_raster_grid(
    aoi_id: str,
    year: int | None = Query(default=None),
    profile: str = Query(default="moderate"),
    scenario: str | None = Query(default=None),
) -> dict:
    """Return compressed EPSG:3857 indexed classification bytes for interactive client Canvas rendering."""
    from services.raster_grid_service import build_interactive_raster_payload

    aoi = get_aoi(aoi_id, DB_PATH)
    if aoi is None:
        raise HTTPException(status_code=404, detail=f"Study area '{aoi_id}' was not found.")
    try:
        return build_interactive_raster_payload(
            aoi=aoi,
            year=year,
            profile_key=profile,
            scenario_key=scenario,
            db_path=DB_PATH,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Raster grid load failed: {exc}") from exc


@app.get("/api/aoi/{aoi_id}/symbols", tags=["Land Use"])
def api_get_aoi_symbols(
    aoi_id: str,
    zoom: int = Query(default=14, ge=1, le=20),
    year: int | None = Query(default=None),
    profile: str = Query(default="moderate"),
    scenario: str | None = Query(default=None),
    view: str = Query(default="future"),
    bbox: str | None = Query(default=None, description="west,south,east,north"),
) -> dict:
    """Generate deterministic zoom-scaled land-use symbols strictly inside the confirmed polygon."""
    aoi = get_aoi(aoi_id, DB_PATH)
    if aoi is None:
        raise HTTPException(status_code=404, detail=f"Study area '{aoi_id}' was not found.")

    bbox_tuple: tuple[float, float, float, float] | None = None
    if bbox:
        try:
            parts = [float(v.strip()) for v in bbox.split(",")]
            if len(parts) == 4 and parts[0] < parts[2] and parts[1] < parts[3]:
                bbox_tuple = (parts[0], parts[1], parts[2], parts[3])
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Invalid bbox parameter: {exc}") from exc

    try:
        return generate_landuse_symbols(
            aoi=aoi,
            zoom=zoom,
            year=year,
            profile_key=profile,
            scenario_key=scenario,
            bbox_wgs84=bbox_tuple,
            active_view_mode=view,
            db_path=DB_PATH,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Symbol generation failed: {exc}") from exc


@app.get("/api/aoi/{aoi_id}/pixel-info", tags=["Land Use"])
def api_inspect_pixel_info(
    aoi_id: str,
    lat: float = Query(..., ge=-90.0, le=90.0),
    lon: float = Query(..., ge=-180.0, le=180.0),
    year: int | None = Query(default=None),
    profile: str = Query(default="moderate"),
    scenario: str | None = Query(default=None),
) -> dict:
    """Inspect underlying observed/simulated raster classification at any clicked point."""
    aoi = get_aoi(aoi_id, DB_PATH)
    if aoi is None:
        raise HTTPException(status_code=404, detail=f"Study area '{aoi_id}' was not found.")
    try:
        return inspect_classification_point(
            aoi=aoi,
            lat=lat,
            lon=lon,
            year=year,
            profile_key=profile,
            scenario_key=scenario,
            db_path=DB_PATH,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Point inspection failed: {exc}") from exc


@app.post("/api/aoi/{aoi_id}/suitability", response_model=SuitabilityResponse, tags=["Suitability"])
def api_compute_suitability(
    aoi_id: str, weights: SuitabilityWeights | None = None
) -> SuitabilityResponse:
    """Compute weighted GIS development suitability and hard exclusion masks."""
    aoi = get_aoi(aoi_id, DB_PATH)
    if aoi is None:
        raise HTTPException(status_code=404, detail=f"Study area '{aoi_id}' was not found.")
    try:
        cfg = weights.model_dump() if weights is not None else None
        result = compute_suitability(aoi, weights_cfg=cfg, db_path=DB_PATH)
        return SuitabilityResponse(**result)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Suitability analysis failed: {exc}") from exc


@app.post("/api/aoi/{aoi_id}/simulate", response_model=SimulationResponse, tags=["Simulation"])
def api_run_simulation(
    aoi_id: str, payload: SimulationRequest | None = None
) -> SimulationResponse:
    """Run Low, Medium, and High scenario urban growth simulations and impact analysis."""
    aoi = get_aoi(aoi_id, DB_PATH)
    if aoi is None:
        raise HTTPException(status_code=404, detail=f"Study area '{aoi_id}' was not found.")
    req = payload or SimulationRequest()
    try:
        result = run_growth_simulation(
            aoi,
            weights_cfg=req.weights.model_dump(),
            low_growth_pct=req.low_growth_pct,
            medium_growth_pct=req.medium_growth_pct,
            high_growth_pct=req.high_growth_pct,
            neighborhood_weight=req.neighborhood_weight,
            db_path=DB_PATH,
        )
        return SimulationResponse(**result)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Simulation failed: {exc}") from exc


@app.get("/api/aoi/{aoi_id}/historical", tags=["Historical"])
def api_get_historical(aoi_id: str) -> dict:
    """Return cached historical built-up trend for this AOI."""
    aoi = get_aoi(aoi_id, DB_PATH)
    if aoi is None:
        raise HTTPException(status_code=404, detail=f"Study area '{aoi_id}' was not found.")
    return analyze_historical_ghsl(aoi)


@app.post("/api/aoi/{aoi_id}/historical/analyze", tags=["Historical"])
def api_analyze_historical_timeline(aoi_id: str) -> dict:
    """Stream and analyze real 2016-2026 historical observations clipped strictly to this AOI."""
    aoi = get_aoi(aoi_id, DB_PATH)
    if aoi is None:
        raise HTTPException(status_code=404, detail=f"Study area '{aoi_id}' was not found.")
    try:
        return analyze_historical_timeline(aoi, db_path=DB_PATH)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Historical timeline analysis failed: {exc}") from exc


@app.get("/api/aoi/{aoi_id}/report", tags=["Report"])
def api_generate_report(
    aoi_id: str,
    format: str = Query(default="html", description="html or markdown"),
) -> Response:
    """Generate and return a downloadable HTML or Markdown analysis report."""
    aoi = get_aoi(aoi_id, DB_PATH)
    if aoi is None:
        raise HTTPException(status_code=404, detail=f"Study area '{aoi_id}' was not found.")
    try:
        content, media_type = generate_aoi_report(aoi, fmt=format, db_path=DB_PATH)
        return Response(content=content, media_type=media_type)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/future-simulation/options", tags=["Future Simulation"])
def api_get_future_options() -> dict:
    """Return supported baseline/future target years, scenarios, and default assumptions."""
    return {
        "baseline_year": DEFAULT_BASELINE_YEAR,
        "supported_years": list(SUPPORTED_FUTURE_YEARS),
        "supported_scenarios": list(SUPPORTED_SCENARIOS),
        "default_assumptions": {
            "low_annual_rate_pct": 1.0,
            "medium_annual_rate_pct": 2.2,
            "high_annual_rate_pct": 4.0,
            "neighborhood_weight": 0.22,
        },
        "transparency_note": (
            "Projections allocate cumulative urban cells using GIS weighted suitability "
            "and user-configurable growth assumptions—not machine learning or historical forecasts."
        ),
    }


@app.post(
    "/api/aoi/{aoi_id}/future-simulation",
    response_model=FutureSimulationResponse,
    tags=["Future Simulation"],
)
def api_run_future_simulation(
    aoi_id: str, payload: FutureSimulationRequest | None = None
) -> FutureSimulationResponse:
    """Run cumulative year-wise (2030/2040/2050) urban growth simulation across scenarios."""
    aoi = get_aoi(aoi_id, DB_PATH)
    if aoi is None:
        raise HTTPException(status_code=404, detail=f"Study area '{aoi_id}' was not found.")
    req = payload or FutureSimulationRequest()
    try:
        result = run_future_urban_simulation(
            aoi,
            years=req.years,
            scenarios=req.scenarios,
            weights_cfg=req.weights.model_dump(),
            assumptions_cfg=req.assumptions.model_dump(),
            db_path=DB_PATH,
        )
        return FutureSimulationResponse(**result)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Future simulation failed: {exc}") from exc


@app.get("/api/aoi/{aoi_id}/future-simulation/latest", tags=["Future Simulation"])
def api_get_latest_future_simulation(aoi_id: str) -> dict:
    """Retrieve the latest saved year-wise future urban growth simulation for an AOI."""
    aoi = get_aoi(aoi_id, DB_PATH)
    if aoi is None:
        raise HTTPException(status_code=404, detail=f"Study area '{aoi_id}' was not found.")
    record = get_latest_future_simulation(aoi_id, DB_PATH)
    if record is None:
        raise HTTPException(
            status_code=404,
            detail="No year-wise future simulation has been run for this study area yet.",
        )
    return record["results"]


@app.get("/api/aoi/{aoi_id}/future-simulation/compare", tags=["Future Simulation"])
def api_compare_future_scenarios(
    aoi_id: str,
    years: str | None = Query(default=None, description="Comma-separated years, e.g. 2030,2040,2050"),
) -> dict:
    """Compare Low, Medium, and High scenarios across selected future target years."""
    record = get_latest_future_simulation(aoi_id, DB_PATH)
    if record is None:
        raise HTTPException(
            status_code=404,
            detail="Run a future urban growth simulation first before comparing scenarios.",
        )
    res = record["results"]
    rows = res["year_comparison"]
    if years:
        try:
            wanted = set(validate_future_years([int(y.strip()) for y in years.split(",") if y.strip()]))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        rows = [r for r in rows if r["year"] in wanted]
    return {
        "aoi_id": aoi_id,
        "sim_id": res["sim_id"],
        "baseline_year": res["baseline_year"],
        "baseline_stats": res["baseline_stats"],
        "year_comparison": rows,
        "scenario_comparison": res["scenario_comparison"],
    }


@app.get("/api/aoi/{aoi_id}/future-simulation/stats", tags=["Future Simulation"])
def api_get_future_year_stats(
    aoi_id: str,
    scenario: str = Query(default="medium", description="low, medium, or high"),
) -> dict:
    """Retrieve year-wise land-use statistics (2021 + simulated horizons) for one scenario."""
    record = get_latest_future_simulation(aoi_id, DB_PATH)
    if record is None:
        raise HTTPException(
            status_code=404,
            detail="Run a future urban growth simulation first before fetching year-wise statistics.",
        )
    res = record["results"]
    sc_key = scenario.strip().lower()
    if sc_key not in res["scenarios"]:
        raise HTTPException(
            status_code=400,
            detail=f"Scenario '{scenario}' not present in latest run. Available: {list(res['scenarios'].keys())}",
        )
    sc_data = res["scenarios"][sc_key]
    timeline = [
        {"year": res["baseline_year"], "label": "Baseline 2021", **res["baseline_stats"]}
    ]
    for yr in res["selected_years"]:
        yr_info = sc_data["years"].get(str(yr))
        if yr_info:
            timeline.append({"year": yr, "label": f"Projected {yr}", **yr_info["stats"]})
    return {
        "aoi_id": aoi_id,
        "sim_id": res["sim_id"],
        "scenario_key": sc_key,
        "scenario_label": sc_data["label"],
        "assumed_annual_rate_pct": sc_data["assumed_annual_rate_pct"],
        "timeline": timeline,
        "disclaimer": res["disclaimer"],
    }


@app.get("/api/predict/years", tags=["Prediction"])
def api_get_prediction_years(
    baseline_year: int = Query(default=PREFERRED_BASELINE_YEAR, ge=2014, le=2026)
) -> dict:
    """Return Section 6 future target years (2031..2076) anchored cleanly to baseline_year."""
    return {
        "baseline_year": baseline_year,
        "default_year": 2036 if baseline_year == 2026 else 2031,
        "years": get_year_options(baseline_year=baseline_year),
    }


@app.post("/api/predict", response_model=SimplePredictionResponse, tags=["Prediction"])
def api_run_single_year_prediction(
    payload: SimplePredictionRequest,
) -> SimplePredictionResponse:
    """Run polygon-clipped GIS land-use prediction for a single selected year."""
    try:
        aoi = resolve_aoi_for_prediction(
            name=payload.name,
            polygon_geojson=payload.polygon_geojson,
            aoi_id=payload.aoi_id,
            db_path=DB_PATH,
        )
        result = run_single_year_prediction(
            aoi=aoi,
            year=payload.year,
            growth_profile=payload.growth_profile,
            annual_growth_rate_pct=payload.annual_growth_rate_pct,
            neighborhood_weight=payload.neighborhood_weight,
            weights_cfg=payload.weights.model_dump(),
            include_dem=payload.include_dem,
            include_buildings=payload.include_buildings,
            db_path=DB_PATH,
        )
        return SimplePredictionResponse(**result)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Prediction failed: {exc}") from exc


@app.get("/api/workspace/overview", tags=["Workspace"])
def api_workspace_overview(limit: int = Query(default=15, ge=1, le=50)) -> dict:
    """Return real persisted SQLite counts, study areas, datasets, and recent run history."""
    return get_workspace_overview(db_path=DB_PATH, limit=limit)


@app.get("/api/workspace/runs/{sim_id}", tags=["Workspace"])
def api_get_saved_run(sim_id: str) -> dict:
    """Load a previously executed prediction or simulation run from SQLite by ID."""
    rec = get_saved_prediction_by_id(sim_id=sim_id, db_path=DB_PATH)
    if rec is None:
        raise HTTPException(status_code=404, detail=f"Saved run '{sim_id}' was not found.")
    return rec


def _dispatch_to_worker(job_id: str) -> None:
    """Dispatch queued job to Celery/Redis when configured; SQLite WAL worker polls automatically."""
    if JOB_QUEUE_BACKEND == "celery":
        try:
            from celery_app import run_prediction_job_task

            run_prediction_job_task.delay(job_id)
            logger.info("Dispatched job %s to Celery queue", job_id)
        except Exception as exc:
            logger.error("Celery dispatch failed for %s: %s", job_id, exc)
            raise HTTPException(
                status_code=503,
                detail=f"Background Celery/Redis broker unavailable ({exc}).",
            ) from exc


@app.post(
    "/api/predictions/jobs",
    response_model=PredictionJobStatusResponse,
    status_code=202,
    tags=["Prediction Jobs"],
)
def api_create_prediction_job(
    payload: PredictionJobRequest,
    x_client_id: str | None = Header(default=None, alias="X-Client-ID"),
) -> PredictionJobStatusResponse:
    """Validate input, enqueue background GIS prediction job, and return job_id immediately."""
    if payload.year not in ALL_SUPPORTED_YEARS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported target year '{payload.year}'. Select a supported year.",
        )
    try:
        aoi = resolve_aoi_for_prediction(
            name=payload.name,
            polygon_geojson=payload.polygon_geojson,
            aoi_id=payload.aoi_id,
            db_path=DB_PATH,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    weights_dict = payload.weights.model_dump()
    cache_key = compute_prediction_cache_key(
        aoi_id=aoi["aoi_id"],
        utm_epsg=aoi["utm_epsg"],
        target_year=payload.year,
        growth_profile=payload.growth_profile,
        annual_growth_rate_pct=payload.annual_growth_rate_pct,
        neighborhood_weight=payload.neighborhood_weight,
        weights_cfg=weights_dict,
        include_dem=payload.include_dem,
        include_buildings=payload.include_buildings,
    )
    req_dump = payload.model_dump()
    req_dump["aoi_id"] = aoi["aoi_id"]
    req_dump["name"] = aoi["name"]
    client_id = (x_client_id or "anonymous").strip()[:64] or "anonymous"

    try:
        job = submit_job(
            client_id=client_id,
            aoi_id=aoi["aoi_id"],
            cache_key=cache_key,
            request_payload=req_dump,
            db_path=DB_PATH,
        )
    except TooManyJobsError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc

    _dispatch_to_worker(job["job_id"])
    return PredictionJobStatusResponse(**job)


@app.get(
    "/api/predictions/jobs",
    response_model=list[PredictionJobStatusResponse],
    tags=["Prediction Jobs"],
)
def api_list_prediction_jobs(
    x_client_id: str | None = Header(default=None, alias="X-Client-ID"),
    limit: int = Query(default=20, ge=1, le=50),
) -> list[PredictionJobStatusResponse]:
    """List recent prediction jobs scoped cleanly to X-Client-ID when supplied."""
    jobs = list_jobs(client_id=x_client_id, limit=limit, db_path=DB_PATH)
    return [PredictionJobStatusResponse(**j) for j in jobs]


@app.get(
    "/api/predictions/jobs/{job_id}",
    response_model=PredictionJobStatusResponse,
    tags=["Prediction Jobs"],
)
def api_get_prediction_job(
    job_id: str,
    x_client_id: str | None = Header(default=None, alias="X-Client-ID"),
) -> PredictionJobStatusResponse:
    """Poll real processing stage, progress percent, and stage timings for one job."""
    _validate_safe_id(job_id, "job_id")
    job = get_job(job_id, db_path=DB_PATH)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' was not found.")
    if REQUIRE_CLIENT_OWNERSHIP and x_client_id and job.get("client_id") not in ("anonymous", x_client_id):
        raise HTTPException(status_code=403, detail="Access denied for another client's job.")
    return PredictionJobStatusResponse(**job)


@app.get("/api/predictions/jobs/{job_id}/result", tags=["Prediction Jobs"])
def api_get_prediction_job_result(
    job_id: str,
    x_client_id: str | None = Header(default=None, alias="X-Client-ID"),
) -> dict:
    """Retrieve completed prediction and historical analysis payload for a finished job."""
    _validate_safe_id(job_id, "job_id")
    job = get_job(job_id, db_path=DB_PATH)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' was not found.")
    if REQUIRE_CLIENT_OWNERSHIP and x_client_id and job.get("client_id") not in ("anonymous", x_client_id):
        raise HTTPException(status_code=403, detail="Access denied for another client's result.")
    if job["status"] == "failed":
        raise HTTPException(
            status_code=500,
            detail=job.get("error") or "Prediction job failed.",
        )
    if job["status"] == "cancelled":
        raise HTTPException(status_code=409, detail="Prediction job was cancelled.")
    if job["status"] != "completed":
        raise HTTPException(
            status_code=409,
            detail=f"Job '{job_id}' is still running (stage: {job['stage']}, {job['progress_pct']}%).",
        )

    cached = get_cached_result(job["cache_key"], db_path=DB_PATH)
    if cached and cached.get("payload"):
        payload = cached["payload"]
        return {
            "job_id": job_id,
            "status": "completed",
            "cache_hit": job["cache_hit"],
            "timings": job["timings"],
            "prediction": payload.get("prediction"),
            "historical": payload.get("historical"),
        }

    sim_id = job.get("result_sim_id")
    if sim_id:
        saved = get_saved_prediction_by_id(sim_id, db_path=DB_PATH)
        if saved:
            return {
                "job_id": job_id,
                "status": "completed",
                "cache_hit": job["cache_hit"],
                "timings": job["timings"],
                "prediction": saved["results"],
                "historical": None,
            }

    raise HTTPException(
        status_code=404,
        detail=f"Completed result payload for job '{job_id}' could not be located.",
    )


@app.post(
    "/api/predictions/jobs/{job_id}/cancel",
    response_model=PredictionJobStatusResponse,
    tags=["Prediction Jobs"],
)
def api_cancel_prediction_job(
    job_id: str,
    x_client_id: str | None = Header(default=None, alias="X-Client-ID"),
) -> PredictionJobStatusResponse:
    """Cancel a queued or running prediction job belonging to the caller session."""
    try:
        updated = request_cancel_job(job_id, client_id=x_client_id, db_path=DB_PATH)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' was not found.")
    return PredictionJobStatusResponse(**updated)


@app.post(
    "/api/predictions/jobs/{job_id}/retry",
    response_model=PredictionJobStatusResponse,
    status_code=202,
    tags=["Prediction Jobs"],
)
def api_retry_prediction_job(
    job_id: str,
    x_client_id: str | None = Header(default=None, alias="X-Client-ID"),
) -> PredictionJobStatusResponse:
    """Re-queue a failed or cancelled prediction job cleanly."""
    _validate_safe_id(job_id, "job_id")
    existing = get_job(job_id, db_path=DB_PATH)
    if existing is None:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' was not found.")
    if REQUIRE_CLIENT_OWNERSHIP and x_client_id and existing.get("client_id") not in ("anonymous", x_client_id):
        raise HTTPException(status_code=403, detail="Access denied for another client's job.")
    updated = retry_job(job_id, db_path=DB_PATH)
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' was not found.")
    _dispatch_to_worker(updated["job_id"])
    return PredictionJobStatusResponse(**updated)
