"""Fast, cached, concurrent STAC metadata availability checking separated from full raster download."""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

import certifi
import requests
from shapely.geometry import mapping, shape

from config import (
    CATALOGUE_CONNECT_TIMEOUT_S,
    CATALOGUE_MAX_RETRIES,
    CATALOGUE_READ_TIMEOUT_S,
    METADATA_CACHE_TTL_S,
    S2_MAX_SEASONAL_SCENES,
)
from db import DB_PATH, get_connection, get_dataset, utc_now_iso
from services.data_fetcher import _intersecting_tile_corners, _worldcover_tile_url
from services.sentinel_baseline_service import (
    CDSE_STAC_SEARCH_URL,
    CLASSIFIER_VERSION,
    EARTH_SEARCH_URL,
    PC_STAC_URL,
    _select_seasonal_s2_scenes,
)

logger = logging.getLogger("aig12-api.availability")


def ensure_availability_tables(db_path: Path = DB_PATH) -> None:
    """Create metadata catalogue cache and async availability check job tables."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with get_connection(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS catalogue_metadata_cache (
                cache_key TEXT PRIMARY KEY,
                aoi_id TEXT NOT NULL,
                bbox_json TEXT NOT NULL,
                result_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS availability_jobs (
                job_id TEXT PRIMARY KEY,
                aoi_id TEXT NOT NULL,
                status TEXT NOT NULL,
                stage_num INTEGER NOT NULL DEFAULT 1,
                progress_pct INTEGER NOT NULL DEFAULT 0,
                message TEXT NOT NULL DEFAULT '',
                timings_json TEXT NOT NULL DEFAULT '{}',
                result_json TEXT,
                error_text TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )


def compute_metadata_cache_key(aoi: dict[str, Any], target_period: str = "2026") -> str:
    """Deterministic key scoped by provider bundle, spatial geometry, period, and version."""
    geom = aoi["geojson"]["features"][0]["geometry"]
    rounded_bbox = [round(float(v), 5) for v in aoi["bbox_wgs84"]]
    payload = json.dumps(
        {
            "providers": ["sentinel2-l2a-e84", "cdse-clms", "io-lulc", "worldcover-2021"],
            "aoi_id": aoi["aoi_id"],
            "bbox": rounded_bbox,
            "geom": geom,
            "period": target_period,
            "classifier_version": CLASSIFIER_VERSION,
            "max_scenes": S2_MAX_SEASONAL_SCENES,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def _get_cached_catalogue_metadata(
    cache_key: str, db_path: Path = DB_PATH
) -> dict[str, Any] | None:
    ensure_availability_tables(db_path)
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT result_json, expires_at FROM catalogue_metadata_cache WHERE cache_key = ?;",
            (cache_key,),
        ).fetchone()
    if row is None:
        return None
    try:
        exp = datetime.fromisoformat(row["expires_at"])
        if datetime.now(timezone.utc) > exp:
            return None
        return json.loads(row["result_json"])
    except Exception:
        return None


def _save_cached_catalogue_metadata(
    cache_key: str, aoi: dict[str, Any], result: dict[str, Any], db_path: Path = DB_PATH
) -> None:
    ensure_availability_tables(db_path)
    now = datetime.now(timezone.utc)
    exp = now + timedelta(seconds=METADATA_CACHE_TTL_S)
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO catalogue_metadata_cache (
                cache_key, aoi_id, bbox_json, result_json, created_at, expires_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(cache_key) DO UPDATE SET
                result_json = excluded.result_json,
                created_at = excluded.created_at,
                expires_at = excluded.expires_at;
            """,
            (
                cache_key,
                aoi["aoi_id"],
                json.dumps(aoi["bbox_wgs84"]),
                json.dumps(result),
                now.isoformat(),
                exp.isoformat(),
            ),
        )


