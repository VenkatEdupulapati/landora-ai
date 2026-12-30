"""End-to-end asynchronous GIS job runner executing real staged geospatial processing."""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Any

from config import DATA_DIR, ENABLE_RESULT_CACHE, JOB_TIMEOUT_S
from db import DB_PATH, upsert_aoi
from services.data_fetcher import assess_and_resolve_baseline
from services.historical_service import analyze_historical_timeline
from services.jobs_service import (
    get_cached_result,
    get_job_raw,
    mark_job_cancelled,
    mark_job_completed,
    mark_job_failed,
    save_cached_result,
    touch_job_heartbeat,
    update_job_progress,
)
from services.landuse_service import analyze_baseline_landuse
from services.locks import advisory_lock
from services.suitability_service import compute_suitability
from services.year_prediction_service import resolve_aoi_for_prediction, run_single_year_prediction

logger = logging.getLogger("aig12-worker.runner")


class JobCancelledError(RuntimeError):
    """Raised cleanly when user cancels an active background prediction job."""


def _check_cancelled(job_id: str, db_path: Path) -> None:
    if not touch_job_heartbeat(job_id, db_path=db_path):
        raise JobCancelledError("Cancelled by user request.")


def _overlay_files_exist(aoi_id: str, payload: dict[str, Any]) -> bool:
    """Verify cached prediction overlays still exist on disk before serving cache hit."""
    pred = payload.get("prediction") or {}
    for key in ("overlay", "baseline_overlay", "suitability_overlay"):
        ov = pred.get(key) or {}
        url = str(ov.get("url") or "")
        if url:
            fname = url.rstrip("/").split("/")[-1]
            if not (DATA_DIR / "outputs" / fname).is_file():
                return False
    return True


