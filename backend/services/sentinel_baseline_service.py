"""Global observation-aware baseline (Sentinel-2 multi-seasonal composite v2.0 + pre-classified fallbacks)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any
import warnings

import certifi
import geopandas as gpd
import numpy as np
import rasterio
import requests
from pyproj import Transformer
from rasterio.features import rasterize
from rasterio.warp import Resampling, reproject
from rasterio.windows import from_bounds
from shapely.geometry import shape
from shapely.ops import transform as shapely_transform

from config import MAX_IO_WORKERS, S2_MAX_SEASONAL_SCENES
from db import DATA_DIR, DB_PATH, get_dataset, upsert_dataset

CLASSIFIER_VERSION = "2.0"

EARTH_SEARCH_URL = "https://earth-search.aws.element84.com/v1/search"
PC_STAC_URL = "https://planetarycomputer.microsoft.com/api/stac/v1/search"
PC_SAS_TOKEN_URL = "https://planetarycomputer.microsoft.com/api/sas/v1/token"
CDSE_STAC_SEARCH_URL = "https://catalogue.dataspace.copernicus.eu/stac/search"

# Impact Observatory / Esri 10m Annual LULC (io-lulc-annual-v02) -> canonical WorldCover codes.
# Note: IO class 11 ("Rangeland") combines Shrubland and Grassland; preserved initially as 30
# and disambiguated cleanly using ESA WorldCover 2021 (20 vs 30) and multi-seasonal NDVI.
IO_LULC_TO_WORLDCOVER: dict[int, int] = {
    0: 0,
    1: 80,   # Water
    2: 10,   # Trees -> Tree cover / Forest
    4: 90,   # Flooded vegetation -> Wetland
    5: 40,   # Crops -> Cropland / Agriculture
    7: 50,   # Built area -> Built-up
    8: 60,   # Bare ground -> Bare / sparse
    9: 70,   # Snow / ice
    10: 0,   # Clouds -> NoData
    11: 30,  # Rangeland -> Grassland / Shrubland
}

# Sentinel-2 SCL classes treated as invalid / cloud / shadow / saturated
S2_SCL_INVALID = {0, 1, 2, 3, 8, 9, 10}


def _aoi_polygon_utm_mask(
    aoi: dict[str, Any], width: int, height: int, utm_transform: rasterio.Affine
) -> np.ndarray:
    """Rasterize the exact confirmed AOI polygon on its 10m UTM grid."""
    dst_crs = f"EPSG:{aoi['utm_epsg']}"
    aoi_geom_wgs84 = shape(aoi["geojson"]["features"][0]["geometry"])
    to_utm = Transformer.from_crs("EPSG:4326", dst_crs, always_xy=True).transform
    aoi_poly_utm = shapely_transform(to_utm, aoi_geom_wgs84)
    mask = (
        rasterize(
            [(aoi_poly_utm, 1)],
            out_shape=(height, width),
            transform=utm_transform,
            fill=0,
            dtype=np.uint8,
            all_touched=False,
        )
        == 1
    )
    if not np.any(mask):
        mask = (
            rasterize(
                [(aoi_poly_utm, 1)],
                out_shape=(height, width),
                transform=utm_transform,
                fill=0,
                dtype=np.uint8,
                all_touched=True,
            )
            == 1
        )
    return mask


def _gdal_env() -> dict[str, str]:
    return {
        "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
        "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif,.tiff",
        "GDAL_HTTP_TIMEOUT": "40",
        "GDAL_HTTP_MAX_RETRY": "3",
        "GDAL_HTTP_RETRY_DELAY": "1",
        "AWS_NO_SIGN_REQUEST": "YES",
        "CURL_CA_BUNDLE": certifi.where(),
    }


def check_cdse_lcm_2026_availability(bbox_wgs84: list[float]) -> dict[str, Any]:
    """Probe Copernicus Data Space STAC for CLMS Global Land Cover 10m in 2026."""
    try:
        resp = requests.post(
            CDSE_STAC_SEARCH_URL,
            json={
                "collections": ["clms_lcm_global_10m_yearly_v1_cog"],
                "bbox": bbox_wgs84,
                "datetime": "2026-01-01T00:00:00Z/2026-12-31T23:59:59Z",
                "limit": 3,
            },
            timeout=10,
        )
        if resp.status_code == 200:
            feats = resp.json().get("features", [])
            if feats:
                return {
                    "available": True,
                    "requires_credentials": True,
                    "note": "CDSE CLMS LCM10 2026 items cataloged but direct COG download requires CDSE credentials.",
                }
            return {
                "available": False,
                "requires_credentials": True,
                "note": "No 2026 annual items published in Copernicus CLMS LCM10 (clms_lcm_global_10m_yearly_v1_cog; latest tile cataloged is 2020 and requires CDSE credentials).",
            }
    except Exception:
        pass
    return {"available": False, "requires_credentials": True, "note": "CDSE LCM10 unavailable for 2026."}


def fetch_io_lulc(
    aoi: dict[str, Any],
    year: int = 2023,
    force_refresh: bool = False,
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    """Fetch 10m annual LULC (2017-2023) from Planetary Computer io-lulc-annual-v02 (anonymous SAS)."""
    if not (2017 <= year <= 2023):
        raise ValueError("Impact Observatory LULC v02 covers years 2017 through 2023.")

    aoi_id = aoi["aoi_id"]
    dataset_key = f"io_lulc_{year}"
    if not force_refresh:
        cached = get_dataset(aoi_id, dataset_key, db_path=db_path)
        if cached and cached.get("status") == "ready" and Path(cached["file_path"]).is_file():
            return {
                "dataset_type": dataset_key,
                "status": "ready",
                "cache_hit": True,
                "file_path": cached["file_path"],
                "source_url": cached["source_url"],
                "metadata": cached["metadata"],
            }

    search_resp = requests.post(
        PC_STAC_URL,
        json={
            "collections": ["io-lulc-annual-v02"],
            "bbox": aoi["bbox_wgs84"],
            "datetime": f"{year}-01-01T00:00:00Z/{year}-12-31T23:59:59Z",
            "limit": 10,
        },
        timeout=20,
    )
    search_resp.raise_for_status()
    features = search_resp.json().get("features", [])
    if not features:
        raise RuntimeError(f"No io-lulc-annual-v02 tiles found for year {year} over selected area.")

    tok_resp = requests.get(f"{PC_SAS_TOKEN_URL}/io-lulc-annual-v02", timeout=15)
    tok_resp.raise_for_status()
    sas_token = tok_resp.json().get("token", "")

    uminx, uminy, umaxx, umaxy = aoi["utm_bounds"]
    width = max(10, int(round((umaxx - uminx) / 10.0)))
    height = max(10, int(round((umaxy - uminy) / 10.0)))
    utm_transform = rasterio.transform.from_bounds(uminx, uminy, umaxx, umaxy, width, height)
    dst_crs = f"EPSG:{aoi['utm_epsg']}"
    inside_poly = _aoi_polygon_utm_mask(aoi, width, height, utm_transform)

    combined = np.zeros((height, width), dtype=np.uint8)
    used_urls: list[str] = []
    lut = np.zeros(256, dtype=np.uint8)
    for k, v in IO_LULC_TO_WORLDCOVER.items():
        lut[k] = v

    with rasterio.Env(**_gdal_env()):
        for feat in features:
            href = (feat.get("assets") or {}).get("data", {}).get("href")
            if not href:
                continue
            sep = "&" if "?" in href else "?"
            signed = f"{href}{sep}{sas_token}" if sas_token else href
            tmp = np.zeros((height, width), dtype=np.uint8)
            try:
                with rasterio.open(f"/vsicurl/{signed}") as src:
                    reproject(
                        source=rasterio.band(src, 1),
                        destination=tmp,
                        src_transform=src.transform,
                        src_crs=src.crs,
                        dst_transform=utm_transform,
                        dst_crs=dst_crs,
                        src_nodata=0,
                        dst_nodata=0,
                        resampling=Resampling.nearest,
                    )
                mapped = lut[tmp]
                fill_mask = (combined == 0) & (mapped > 0)
                combined[fill_mask] = mapped[fill_mask]
                used_urls.append(href)
            except Exception:
                continue

    combined = np.where(inside_poly, combined, 0).astype(np.uint8)
    inside_px = int(np.count_nonzero(inside_poly))
    valid_px = int(np.count_nonzero((combined > 0) & inside_poly))
    if valid_px == 0:
        raise RuntimeError(f"Selected polygon contains only NoData in IO 10m LULC {year}.")

    out_path = DATA_DIR / "landcover" / f"{aoi_id}_io_lulc_{year}_utm.tif"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(
        out_path,
        "w",
        driver="GTiff",
        height=height,
        width=width,
        count=1,
        dtype="uint8",
        crs=dst_crs,
        transform=utm_transform,
        compress="LZW",
        nodata=0,
    ) as dst:
        dst.write(combined, 1)

    valid_cov_pct = round((valid_px / max(1, inside_px)) * 100.0, 2)
    meta = {
        "year": year,
        "dataset_name": f"Impact Observatory / Esri 10m Annual LULC ({year})",
        "resolution_m": 10.0,
        "crs": dst_crs,
        "observation_dates": [f"{year}-01-01 to {year}-12-31"],
        "valid_pixels": valid_px,
        "valid_coverage_pct": valid_cov_pct,
        "missing_pixels_pct": round(100.0 - valid_cov_pct, 2),
        "cloud_cover_pct": None,
        "mean_confidence": None,
    }
    upsert_dataset(
        aoi_id, dataset_key, str(out_path), "ready", meta, ", ".join(used_urls), db_path=db_path
    )
    return {
        "dataset_type": dataset_key,
        "status": "ready",
        "cache_hit": False,
        "file_path": str(out_path),
        "source_url": ", ".join(used_urls),
        "metadata": meta,
    }


def _reproject_s2_aoi_band(
    url: str,
    aoi_bbox_wgs84: list[float],
    dst_shape: tuple[int, int],
    dst_transform: rasterio.Affine,
    dst_crs: str,
    resampling: Resampling,
    apply_scale: bool = False,
) -> np.ndarray | None:
    """Stream clipped window of a Sentinel-2 COG band onto the 10m AOI UTM grid.

    Uses authoritative GDAL scale/offset headers uniformly across bands and NEVER applies
    asymmetric per-band percentile offset heuristics (which corrupt NIR/SWIR vs Red ratios).
    """
    min_lon, min_lat, max_lon, max_lat = aoi_bbox_wgs84
    pad = 0.015
    q_wgs = (min_lon - pad, min_lat - pad, max_lon + pad, max_lat + pad)
    for _attempt in range(2):
        try:
            with rasterio.Env(**_gdal_env()):
                with rasterio.open(f"/vsicurl/{url}") as src:
                    to_src = Transformer.from_crs("EPSG:4326", src.crs, always_xy=True).transform
                    sx0, sy0 = to_src(q_wgs[0], q_wgs[1])
                    sx1, sy1 = to_src(q_wgs[2], q_wgs[3])
                    sx_min, sx_max = min(sx0, sx1), max(sx0, sx1)
                    sy_min, sy_max = min(sy0, sy1), max(sy0, sy1)

                    ib_left = max(sx_min, src.bounds.left)
                    ib_bottom = max(sy_min, src.bounds.bottom)
                    ib_right = min(sx_max, src.bounds.right)
                    ib_top = min(sy_max, src.bounds.top)
                    if ib_left >= ib_right or ib_bottom >= ib_top:
                        return None

                    win = from_bounds(ib_left, ib_bottom, ib_right, ib_top, src.transform).round_offsets().round_lengths()
                    if win.width <= 0 or win.height <= 0:
                        return None

                    raw = src.read(1, window=win)
                    win_transform = src.window_transform(win)

                    if apply_scale:
                        arr_f = raw.astype(np.float32)
                        arr_f[raw == 0] = np.nan
                        if not np.any(np.isfinite(arr_f)):
                            return None
                        band_scale = float(src.scales[0]) if src.scales and src.scales[0] else 1.0
                        band_offset = float(src.offsets[0]) if src.offsets and src.offsets[0] else 0.0
                        if band_scale != 1.0:
                            arr_f = np.clip((arr_f * band_scale) + band_offset, 0.0, 1.0)
                        else:
                            # Element84 Sentinel-2 L2A COGs store 0-based surface reflectance * 10000 in uint16
                            if band_offset != 0.0:
                                arr_f = arr_f + (band_offset * 10000.0)
                            arr_f = np.clip(arr_f / 10000.0, 0.0, 1.0)

                        dst = np.full(dst_shape, np.nan, dtype=np.float32)
                        reproject(
                            source=arr_f,
                            destination=dst,
                            src_transform=win_transform,
                            src_crs=src.crs,
                            dst_transform=dst_transform,
                            dst_crs=dst_crs,
                            src_nodata=np.nan,
                            dst_nodata=np.nan,
                            resampling=resampling,
                        )
                        return dst

                    dst_u = np.zeros(dst_shape, dtype=np.uint8)
                    reproject(
                        source=raw.astype(np.uint8),
                        destination=dst_u,
                        src_transform=win_transform,
                        src_crs=src.crs,
                        dst_transform=dst_transform,
                        dst_crs=dst_crs,
                        src_nodata=0,
                        dst_nodata=0,
                        resampling=resampling,
                    )
                    return dst_u
        except Exception:
            if _attempt == 0:
                import time as _t
                _t.sleep(0.5)
                continue
            return None
    return None


def _rasterize_osm_hint(
    aoi_id: str,
    layer: str,
    utm_epsg: int,
    shape_hw: tuple[int, int],
    utm_transform: rasterio.Affine,
    db_path: Path,
) -> np.ndarray:
    """Rasterize cached OSM vector layer onto 10m UTM grid if available."""
    out = np.zeros(shape_hw, dtype=bool)
    rec = get_dataset(aoi_id, layer, db_path=db_path)
    if not rec or rec.get("status") != "ready":
        return out
    p = Path(rec["file_path"])
    if not p.is_file():
        return out
    try:
        gdf = gpd.read_file(p)
        if gdf.empty:
            return out
        gdf_utm = gdf.to_crs(epsg=utm_epsg)
        shapes_list = [(g, 1) for g in gdf_utm.geometry if g is not None and not g.is_empty]
        if not shapes_list:
            return out
        return (
            rasterize(
                shapes=shapes_list,
                out_shape=shape_hw,
                transform=utm_transform,
                fill=0,
                dtype=np.uint8,
                all_touched=True,
            )
            == 1
        )
    except Exception:
        return out


def _select_seasonal_s2_scenes(feats: list[dict[str, Any]], max_scenes: int = 6) -> list[dict[str, Any]]:
    """Select cleanest distinct-month Sentinel-2 scenes balanced across all 2026 seasons."""
    valid_feats: list[dict[str, Any]] = []
    for f in feats:
        assets = f.get("assets") or {}
        if all(k in assets for k in ("blue", "green", "red", "nir", "swir16", "scl")):
            valid_feats.append(f)

    # Pick lowest-cloud scene per calendar month first
    best_by_month: dict[str, dict[str, Any]] = {}
    for f in valid_feats:
        dt_str = str((f.get("properties") or {}).get("datetime", ""))[:10]
        month_key = dt_str[:7] if len(dt_str) >= 7 else "unknown"
        cc = float((f.get("properties") or {}).get("eo:cloud_cover", 100.0))
        prev = best_by_month.get(month_key)
        if prev is None or cc < float((prev.get("properties") or {}).get("eo:cloud_cover", 100.0)):
            best_by_month[month_key] = f

    # Bucket into meteorological quarters so growing peak + dry baseline are both represented
    quarters: dict[int, list[dict[str, Any]]] = {1: [], 2: [], 3: [], 4: []}
    for mk, f in best_by_month.items():
        try:
            m_num = int(mk.split("-")[1])
            q = (m_num - 1) // 3 + 1
        except Exception:
            q = 4
        quarters[q].append(f)

    for q in quarters:
        quarters[q].sort(key=lambda x: float((x.get("properties") or {}).get("eo:cloud_cover", 100.0)))

    chosen: list[dict[str, Any]] = []
    chosen_ids: set[str] = set()
    round_idx = 0
    while len(chosen) < max_scenes and round_idx < 4:
        added = False
        # Order quarters to ensure warm/growing seasons (Q3, Q2) & transition (Q4, Q1) sample fairly
        for q in (3, 1, 2, 4):
            q_list = quarters[q]
            if round_idx < len(q_list):
                item = q_list[round_idx]
                item_id = item.get("id") or str((item.get("properties") or {}).get("datetime"))
                if item_id not in chosen_ids:
                    chosen.append(item)
                    chosen_ids.add(item_id)
                    added = True
                    if len(chosen) >= max_scenes:
                        break
        if not added:
            break
        round_idx += 1

    chosen.sort(key=lambda x: str((x.get("properties") or {}).get("datetime", "")))
    return chosen


def _load_reference_prior_utm(
    aoi: dict[str, Any],
    loader_fn: Any,
    width: int,
    height: int,
    utm_transform: rasterio.Affine,
    dst_crs: str,
    inside_poly: np.ndarray,
    db_path: Path,
) -> np.ndarray:
    """Safely reproject a cached or fetched reference land-cover raster onto exact UTM shape."""
    grid = np.zeros((height, width), dtype=np.uint8)
    try:
        rec = loader_fn(aoi, force_refresh=False, db_path=db_path)
        with rasterio.open(rec["file_path"]) as src:
            if src.shape == (height, width) and str(src.crs) == dst_crs:
                grid = src.read(1)
            else:
                reproject(
                    source=rasterio.band(src, 1),
                    destination=grid,
                    src_transform=src.transform,
                    src_crs=src.crs,
                    dst_transform=utm_transform,
                    dst_crs=dst_crs,
                    src_nodata=0,
                    dst_nodata=0,
                    resampling=Resampling.nearest,
                )
        return np.where(inside_poly, grid, 0).astype(np.uint8)
    except Exception:
        return grid


def fetch_sentinel2_2026_composite(
    aoi: dict[str, Any],
    force_refresh: bool = False,
    db_path: Path = DB_PATH,
    pre_osm_wait: Any | None = None,
) -> dict[str, Any]:
    """Build multi-seasonal 2026 Sentinel-2 L2A composite (v2.0) distinguishing Forest, Shrubland, Grassland, Crops, Built-up, Water & Bare."""
    aoi_id = aoi["aoi_id"]
    dataset_key = "s2_2026_composite"
    if not force_refresh:
        cached = get_dataset(aoi_id, dataset_key, db_path=db_path)
        if (
            cached
            and Path(cached["file_path"]).is_file()
            and (cached.get("metadata") or {}).get("classifier_version") == CLASSIFIER_VERSION
        ):
            return {
                "dataset_type": dataset_key,
                "status": cached["status"],
                "cache_hit": True,
                "file_path": cached["file_path"],
                "source_url": cached["source_url"],
                "metadata": cached["metadata"],
            }

    cached_scenes = None
    cdse_status = None
    if not force_refresh:
        try:
            from services.availability_service import (
                get_cached_cdse_status_for_aoi,
                get_cached_s2_scenes_for_aoi,
            )

            cached_scenes = get_cached_s2_scenes_for_aoi(aoi, db_path=db_path)
            cdse_status = get_cached_cdse_status_for_aoi(aoi, db_path=db_path)
        except Exception:
            cached_scenes = None
            cdse_status = None

    if cached_scenes is not None:
        if cdse_status is None:
            cdse_status = check_cdse_lcm_2026_availability(aoi["bbox_wgs84"])
        chosen = cached_scenes
    else:
        from concurrent.futures import ThreadPoolExecutor as _CatPool

        aoi_geom_geojson = aoi["geojson"]["features"][0]["geometry"]
        stac_err: Exception | None = None
        feats = []
        with _CatPool(max_workers=2, thread_name_prefix="s2-stac") as cpool:
            cdse_fut = cpool.submit(check_cdse_lcm_2026_availability, aoi["bbox_wgs84"]) if cdse_status is None else None
            s2_fut = cpool.submit(
                requests.post,
                EARTH_SEARCH_URL,
                json={
                    "collections": ["sentinel-2-l2a"],
                    "intersects": aoi_geom_geojson,
                    "datetime": "2026-01-01T00:00:00Z/2026-12-31T23:59:59Z",
                    "limit": 60,
                    "query": {"eo:cloud_cover": {"lt": 40}},
                },
                timeout=(4.5, 12.0),
            )
            try:
                resp = s2_fut.result()
                resp.raise_for_status()
                feats = resp.json().get("features", [])
            except Exception as exc:
                stac_err = exc
            if cdse_fut is not None:
                try:
                    cdse_status = cdse_fut.result()
                except Exception:
                    cdse_status = {"provider": "CDSE CLMS LCM10", "available_2026": False}

        if stac_err is not None:
            meta = {
                "year": 2026,
                "classifier_version": CLASSIFIER_VERSION,
                "reliable": False,
                "scenes_count": 0,
                "observation_dates": [],
                "cloud_cover_pct": None,
                "valid_coverage_pct": 0.0,
                "missing_pixels_pct": 100.0,
                "spatial_coverage_pct": 0.0,
                "mean_confidence": 0.0,
                "low_confidence_pct": 100.0,
                "reason": f"Sentinel-2 2026 STAC query failed ({stac_err}).",
                "cdse_check": cdse_status,
            }
            return {"dataset_type": dataset_key, "status": "unavailable", "cache_hit": False, "file_path": "", "source_url": None, "metadata": meta}

        chosen = _select_seasonal_s2_scenes(feats, max_scenes=S2_MAX_SEASONAL_SCENES)
    if not chosen:
        meta = {
            "year": 2026,
            "classifier_version": CLASSIFIER_VERSION,
            "reliable": False,
            "scenes_count": 0,
            "observation_dates": [],
            "cloud_cover_pct": None,
            "valid_coverage_pct": 0.0,
            "missing_pixels_pct": 100.0,
            "spatial_coverage_pct": 0.0,
            "mean_confidence": 0.0,
            "low_confidence_pct": 100.0,
            "reason": "No Sentinel-2 L2A scenes with <40% cloud cover and full spectral bands were found in 2026.",
            "cdse_check": cdse_status,
        }
        return {"dataset_type": dataset_key, "status": "unavailable", "cache_hit": False, "file_path": "", "source_url": None, "metadata": meta}

    uminx, uminy, umaxx, umaxy = aoi["utm_bounds"]
    width = max(10, int(round((umaxx - uminx) / 10.0)))
    height = max(10, int(round((umaxy - uminy) / 10.0)))
    utm_transform = rasterio.transform.from_bounds(uminx, uminy, umaxx, umaxy, width, height)
    dst_crs = f"EPSG:{aoi['utm_epsg']}"
    inside_poly = _aoi_polygon_utm_mask(aoi, width, height, utm_transform)
    inside_px = int(np.count_nonzero(inside_poly))

    stack_b: list[np.ndarray] = []
    stack_g: list[np.ndarray] = []
    stack_r: list[np.ndarray] = []
    stack_nir: list[np.ndarray] = []
    stack_swir: list[np.ndarray] = []
    stack_ndvi: list[np.ndarray] = []

    water_votes = np.zeros((height, width), dtype=np.uint8)
    snow_votes = np.zeros((height, width), dtype=np.uint8)
    veg_votes = np.zeros((height, width), dtype=np.uint8)
    clear_votes = np.zeros((height, width), dtype=np.uint8)

    obs_dates: list[str] = []
    scene_clouds: list[float] = []
    scene_urls: list[str] = []
    eps = 1e-6

    # Parallelize all Sentinel-2 COG band windows AND prior raster downloads concurrently.
    from services.data_fetcher import fetch_worldcover

    band_specs = (
        ("blue", Resampling.bilinear, True),
        ("green", Resampling.bilinear, True),
        ("red", Resampling.bilinear, True),
        ("nir", Resampling.bilinear, True),
        ("swir16", Resampling.bilinear, True),
        ("scl", Resampling.nearest, False),
    )
    scene_bands: dict[int, dict[str, np.ndarray | None]] = {idx: {} for idx in range(len(chosen))}

    with ThreadPoolExecutor(max_workers=MAX_IO_WORKERS, thread_name_prefix="s2-io") as pool:
        prior_io_fut = pool.submit(
            _load_reference_prior_utm,
            aoi,
            lambda a, **kw: fetch_io_lulc(a, year=2023, **kw),
            width,
            height,
            utm_transform,
            dst_crs,
            inside_poly,
            db_path,
        )
        prior_wc_fut = pool.submit(
            _load_reference_prior_utm,
            aoi,
            fetch_worldcover,
            width,
            height,
            utm_transform,
            dst_crs,
            inside_poly,
            db_path,
        )

        band_futs: dict[Any, tuple[int, str]] = {}
        for idx, item in enumerate(chosen):
            assets = item["assets"]
            for b_key, resamp, do_scale in band_specs:
                fut = pool.submit(
                    _reproject_s2_aoi_band,
                    assets[b_key]["href"],
                    aoi["bbox_wgs84"],
                    (height, width),
                    utm_transform,
                    dst_crs,
                    resamp,
                    do_scale,
                )
                band_futs[fut] = (idx, b_key)

        for fut in as_completed(band_futs):
            idx, b_key = band_futs[fut]
            try:
                scene_bands[idx][b_key] = fut.result()
            except Exception:
                scene_bands[idx][b_key] = None

        prior_io = prior_io_fut.result()
        prior_wc = prior_wc_fut.result()

    for idx, item in enumerate(chosen):
        bands = scene_bands[idx]
        b = bands.get("blue")
        g = bands.get("green")
        r = bands.get("red")
        nir = bands.get("nir")
        swir = bands.get("swir16")
        scl = bands.get("scl")
        if any(x is None for x in (b, g, r, nir, swir, scl)):
            continue

        invalid = np.isin(scl, list(S2_SCL_INVALID)) | np.isnan(r) | np.isnan(nir) | (~inside_poly)
        valid = ~invalid
        if np.count_nonzero(valid & inside_poly) == 0:
            continue

        ndvi_scene = np.where(valid, (nir - r) / (nir + r + eps), np.nan)
        stack_b.append(np.where(valid, b, np.nan))
        stack_g.append(np.where(valid, g, np.nan))
        stack_r.append(np.where(valid, r, np.nan))
        stack_nir.append(np.where(valid, nir, np.nan))
        stack_swir.append(np.where(valid, swir, np.nan))
        stack_ndvi.append(ndvi_scene)

        clear_votes += valid.astype(np.uint8)
        water_votes += (valid & (scl == 6)).astype(np.uint8)
        snow_votes += (valid & (scl == 11)).astype(np.uint8)
        veg_votes += (valid & (scl == 4)).astype(np.uint8)

        dt_val = str((item.get("properties") or {}).get("datetime", ""))[:10]
        if dt_val:
            obs_dates.append(dt_val)
        scene_clouds.append(float((item.get("properties") or {}).get("eo:cloud_cover", 0.0)))
        scene_urls.append(item["assets"]["red"]["href"])

    if not stack_r:
        meta = {
            "year": 2026,
            "classifier_version": CLASSIFIER_VERSION,
            "reliable": False,
            "scenes_count": 0,
            "observation_dates": [],
            "cloud_cover_pct": None,
            "valid_coverage_pct": 0.0,
            "missing_pixels_pct": 100.0,
            "spatial_coverage_pct": 0.0,
            "mean_confidence": 0.0,
            "low_confidence_pct": 100.0,
            "reason": "Downloaded 2026 Sentinel-2 tiles had zero cloud-free pixels overlapping this polygon.",
            "cdse_check": cdse_status,
        }
        return {"dataset_type": dataset_key, "status": "unavailable", "cache_hit": False, "file_path": "", "source_url": None, "metadata": meta}

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        med_b = np.nanmedian(np.stack(stack_b, axis=0), axis=0)
        med_g = np.nanmedian(np.stack(stack_g, axis=0), axis=0)
        med_r = np.nanmedian(np.stack(stack_r, axis=0), axis=0)
        med_nir = np.nanmedian(np.stack(stack_nir, axis=0), axis=0)
        med_swir = np.nanmedian(np.stack(stack_swir, axis=0), axis=0)

        ndvi_stack = np.stack(stack_ndvi, axis=0)
        ndvi_med = np.nanmedian(ndvi_stack, axis=0)
        ndvi_max = np.nanpercentile(ndvi_stack, 85, axis=0) if len(stack_ndvi) > 1 else ndvi_med
        ndvi_min = np.nanpercentile(ndvi_stack, 15, axis=0) if len(stack_ndvi) > 1 else ndvi_med
        ndvi_amp = np.clip(ndvi_max - ndvi_min, 0.0, 2.0)

    has_obs = (clear_votes > 0) & inside_poly & np.isfinite(med_r) & np.isfinite(med_nir)
    valid_px = int(np.count_nonzero(has_obs))
    valid_cov_pct = round((valid_px / max(1, inside_px)) * 100.0, 2)
    missing_pct = round(max(0.0, 100.0 - valid_cov_pct), 2)

    ndwi_med = (med_g - med_nir) / (med_g + med_nir + eps)
    mndwi_med = (med_g - med_swir) / (med_g + med_swir + eps)
    ndbi_med = (med_swir - med_nir) / (med_swir + med_nir + eps)
    savi_med = 1.5 * (med_nir - med_r) / (med_nir + med_r + 0.5)
    bsi_med = ((med_swir + med_r) - (med_nir + med_b)) / ((med_swir + med_r) + (med_nir + med_b) + eps)
    ibi_med = (ndbi_med - ((savi_med + mndwi_med) / 2.0)) / (np.abs(ndbi_med) + np.abs((savi_med + mndwi_med) / 2.0) + 0.1)

    if pre_osm_wait is not None:
        pre_osm_wait()

    osm_water = _rasterize_osm_hint(aoi_id, "water", aoi["utm_epsg"], (height, width), utm_transform, db_path)
    osm_bldg = _rasterize_osm_hint(aoi_id, "buildings", aoi["utm_epsg"], (height, width), utm_transform, db_path)
    osm_roads = _rasterize_osm_hint(aoi_id, "roads", aoi["utm_epsg"], (height, width), utm_transform, db_path)

    lc_2026 = np.zeros((height, width), dtype=np.uint8)

    is_water = has_obs & (
        (water_votes > (clear_votes * 0.5))
        | (mndwi_med > 0.12)
        | ((ndwi_med > 0.12) & (ndvi_max < 0.18))
        | (osm_water & (ndvi_max < 0.28))
    )
    is_snow = has_obs & ~is_water & (snow_votes > (clear_votes * 0.5))

    # Strict impervious surface criteria (never classifies dry deciduous scrub or fallow vegetation as Built-up)
    is_built = has_obs & ~is_water & ~is_snow & (
        (osm_bldg & (ndvi_med < 0.44))
        | (osm_roads & (ndvi_med < 0.34))
        | (((prior_wc == 50) | (prior_io == 50)) & (ndvi_max < 0.44) & (ndvi_med < 0.34))
        | (
            (ndvi_max < 0.26)
            & (ndvi_med < 0.18)
            & (ndbi_med > 0.04)
            & (ibi_med > 0.02)
            & (bsi_med < 0.14)
            & (med_b > 0.075)
            & (~np.isin(prior_wc, (10, 20, 30, 40)))
        )
    )

    is_forest = has_obs & ~is_water & ~is_snow & ~is_built & (
        ((ndvi_max >= 0.46) & ((prior_wc == 10) | (prior_io == 10)))
        | ((ndvi_med >= 0.42) & (ndvi_max >= 0.50) & (veg_votes >= 0.45 * clear_votes) & ~np.isin(prior_wc, (20, 40)))
    )

    is_crop = has_obs & ~is_water & ~is_snow & ~is_built & ~is_forest & (
        ((prior_wc == 40) & (ndvi_max >= 0.22))
        | ((prior_io == 40) & (ndvi_max >= 0.22) & (prior_wc != 20))
        | ((ndvi_amp >= 0.26) & (ndvi_max >= 0.46) & ~np.isin(prior_wc, (10, 20, 30)))
    )

    is_shrub = has_obs & ~is_water & ~is_snow & ~is_built & ~is_forest & ~is_crop & (
        ((prior_wc == 20) & (ndvi_max >= 0.20))
        | ((ndvi_max >= 0.34) & (ndvi_med < 0.42) & (prior_wc != 30))
    )

    is_grass = has_obs & ~is_water & ~is_snow & ~is_built & ~is_forest & ~is_crop & ~is_shrub & (
        ((prior_wc == 30) & (ndvi_max >= 0.16))
        | ((prior_io == 30) & (ndvi_max >= 0.16))
        | ((ndvi_max >= 0.22) & (veg_votes > 0))
    )

    is_bare = has_obs & ~is_water & ~is_snow & ~is_built & ~is_forest & ~is_crop & ~is_shrub & ~is_grass

    lc_2026[is_bare] = 60
    lc_2026[is_grass] = 30
    lc_2026[is_shrub] = 20
    lc_2026[is_crop] = 40
    lc_2026[is_forest] = 10
    lc_2026[is_built] = 50
    lc_2026[is_snow] = 70
    lc_2026[is_water] = 80
    lc_2026[~inside_poly] = 0

    # Honest multi-evidence classification confidence (0.30..0.95)
    prior_match = (
        (lc_2026 == prior_wc)
        | (lc_2026 == prior_io)
        | (np.isin(lc_2026, (20, 30)) & (prior_io == 30))
        | (is_built & (osm_bldg | osm_roads))
    )
    spectral_margin = np.minimum(0.18, np.abs(ndvi_max - 0.26) * 0.45)
    season_bonus = np.clip((clear_votes.astype(np.float32) - 1.0) * 0.06, 0.0, 0.18)
    agreement_adj = np.where(prior_match, 0.16, -0.14)
    conf = np.zeros((height, width), dtype=np.float32)
    conf[has_obs] = np.clip(
        0.54 + spectral_margin[has_obs] + season_bonus[has_obs] + agreement_adj[has_obs],
        0.30,
        0.95,
    )
    mean_conf = round(float(np.mean(conf[has_obs])), 3) if valid_px > 0 else 0.0
    low_conf_px = int(np.count_nonzero(has_obs & (conf < 0.55)))
    low_conf_pct = round((low_conf_px / max(1, valid_px)) * 100.0, 2)

    out_path = DATA_DIR / "landcover" / f"{aoi_id}_s2_2026_utm.tif"
    conf_path = DATA_DIR / "landcover" / f"{aoi_id}_s2_2026_conf_utm.tif"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    use_tiled = width >= 256 and height >= 256
    tile_kw = {"tiled": True, "blockxsize": 256, "blockysize": 256} if use_tiled else {}
    with rasterio.open(
        out_path, "w", driver="GTiff", height=height, width=width, count=1, dtype="uint8", crs=dst_crs, transform=utm_transform, compress="LZW", nodata=0, **tile_kw
    ) as dst:
        dst.write(lc_2026, 1)
    with rasterio.open(
        conf_path, "w", driver="GTiff", height=height, width=width, count=1, dtype="float32", crs=dst_crs, transform=utm_transform, compress="LZW", nodata=0.0, **tile_kw
    ) as dst:
        dst.write(conf, 1)

    unique_dates = sorted(set(obs_dates))
    distinct_months = sorted({d[:7] for d in unique_dates if len(d) >= 7})
    reliable = len(unique_dates) >= 1 and valid_cov_pct >= 65.0 and mean_conf >= 0.45
    mean_cloud = round(float(np.mean(scene_clouds)), 2) if scene_clouds else 0.0

    limitations_note: list[str] = []
    if len(distinct_months) < 2:
        limitations_note.append("Only one clear observation month was available in 2026; seasonal phenology could not be verified across seasons.")
    if low_conf_pct >= 15.0:
        limitations_note.append(f"{low_conf_pct}% of classified pixels show moderate/low spectral or multi-source agreement confidence (<55%).")

    meta = {
        "year": 2026,
        "classifier_version": CLASSIFIER_VERSION,
        "calibration_mode": "S2_COG_DirectScale_0_10000",
        "dataset_name": "Sentinel-2 L2A 2026 Multi-Seasonal Composite (10 m)",
        "reliable": reliable,
        "resolution_m": 10.0,
        "crs": dst_crs,
        "scenes_count": len(obs_dates),
        "distinct_months": len(distinct_months),
        "observation_dates": unique_dates,
        "cloud_cover_pct": mean_cloud,
        "valid_pixels": valid_px,
        "valid_coverage_pct": valid_cov_pct,
        "missing_pixels_pct": missing_pct,
        "spatial_coverage_pct": valid_cov_pct,
        "mean_confidence": mean_conf,
        "low_confidence_pct": low_conf_pct,
        "confidence_path": str(conf_path),
        "cdse_check": cdse_status,
        "limitations": limitations_note,
        "reason": None if reliable else (
            f"Only {valid_cov_pct}% clear Sentinel-2 2026 pixel coverage or low confidence ({mean_conf:.2f}); falling back to pre-classified archive."
        ),
    }
    status_str = "ready" if reliable else "low_quality"
    upsert_dataset(aoi_id, dataset_key, str(out_path), status_str, meta, ", ".join(scene_urls), db_path=db_path)
    return {
        "dataset_type": dataset_key,
        "status": status_str,
        "cache_hit": False,
        "file_path": str(out_path),
        "source_url": ", ".join(scene_urls),
        "metadata": meta,
    }


build_sentinel2_2026_composite = fetch_sentinel2_2026_composite