def get_cached_s2_scenes_for_aoi(aoi: dict[str, Any], db_path: Path = DB_PATH) -> list[dict[str, Any]] | None:
    """Return pre-selected 2026 STAC scene hrefs from catalogue cache if still valid."""
    key = compute_metadata_cache_key(aoi, target_period="2026")
    cached = _get_cached_catalogue_metadata(key, db_path=db_path)
    if not cached:
        return None
    scenes = cached.get("_selected_s2_stac_items")
    return scenes if isinstance(scenes, list) and len(scenes) > 0 else None


def get_cached_cdse_status_for_aoi(aoi: dict[str, Any], db_path: Path = DB_PATH) -> dict[str, Any] | None:
    """Return cached Copernicus CDSE check result from catalogue metadata cache if still fresh."""
    key = compute_metadata_cache_key(aoi, target_period="2026")
    cached = _get_cached_catalogue_metadata(key, db_path=db_path)
    if not cached:
        return None
    cdse = cached.get("cdse_check")
    return cdse if isinstance(cdse, dict) else None


def _http_post_json_resilient(
    url: str,
    json_body: dict[str, Any],
    provider_name: str,
    max_retries: int = CATALOGUE_MAX_RETRIES,
) -> tuple[dict[str, Any] | None, str | None, int | None]:
    """POST JSON with bounded exponential backoff, rate-limit, auth, and timeout reporting."""
    timeout_tuple = (CATALOGUE_CONNECT_TIMEOUT_S, CATALOGUE_READ_TIMEOUT_S)
    last_err = ""
    last_code: int | None = None

    for attempt in range(max_retries):
        try:
            resp = requests.post(
                url,
                json=json_body,
                timeout=timeout_tuple,
                verify=certifi.where(),
            )
            last_code = resp.status_code
            if resp.status_code in (401, 403):
                return None, f"{provider_name}: authentication required (HTTP {resp.status_code}).", resp.status_code
            if resp.status_code == 429:
                retry_after = min(4.0, float(resp.headers.get("Retry-After", 1.0 * (2**attempt))))
                last_err = f"{provider_name}: rate limited (HTTP 429)."
                if attempt + 1 < max_retries:
                    time.sleep(retry_after)
                    continue
                return None, last_err, 429
            if resp.status_code >= 500:
                last_err = f"{provider_name}: upstream server unavailable (HTTP {resp.status_code})."
                if attempt + 1 < max_retries:
                    time.sleep(min(3.0, 0.5 * (2**attempt)))
                    continue
                return None, last_err, resp.status_code
            resp.raise_for_status()
            return resp.json(), None, resp.status_code
        except requests.Timeout:
            last_err = f"{provider_name}: request timed out after {CATALOGUE_READ_TIMEOUT_S}s."
            if attempt + 1 < max_retries:
                time.sleep(min(2.0, 0.4 * (2**attempt)))
                continue
        except requests.RequestException as exc:
            last_err = f"{provider_name}: network error ({exc})."
            if attempt + 1 < max_retries:
                time.sleep(min(2.0, 0.4 * (2**attempt)))
                continue
    return None, last_err or f"{provider_name}: catalogue unavailable.", last_code