def execute_prediction_job(
    job_id: str,
    worker_id: str = "worker-local",
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    """Execute one prediction job through all real GIS stages with live progress & caching."""
    job = get_job_raw(job_id, db_path=db_path)
    if job is None:
        raise ValueError(f"Prediction job '{job_id}' does not exist.")
    if job.get("cancel_requested") or job["status"] == "cancelled":
        mark_job_cancelled(job_id, db_path=db_path)
        return {"status": "cancelled", "job_id": job_id}

    req: dict[str, Any] = job["request"]
    cache_key: str = job["cache_key"]
    force_refresh = bool(req.get("force_refresh", False))
    year = int(req["year"])
    growth_profile = str(req.get("growth_profile", "moderate"))
    annual_rate = req.get("annual_growth_rate_pct")
    nbr_weight = float(req.get("neighborhood_weight", 0.22))
    weights_cfg = req.get("weights")
    include_dem = bool(req.get("include_dem", True))
    include_buildings = bool(req.get("include_buildings", True))

    timings: dict[str, float] = {}
    t_total_start = time.perf_counter()

    # Background heartbeat keeps job alive on slow Sentinel/Overpass downloads and checks cancel flag.
    hb_stop = threading.Event()
    timed_out = threading.Event()

    def _heartbeat_loop() -> None:
        while not hb_stop.wait(5.0):
            if (time.perf_counter() - t_total_start) > JOB_TIMEOUT_S:
                timed_out.set()
            touch_job_heartbeat(job_id, db_path=db_path)

    hb_thread = threading.Thread(
        target=_heartbeat_loop, name=f"hb-{job_id[-6:]}", daemon=True
    )
    hb_thread.start()

    try:
        aoi = resolve_aoi_for_prediction(
            name=req.get("name", "Custom Study Polygon"),
            polygon_geojson=req.get("polygon_geojson"),
            aoi_id=req.get("aoi_id") or job.get("aoi_id"),
            db_path=db_path,
        )
        upsert_aoi(aoi, db_path=db_path)
        aoi_id = aoi["aoi_id"]

        # Fast-path: Check deterministic Result Cache when geometry, parameters, and files match.
        if ENABLE_RESULT_CACHE and not force_refresh:
            cached = get_cached_result(cache_key, db_path=db_path)
            if cached and _overlay_files_exist(aoi_id, cached["payload"]):
                if not update_job_progress(
                    job_id,
                    "generating_results",
                    92,
                    "Matched validated prediction result cache — restoring outputs...",
                    timings={"cache_lookup_s": round(time.perf_counter() - t_total_start, 3)},
                    db_path=db_path,
                ):
                    raise JobCancelledError("Cancelled by user request.")

                t_total = round(time.perf_counter() - t_total_start, 3)
                cache_timings = {
                    "download_s": 0.0,
                    "prep_s": 0.0,
                    "historical_s": 0.0,
                    "suitability_s": 0.0,
                    "simulation_s": 0.0,
                    "results_s": t_total,
                    "total_s": t_total,
                    "cache_hit": True,
                }
                mark_job_completed(
                    job_id=job_id,
                    result_sim_id=cached["sim_id"],
                    result_aoi_id=aoi_id,
                    timings=cache_timings,
                    cache_hit=True,
                    message=f"Loaded cached prediction for {aoi['name']} ({year}) in {t_total:.2f}s",
                    db_path=db_path,
                )
                logger.info("Job %s completed via result cache in %.3fs (AOI=%s)", job_id, t_total, aoi_id)
                return {"status": "completed", "job_id": job_id, "cache_hit": True, "timings": cache_timings}

        # Serialize mutations for identical AOI ID while distinct AOIs execute concurrently.
        with advisory_lock(f"aoi:{aoi_id}", timeout_s=float(JOB_TIMEOUT_S)):
            _check_cancelled(job_id, db_path)
            if timed_out.is_set():
                raise TimeoutError(f"Job exceeded configured timeout of {JOB_TIMEOUT_S}s.")

            # Stage 1: Downloading Missing Datasets (reusing local cache where valid)
            if not update_job_progress(
                job_id,
                "downloading_data",
                12,
                f"6. Checking local cache & downloading missing Sentinel-2/WorldCover/OSM bands for {aoi['name']}...",
                db_path=db_path,
            ):
                raise JobCancelledError("Cancelled by user request.")

            t0 = time.perf_counter()
            ds_res = assess_and_resolve_baseline(
                aoi,
                include_dem=include_dem,
                include_buildings=include_buildings,
                force_refresh=force_refresh,
                db_path=db_path,
            )
            timings["download_s"] = round(time.perf_counter() - t0, 3)

            _check_cancelled(job_id, db_path)
            if timed_out.is_set():
                raise TimeoutError(f"Job exceeded configured timeout of {JOB_TIMEOUT_S}s.")

            # Stage 2: Validating Downloaded Data & Clipping 10m UTM Baseline Grid
            if not update_job_progress(
                job_id,
                "preparing_data",
                32,
                "7. Validating downloaded bands & clipping 10 m UTM polygon mask...",
                timings=timings,
                db_path=db_path,
            ):
                raise JobCancelledError("Cancelled by user request.")

            t0 = time.perf_counter()
            landuse_res = analyze_baseline_landuse(aoi, db_path=db_path)
            timings["prep_s"] = round(time.perf_counter() - t0, 3)

            _check_cancelled(job_id, db_path)
            if timed_out.is_set():
                raise TimeoutError(f"Job exceeded configured timeout of {JOB_TIMEOUT_S}s.")

            # Stage 3: Historical Multi-Epoch Analysis & Back-Testing
            if not update_job_progress(
                job_id,
                "historical_analysis",
                50,
                "Analyzing historical land-cover observations (2016-2026) & running back-test...",
                timings=timings,
                db_path=db_path,
            ):
                raise JobCancelledError("Cancelled by user request.")

            t0 = time.perf_counter()
            try:
                historical_res: dict[str, Any] | None = analyze_historical_timeline(
                    aoi,
                    db_path=db_path,
                    precomputed_s2=(ds_res.get("datasets") or {}).get("s2_2026_composite"),
                )
            except Exception as hist_exc:
                logger.warning("Historical timeline partial warning for %s: %s", aoi_id, hist_exc)
                historical_res = None
            timings["historical_s"] = round(time.perf_counter() - t0, 3)

            _check_cancelled(job_id, db_path)
            if timed_out.is_set():
                raise TimeoutError(f"Job exceeded configured timeout of {JOB_TIMEOUT_S}s.")

            # Stage 4: Weighted GIS Suitability Scoring
            if not update_job_progress(
                job_id,
                "suitability_analysis",
                68,
                "Computing weighted GIS suitability, buffers, terrain slope & protections...",
                timings=timings,
                db_path=db_path,
            ):
                raise JobCancelledError("Cancelled by user request.")

            t0 = time.perf_counter()
            suitability_res = compute_suitability(
                aoi, weights_cfg=weights_cfg, db_path=db_path
            )
            timings["suitability_s"] = round(time.perf_counter() - t0, 3)

            _check_cancelled(job_id, db_path)
            if timed_out.is_set():
                raise TimeoutError(f"Job exceeded configured timeout of {JOB_TIMEOUT_S}s.")

            # Stage 5 & 6: Urban Growth Allocation & Final Result Generation
            if not update_job_progress(
                job_id,
                "simulation",
                82,
                f"Allocating cellular urban expansion through {year} ({growth_profile})...",
                timings=timings,
                db_path=db_path,
            ):
                raise JobCancelledError("Cancelled by user request.")

            t_sim_start = time.perf_counter()
            stage_split_time: dict[str, float] = {}

            def _on_sim_stage(stage_name: str, pct: int, msg: str) -> None:
                stage_split_time["results_start"] = time.perf_counter()
                timings["simulation_s"] = round(stage_split_time["results_start"] - t_sim_start, 3)
                update_job_progress(
                    job_id, stage_name, pct, msg, timings=timings, db_path=db_path
                )

            sim_id = f"pred_{year}_{job_id[-8:]}"
            pred_res = run_single_year_prediction(
                aoi=aoi,
                year=year,
                growth_profile=growth_profile,
                annual_growth_rate_pct=annual_rate,
                neighborhood_weight=nbr_weight,
                weights_cfg=weights_cfg,
                include_dem=include_dem,
                include_buildings=include_buildings,
                db_path=db_path,
                precomputed_ds=ds_res,
                precomputed_landuse=landuse_res,
                precomputed_suitability=suitability_res,
                sim_id=sim_id,
                stage_callback=_on_sim_stage,
            )

            end_t = time.perf_counter()
            if "results_start" in stage_split_time:
                timings["results_s"] = round(end_t - stage_split_time["results_start"], 3)
            else:
                timings["simulation_s"] = round(end_t - t_sim_start, 3)
                timings["results_s"] = 0.0

        timings["total_s"] = round(time.perf_counter() - t_total_start, 3)

        from services.storage_service import archive_artifact_if_enabled

        for ov_key in ("overlay", "baseline_overlay", "suitability_overlay"):
            ov_obj = pred_res.get(ov_key) or {}
            ov_url = str(ov_obj.get("url") or "")
            if "/overlays/" in ov_url:
                fname = ov_url.split("/overlays/")[-1].split("?")[0]
                local_ov = Path(pred_res["overlay"].get("local_path") or "") if ov_key == "overlay" else None
                fpath = local_ov if (local_ov and local_ov.is_file()) else (aoi["aoi_id"] and (DATA_DIR / "outputs" / fname))
                if isinstance(fpath, Path) and fpath.is_file():
                    archive_artifact_if_enabled(fpath, f"outputs/{fpath.name}")

        full_payload = {
            "prediction": pred_res,
            "historical": historical_res,
        }
        save_cached_result(
            cache_key=cache_key,
            aoi_id=aoi_id,
            sim_id=pred_res["prediction_id"],
            baseline_year=pred_res.get("baseline_year"),
            baseline_source=pred_res.get("baseline_source"),
            target_year=year,
            result_payload=full_payload,
            timings=timings,
            db_path=db_path,
        )

        mark_job_completed(
            job_id=job_id,
            result_sim_id=pred_res["prediction_id"],
            result_aoi_id=aoi_id,
            timings=timings,
            cache_hit=False,
            message=f"Simulation completed for {aoi['name']} ({year}) in {timings['total_s']:.2f}s",
            db_path=db_path,
        )
        logger.info("Job %s completed cleanly in %.2fs (AOI=%s, cache_hit=False)", job_id, timings["total_s"], aoi_id)
        return {"status": "completed", "job_id": job_id, "cache_hit": False, "timings": timings}

    except JobCancelledError:
        timings["total_s"] = round(time.perf_counter() - t_total_start, 3)
        mark_job_cancelled(job_id, timings=timings, db_path=db_path)
        logger.info("Job %s cancelled cleanly.", job_id)
        return {"status": "cancelled", "job_id": job_id}
    except Exception as exc:
        timings["total_s"] = round(time.perf_counter() - t_total_start, 3)
        logger.exception("Job %s failed: %s", job_id, exc)
        mark_job_failed(job_id, error_text=str(exc), timings=timings, db_path=db_path)
        return {"status": "failed", "job_id": job_id, "error": str(exc)}
    finally:
        hb_stop.set()
        hb_thread.join(timeout=1.5)