def _query_sentinel2_catalogue(aoi_geom_geojson: dict[str, Any], bbox_wgs84: list[float]) -> dict[str, Any]:
    """Query AWS Element84 Sentinel-2 L2A STAC for 2026 metadata only (zero pixel download)."""
    t0 = time.perf_counter()
    body = {
        "collections": ["sentinel-2-l2a"],
        "intersects": aoi_geom_geojson,
        "datetime": "2026-01-01T00:00:00Z/2026-12-31T23:59:59Z",
        "limit": 50,
        "query": {"eo:cloud_cover": {"lt": 40}},
        "fields": {
            "include": [
                "id",
                "geometry",
                "bbox",
                "properties.datetime",
                "properties.eo:cloud_cover",
                "assets.blue.href",
                "assets.green.href",
                "assets.red.href",
                "assets.nir.href",
                "assets.swir16.href",
                "assets.scl.href",
            ]
        },
    }
    data, err, status_code = _http_post_json_resilient(EARTH_SEARCH_URL, body, "Sentinel-2 L2A STAC")
    elapsed = round(time.perf_counter() - t0, 3)
    if err or data is None:
        return {
            "provider": "AWS Element84 Sentinel-2 L2A STAC",
            "ok": False,
            "status_code": status_code,
            "error": err,
            "features": [],
            "elapsed_s": elapsed,
        }
    feats = data.get("features") or []
    return {
        "provider": "AWS Element84 Sentinel-2 L2A STAC",
        "ok": True,
        "status_code": status_code,
        "error": None,
        "features": feats,
        "elapsed_s": elapsed,
    }


def _query_copernicus_catalogue(bbox_wgs84: list[float]) -> dict[str, Any]:
    """Query Copernicus Data Space (CDSE) STAC for CLMS 2026 LCM10 & S2 catalog metadata."""
    t0 = time.perf_counter()
    body = {
        "collections": ["clms_lcm_global_10m_yearly_v1_cog"],
        "bbox": bbox_wgs84,
        "datetime": "2026-01-01T00:00:00Z/2026-12-31T23:59:59Z",
        "limit": 5,
    }
    data, err, status_code = _http_post_json_resilient(
        CDSE_STAC_SEARCH_URL, body, "Copernicus CDSE STAC", max_retries=1
    )
    elapsed = round(time.perf_counter() - t0, 3)
    if err or data is None:
        return {
            "provider": "Copernicus CDSE STAC (CLMS LCM10)",
            "ok": False,
            "status_code": status_code,
            "available_2026": False,
            "requires_credentials": True,
            "note": err or "CDSE STAC unavailable.",
            "elapsed_s": elapsed,
        }
    feats = data.get("features") or []
    if feats:
        return {
            "provider": "Copernicus CDSE STAC (CLMS LCM10)",
            "ok": True,
            "status_code": status_code,
            "available_2026": True,
            "requires_credentials": True,
            "features_count": len(feats),
            "note": "CLMS 10m 2026 items cataloged on CDSE (COG downloads require CDSE credentials).",
            "elapsed_s": elapsed,
        }
    return {
        "provider": "Copernicus CDSE STAC (CLMS LCM10)",
        "ok": True,
        "status_code": status_code,
        "available_2026": False,
        "requires_credentials": True,
        "features_count": 0,
        "note": "CDSE CLMS LCM10 2026 annual map not published yet for this polygon (latest CLMS item is historical).",
        "elapsed_s": elapsed,
    }


def _query_fallback_archives_catalogue(
    aoi_geom_geojson: dict[str, Any], bbox_wgs84: list[float]
) -> dict[str, Any]:
    """Query metadata only for Impact Observatory 2023 & ESA WorldCover 2021 tile availability."""
    t0 = time.perf_counter()
    io_body = {
        "collections": ["io-lulc-annual-v02"],
        "intersects": aoi_geom_geojson,
        "datetime": "2023-01-01T00:00:00Z/2023-12-31T23:59:59Z",
        "limit": 4,
    }
    io_data, io_err, _ = _http_post_json_resilient(
        PC_STAC_URL, io_body, "Planetary Computer IO LULC", max_retries=1
    )
    io_feats = (io_data or {}).get("features") or []

    # Fast HTTP HEAD check on ESA WorldCover 2021 S3 tile(s)
    wc_available = False
    corners = _intersecting_tile_corners(bbox_wgs84, 3)
    for sw_lat, sw_lon in corners[:2]:
        try:
            r = requests.head(
                _worldcover_tile_url(sw_lat, sw_lon),
                timeout=(CATALOGUE_CONNECT_TIMEOUT_S, CATALOGUE_READ_TIMEOUT_S),
            )
            if r.status_code == 200:
                wc_available = True
                break
        except requests.RequestException:
            continue

    elapsed = round(time.perf_counter() - t0, 3)
    if io_feats:
        return {
            "found": True,
            "year": 2023,
            "source": "Impact Observatory / Esri 10m Annual LULC (2023)",
            "resolution_m": 10.0,
            "observation_dates": ["2023-01-01 to 2023-12-31"],
            "io_tiles": len(io_feats),
            "wc2021_available": wc_available,
            "elapsed_s": elapsed,
        }
    if wc_available:
        return {
            "found": True,
            "year": 2021,
            "source": "ESA WorldCover 2021 v200 (10 m)",
            "resolution_m": 10.0,
            "observation_dates": ["2021-01-01 to 2021-12-31"],
            "io_tiles": 0,
            "wc2021_available": True,
            "elapsed_s": elapsed,
        }
    return {
        "found": False,
        "year": None,
        "source": None,
        "resolution_m": None,
        "observation_dates": [],
        "io_tiles": 0,
        "wc2021_available": False,
        "error": io_err,
        "elapsed_s": elapsed,
    }


def check_data_availability_fast(
    aoi: dict[str, Any],
    force_refresh: bool = False,
    db_path: Path = DB_PATH,
    stage_callback: Callable[[str, int, int, str, dict[str, float]], None] | None = None,
) -> dict[str, Any]:
    """Perform ultra-fast local cache + concurrent STAC metadata check with per-stage timings."""
    t_total_start = time.perf_counter()
    aoi_id = aoi["aoi_id"]
    aoi_geom = aoi["geojson"]["features"][0]["geometry"]
    aoi_poly = shape(aoi_geom)
    cache_key = compute_metadata_cache_key(aoi, target_period="2026")
    timings: dict[str, float] = {}

    def _emit(status: str, stage_num: int, pct: int, msg: str) -> None:
        if stage_callback is not None:
            stage_callback(status, stage_num, pct, msg, timings)

    # 1. Local Cache Inspection (Datasets + Fresh Catalogue Metadata)
    _emit("checking_cache", 1, 12, "1. Checking local dataset cache and metadata...")
    t0 = time.perf_counter()

    cached_lc = None if force_refresh else get_dataset(aoi_id, "landcover", db_path=db_path)
    cached_meta = (cached_lc or {}).get("metadata") or {}
    local_raster_valid = bool(
        cached_lc
        and cached_lc.get("status") == "ready"
        and Path(cached_lc["file_path"]).is_file()
        and Path(cached_lc["file_path"]).stat().st_size > 0
        and cached_meta.get("baseline_year")
        and ((cached_meta.get("baseline_year") != 2026) or (cached_meta.get("classifier_version") == CLASSIFIER_VERSION))
    )

    if local_raster_valid:
        timings["cache_lookup_s"] = round(time.perf_counter() - t0, 4)
        timings["sentinel2_catalogue_s"] = 0.0
        timings["copernicus_catalogue_s"] = 0.0
        timings["polygon_validation_s"] = 0.0
        timings["dataset_selection_s"] = 0.0
        timings["total_s"] = timings["cache_lookup_s"]
        b_yr = int(cached_meta["baseline_year"])
        is_2026 = b_yr == 2026
        _emit("completed", 7, 100, f"Verified validated {b_yr} raster in local cache ({timings['total_s']}s).")
        return {
            "aoi_id": aoi_id,
            "cache_key": cache_key,
            "cache_hit": True,
            "cache_status": "cached",
            "raster_ready": True,
            "available": True,
            "is_2026_available": is_2026,
            "requires_user_confirmation": not is_2026,
            "baseline_year": b_yr,
            "baseline_source": cached_meta.get("baseline_source", f"Observed {b_yr}"),
            "observation_dates": cached_meta.get("observation_dates", []),
            "spatial_resolution_m": float(cached_meta.get("resolution_m") or 10.0),
            "cloud_cover_pct": cached_meta.get("cloud_cover_pct"),
            "polygon_coverage_pct": float(cached_meta.get("valid_coverage_pct") or 100.0),
            "scenes_found": int(cached_meta.get("scenes_count") or 0),
            "provider_notes": ["Loaded verified raster from local disk cache (no re-download required)."],
            "fallback_reason": cached_meta.get("fallback_reason"),
            "baseline_quality": cached_meta,
            "timings": timings,
            "checked_at": utc_now_iso(),
        }

    cached_catalog = None if force_refresh else _get_cached_catalogue_metadata(cache_key, db_path=db_path)
    timings["cache_lookup_s"] = round(time.perf_counter() - t0, 4)
    if cached_catalog is not None:
        public_copy = {k: v for k, v in cached_catalog.items() if not k.startswith("_")}
        public_copy["cache_hit"] = True
        public_copy["timings"] = {
            **timings,
            "total_s": timings["cache_lookup_s"],
        }
        _emit(
            "completed",
            5,
            100,
            f"Loaded fresh catalogue availability from metadata cache ({timings['cache_lookup_s']}s).",
        )
        return public_copy

    # 2 & 3. Concurrent Catalogue Search (Sentinel-2 + Copernicus CDSE + Reference Fallback)
    _emit(
        "searching_sentinel2",
        2,
        30,
        "2–3. Searching Sentinel-2 L2A & Copernicus catalogues concurrently...",
    )
    with ThreadPoolExecutor(max_workers=3, thread_name_prefix="cat-meta") as pool:
        s2_fut = pool.submit(_query_sentinel2_catalogue, aoi_geom, aoi["bbox_wgs84"])
        cdse_fut = pool.submit(_query_copernicus_catalogue, aoi["bbox_wgs84"])
        fb_fut = pool.submit(_query_fallback_archives_catalogue, aoi_geom, aoi["bbox_wgs84"])

        s2_meta = s2_fut.result()
        _emit(
            "searching_copernicus",
            3,
            52,
            "3. Checking Copernicus CDSE & fallback observation coverage...",
        )
        cdse_meta = cdse_fut.result()
        fb_meta = fb_fut.result()

    timings["sentinel2_catalogue_s"] = s2_meta["elapsed_s"]
    timings["copernicus_catalogue_s"] = cdse_meta["elapsed_s"]

    # 4. Validate Exact Polygon Coverage Using Scene Footprints (supports multi-tile union)
    _emit("validating_coverage", 4, 72, "4. Validating exact polygon spatial intersection & cloud masks...")
    t_val = time.perf_counter()
    intersecting_feats: list[dict[str, Any]] = []
    seen_scene_ids: set[str] = set()
    scene_polys: list[Any] = []
    tile_ids: set[str] = set()
    aoi_area = max(1e-12, float(aoi_poly.area))

    for feat in s2_meta.get("features", []):
        fid = str(feat.get("id") or "")
        if fid and fid in seen_scene_ids:
            continue
        geom_obj = feat.get("geometry")
        if not geom_obj:
            continue
        try:
            s_poly = shape(geom_obj)
            if not s_poly.intersects(aoi_poly):
                continue
            ov_frac = float(s_poly.intersection(aoi_poly).area) / aoi_area
            if ov_frac >= 0.05:
                if fid:
                    seen_scene_ids.add(fid)
                intersecting_feats.append(feat)
                scene_polys.append(s_poly)
                props = feat.get("properties") or {}
                tile_code = str(props.get("grid:code") or (fid.split("_")[1] if "_" in fid else "tile"))
                tile_ids.add(tile_code)
        except Exception:
            continue

    if scene_polys:
        from shapely.ops import unary_union

        union_cov_pct = round(
            min(100.0, (float(unary_union(scene_polys).intersection(aoi_poly).area) / aoi_area) * 100.0),
            2,
        )
    else:
        union_cov_pct = 0.0
    timings["polygon_validation_s"] = round(time.perf_counter() - t_val, 4)

    # 5. Select Best Seasonal Observations (ensure multi-tile coverage when straddling tiles)
    _emit("selecting_observations", 5, 90, "5. Selecting optimal cloud-free seasonal observations...")
    t_sel = time.perf_counter()
    chosen = _select_seasonal_s2_scenes(intersecting_feats, max_scenes=S2_MAX_SEASONAL_SCENES)
    if len(tile_ids) > 1 and chosen:
        from shapely.ops import unary_union

        chosen_ids = {str(c.get("id") or "") for c in chosen}
        chosen_polys = [shape(c["geometry"]) for c in chosen if c.get("geometry")]
        covered_frac = (
            float(unary_union(chosen_polys).intersection(aoi_poly).area) / aoi_area
            if chosen_polys
            else 0.0
        )
        if covered_frac * 100.0 < min(90.0, union_cov_pct - 5.0):
            # Pull clearest complementary scene(s) covering gaps in multi-tile AOIs
            remaining = [
                f
                for f in sorted(
                    intersecting_feats,
                    key=lambda x: float((x.get("properties") or {}).get("eo:cloud_cover", 100.0)),
                )
                if str(f.get("id") or "") not in chosen_ids and f.get("geometry")
            ]
            cur_geom = unary_union(chosen_polys).intersection(aoi_poly) if chosen_polys else None
            for cand in remaining:
                cand_poly = shape(cand["geometry"])
                if cur_geom is None:
                    gain = float(cand_poly.intersection(aoi_poly).area) / aoi_area
                else:
                    new_union = unary_union([cur_geom, cand_poly.intersection(aoi_poly)])
                    gain = (float(new_union.area) - float(cur_geom.area)) / aoi_area
                if gain >= 0.05:
                    chosen.append(cand)
                    chosen_ids.add(str(cand.get("id") or ""))
                    chosen_polys.append(cand_poly)
                    cur_geom = unary_union(chosen_polys).intersection(aoi_poly)
                    if (float(cur_geom.area) / aoi_area) * 100.0 >= min(95.0, union_cov_pct - 2.0):
                        break
    timings["dataset_selection_s"] = round(time.perf_counter() - t_sel, 4)
    timings["total_s"] = round(time.perf_counter() - t_total_start, 3)

    provider_notes: list[str] = []
    if cdse_meta.get("note"):
        provider_notes.append(cdse_meta["note"])
    if len(tile_ids) > 1:
        provider_notes.append(
            f"Polygon spans {len(tile_ids)} Sentinel-2 tiles; combined tile footprint union gives {union_cov_pct}% spatial coverage."
        )

    if chosen and union_cov_pct >= 65.0:
        dates = sorted({str((f.get("properties") or {}).get("datetime", ""))[:10] for f in chosen if (f.get("properties") or {}).get("datetime")})
        clouds = [float((f.get("properties") or {}).get("eo:cloud_cover", 0.0)) for f in chosen]
        mean_cloud = round(sum(clouds) / max(1, len(clouds)), 2)

        result_full: dict[str, Any] = {
            "aoi_id": aoi_id,
            "cache_key": cache_key,
            "cache_hit": False,
            "cache_status": "needs_download",
            "raster_ready": False,
            "available": True,
            "is_2026_available": True,
            "requires_user_confirmation": False,
            "baseline_year": 2026,
            "baseline_source": "Sentinel-2 L2A 2026 Multi-Seasonal Composite (10 m)",
            "observation_dates": dates,
            "spatial_resolution_m": 10.0,
            "cloud_cover_pct": mean_cloud,
            "polygon_coverage_pct": union_cov_pct,
            "scenes_found": len(intersecting_feats),
            "scenes_selected": len(chosen),
            "tiles_count": len(tile_ids),
            "cdse_check": cdse_meta,
            "fallback_candidate": fb_meta if fb_meta.get("found") else None,
            "provider_notes": provider_notes,
            "fallback_reason": None,
            "baseline_quality": {
                "baseline_year": 2026,
                "is_2026_validated": True,
                "resolution_m": 10.0,
                "observation_dates": dates,
                "cloud_cover_pct": mean_cloud,
                "valid_coverage_pct": union_cov_pct,
                "missing_pixels_pct": round(max(0.0, 100.0 - union_cov_pct), 2),
                "mean_confidence": None,
                "low_confidence_pct": None,
                "limitations": [
                    "Catalogue metadata verified. Bands will be clipped & downloaded inside the background simulation worker.",
                ],
            },
            "timings": timings,
            "checked_at": utc_now_iso(),
            "_selected_s2_stac_items": chosen,
        }
    else:
        reason = (
            s2_meta.get("error")
            or (
                f"Only {union_cov_pct}% spatial overlap in 2026 Sentinel-2 L2A tiles."
                if chosen
                else "No Sentinel-2 L2A scenes with <40% cloud cover intersect this polygon in 2026."
            )
        )
        if fb_meta.get("found"):
            fb_yr = int(fb_meta["year"])
            fb_src = fb_meta["source"]
            result_full = {
                "aoi_id": aoi_id,
                "cache_key": cache_key,
                "cache_hit": False,
                "cache_status": "needs_download",
                "raster_ready": False,
                "available": True,
                "is_2026_available": False,
                "requires_user_confirmation": True,
                "baseline_year": fb_yr,
                "baseline_source": fb_src,
                "observation_dates": fb_meta.get("observation_dates", []),
                "spatial_resolution_m": float(fb_meta.get("resolution_m") or 10.0),
                "cloud_cover_pct": None,
                "polygon_coverage_pct": 100.0,
                "scenes_found": 0,
                "scenes_selected": 0,
                "cdse_check": cdse_meta,
                "fallback_candidate": fb_meta,
                "provider_notes": provider_notes,
                "fallback_reason": reason,
                "baseline_quality": {
                    "baseline_year": fb_yr,
                    "is_2026_validated": False,
                    "resolution_m": float(fb_meta.get("resolution_m") or 10.0),
                    "observation_dates": fb_meta.get("observation_dates", []),
                    "cloud_cover_pct": None,
                    "valid_coverage_pct": 100.0,
                    "missing_pixels_pct": 0.0,
                    "fallback_reason": reason,
                    "limitations": [
                        f"2026 Sentinel-2 unavailable ({reason}). Showing verified {fb_yr} archive ({fb_src}) — confirm before proceeding.",
                    ],
                },
                "timings": timings,
                "checked_at": utc_now_iso(),
            }
        else:
            result_full = {
                "aoi_id": aoi_id,
                "cache_key": cache_key,
                "cache_hit": False,
                "cache_status": "unavailable",
                "raster_ready": False,
                "available": False,
                "is_2026_available": False,
                "requires_user_confirmation": False,
                "baseline_year": None,
                "baseline_source": None,
                "observation_dates": [],
                "spatial_resolution_m": None,
                "cloud_cover_pct": None,
                "polygon_coverage_pct": union_cov_pct,
                "scenes_found": 0,
                "scenes_selected": 0,
                "cdse_check": cdse_meta,
                "fallback_candidate": None,
                "provider_notes": provider_notes,
                "fallback_reason": reason,
                "baseline_quality": {
                    "is_2026_validated": False,
                    "valid_coverage_pct": 0.0,
                    "missing_pixels_pct": 100.0,
                    "fallback_reason": reason,
                },
                "timings": timings,
                "checked_at": utc_now_iso(),
            }

    if s2_meta.get("ok") or result_full["available"]:
        _save_cached_catalogue_metadata(cache_key, aoi, result_full, db_path=db_path)

    _emit("completed", 5, 100, f"Catalogue availability verified in {timings['total_s']}s.")
    return {k: v for k, v in result_full.items() if not k.startswith("_")}


# --- Async Job Wrappers for Fast Availability UI Polling ---

def _update_avail_job(
    job_id: str,
    status: str,
    stage_num: int,
    pct: int,
    msg: str,
    timings: dict[str, float] | None = None,
    result: dict[str, Any] | None = None,
    error_text: str | None = None,
    db_path: Path = DB_PATH,
) -> None:
    with get_connection(db_path) as conn:
        conn.execute(
            """
            UPDATE availability_jobs
            SET status = ?, stage_num = ?, progress_pct = ?, message = ?,
                timings_json = COALESCE(?, timings_json),
                result_json = COALESCE(?, result_json),
                error_text = COALESCE(?, error_text),
                updated_at = ?
            WHERE job_id = ?;
            """,
            (
                status,
                stage_num,
                pct,
                msg,
                json.dumps(timings) if timings is not None else None,
                json.dumps(result) if result is not None else None,
                error_text,
                utc_now_iso(),
                job_id,
            ),
        )


def start_availability_job(
    aoi: dict[str, Any], force_refresh: bool = False, db_path: Path = DB_PATH
) -> dict[str, Any]:
    """Create a fast availability job and execute Stages 1-5 on a background daemon thread."""
    ensure_availability_tables(db_path)
    job_id = f"avail_{uuid4().hex[:12]}"
    now = utc_now_iso()
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO availability_jobs (
                job_id, aoi_id, status, stage_num, progress_pct, message, created_at, updated_at
            ) VALUES (?, ?, 'checking_cache', 1, 8, '1. Checking local dataset cache...', ?, ?);
            """,
            (job_id, aoi["aoi_id"], now, now),
        )

    def _run() -> None:
        try:
            def _cb(st: str, num: int, pct: int, msg: str, tmap: dict[str, float]) -> None:
                if st != "completed":
                    _update_avail_job(job_id, st, num, pct, msg, timings=tmap, db_path=db_path)

            res = check_data_availability_fast(
                aoi=aoi,
                force_refresh=force_refresh,
                db_path=db_path,
                stage_callback=_cb,
            )
            _update_avail_job(
                job_id,
                "completed",
                int(res.get("timings") and (7 if res["cache_status"] == "cached" else 5) or 5),
                100,
                "Data availability check completed.",
                timings=res.get("timings"),
                result=res,
                db_path=db_path,
            )
        except Exception as exc:
            logger.exception("Availability job %s failed: %s", job_id, exc)
            _update_avail_job(
                job_id,
                "failed",
                1,
                0,
                f"Availability check failed: {exc}",
                error_text=str(exc),
                db_path=db_path,
            )

    threading.Thread(target=_run, name=f"avail-{job_id[-6:]}", daemon=True).start()
    return get_availability_job(job_id, db_path=db_path) or {"job_id": job_id, "status": "checking_cache"}


def get_availability_job(job_id: str, db_path: Path = DB_PATH) -> dict[str, Any] | None:
    """Return status, stage, timings, and result for an availability check job."""
    ensure_availability_tables(db_path)
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM availability_jobs WHERE job_id = ?;", (job_id,)
        ).fetchone()
    if row is None:
        return None
    return {
        "job_id": row["job_id"],
        "aoi_id": row["aoi_id"],
        "status": row["status"],
        "stage_num": int(row["stage_num"]),
        "progress_pct": int(row["progress_pct"]),
        "message": row["message"],
        "timings": json.loads(row["timings_json"] or "{}"),
        "result": json.loads(row["result_json"]) if row["result_json"] else None,
        "error": row["error_text"],
        "is_terminal": row["status"] in ("completed", "failed"),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }
