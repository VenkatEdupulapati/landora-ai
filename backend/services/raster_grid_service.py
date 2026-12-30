"""Compact Web Mercator indexed raster payload generator for interactive client-side Canvas GIS layers."""

from __future__ import annotations

import base64
import gzip
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
from pyproj import Transformer
from rasterio.warp import Resampling, calculate_default_transform, reproject

from db import DATA_DIR, DB_PATH, get_dataset
from services.symbol_service import _load_raster_pair_for_aoi

PIXEL_AREA_KM2 = 0.0001
MAX_CLIENT_RASTER_DIM = 920

CANON_CATS: list[dict[str, str]] = [
    {"key": "built_up", "name": "Built-up / Urban", "color": "#dc2626"},
    {"key": "agriculture", "name": "Agriculture / Cropland", "color": "#eab308"},
    {"key": "forest", "name": "Forest / Tree Cover", "color": "#15803d"},
    {"key": "shrubland", "name": "Shrubland", "color": "#65a30d"},
    {"key": "grassland", "name": "Grassland", "color": "#84cc16"},
    {"key": "water", "name": "Water Bodies", "color": "#0284c7"},
    {"key": "bare", "name": "Bare / Open Land", "color": "#94a3b8"},
]


def _canon_key_for_code(code: int) -> str | None:
    if code == 0:
        return None
    if code in (50, 51, 52, 53):
        return "built_up"
    if code == 40:
        return "agriculture"
    if code in (10, 95):
        return "forest"
    if code == 20:
        return "shrubland"
    if code in (30, 100):
        return "grassland"
    if code in (70, 80, 90):
        return "water"
    return "bare"


def _compute_canon_legend(grid: np.ndarray, inside_poly: np.ndarray) -> tuple[list[dict[str, Any]], float, int]:
    vals = grid[inside_poly]
    total_px = int(vals.size)
    if total_px == 0:
        return [], 0.0, 0
    valid_mask = vals > 0
    valid_px = int(np.count_nonzero(valid_mask))
    missing_pct = round(((total_px - valid_px) / total_px) * 100.0, 2)

    built_px = int(np.count_nonzero(np.isin(vals, (50, 51, 52, 53))))
    agri_px = int(np.count_nonzero(vals == 40))
    forest_px = int(np.count_nonzero(np.isin(vals, (10, 95))))
    shrub_px = int(np.count_nonzero(vals == 20))
    grass_px = int(np.count_nonzero(np.isin(vals, (30, 100))))
    water_px = int(np.count_nonzero(np.isin(vals, (70, 80, 90))))
    bare_px = max(0, valid_px - (built_px + agri_px + forest_px + shrub_px + grass_px + water_px))

    px_map = {
        "built_up": built_px,
        "agriculture": agri_px,
        "forest": forest_px,
        "shrubland": shrub_px,
        "grassland": grass_px,
        "water": water_px,
        "bare": bare_px,
    }
    rows: list[dict[str, Any]] = []
    for meta in CANON_CATS:
        cnt = px_map[meta["key"]]
        rows.append(
            {
                "key": meta["key"],
                "name": meta["name"],
                "color": meta["color"],
                "pixels": cnt,
                "area_km2": round(cnt * PIXEL_AREA_KM2, 4),
                "percent": round((cnt / max(1, valid_px)) * 100.0, 2) if valid_px > 0 else 0.0,
            }
        )
    return rows, missing_pct, valid_px


def build_interactive_raster_payload(
    aoi: dict[str, Any],
    year: int | None = None,
    profile_key: str = "moderate",
    scenario_key: str | None = None,
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    """Reproject clipped baseline/future 10m UTM grids into gzip-compressed EPSG:3857 bytes."""
    baseline_grid, sim_grid, inside_poly, utm_transform, meta = _load_raster_pair_for_aoi(
        aoi=aoi,
        year=year,
        profile_key=profile_key,
        scenario_key=scenario_key,
        db_path=db_path,
    )
    h, w = baseline_grid.shape
    src_crs = f"EPSG:{aoi['utm_epsg']}"
    dst_crs = "EPSG:3857"

    bounds_utm = rasterio.transform.array_bounds(h, w, utm_transform)
    dst_transform, dst_width, dst_height = calculate_default_transform(
        src_crs, dst_crs, w, h, *bounds_utm
    )

    # Proportionally cap huge study areas (> 9 km width) to keep browser memory/transfer tiny
    scale_factor = 1.0
    max_dim = max(dst_width, dst_height)
    if max_dim > MAX_CLIENT_RASTER_DIM:
        scale_factor = MAX_CLIENT_RASTER_DIM / float(max_dim)
        new_w = max(32, int(round(dst_width * scale_factor)))
        new_h = max(32, int(round(dst_height * scale_factor)))
        left, bottom, right, top = rasterio.transform.array_bounds(dst_height, dst_width, dst_transform)
        dst_transform = rasterio.transform.from_bounds(left, bottom, right, top, new_w, new_h)
        dst_width, dst_height = new_w, new_h

    dst_base = np.zeros((dst_height, dst_width), dtype=np.uint8)
    reproject(
        source=baseline_grid,
        destination=dst_base,
        src_transform=utm_transform,
        src_crs=src_crs,
        dst_transform=dst_transform,
        dst_crs=dst_crs,
        src_nodata=0,
        dst_nodata=0,
        resampling=Resampling.nearest,
    )

    dst_sim: np.ndarray | None = None
    if sim_grid is not None:
        dst_sim = np.zeros((dst_height, dst_width), dtype=np.uint8)
        reproject(
            source=sim_grid,
            destination=dst_sim,
            src_transform=utm_transform,
            src_crs=src_crs,
            dst_transform=dst_transform,
            dst_crs=dst_crs,
            src_nodata=0,
            dst_nodata=0,
            resampling=Resampling.nearest,
        )

    # Reproject classification confidence raster if Sentinel-2 2026 confidence GeoTIFF exists
    conf_b64: str | None = None
    conf_path = DATA_DIR / "landcover" / f"{aoi['aoi_id']}_s2_2026_conf_utm.tif"
    lc_rec = get_dataset(aoi["aoi_id"], "landcover", db_path=db_path) or {}
    lc_meta = lc_rec.get("metadata") or {}
    if int(meta.get("baseline_year") or 0) == 2026 and conf_path.is_file():
        with rasterio.open(conf_path) as csrc:
            c_arr = csrc.read(1)
        dst_conf_f = np.full((dst_height, dst_width), np.nan, dtype=np.float32)
        reproject(
            source=c_arr.astype(np.float32),
            destination=dst_conf_f,
            src_transform=utm_transform,
            src_crs=src_crs,
            dst_transform=dst_transform,
            dst_crs=dst_crs,
            src_nodata=0.0,
            dst_nodata=np.nan,
            resampling=Resampling.nearest,
        )
        dst_conf_u8 = np.full((dst_height, dst_width), 255, dtype=np.uint8)
        ok_c = np.isfinite(dst_conf_f) & (dst_conf_f > 0.0)
        dst_conf_u8[ok_c] = np.clip(np.round(dst_conf_f[ok_c] * 100.0), 0, 100).astype(np.uint8)
        conf_b64 = base64.b64encode(gzip.compress(dst_conf_u8.tobytes(), compresslevel=5)).decode("ascii")

    left, bottom, right, top = rasterio.transform.array_bounds(dst_height, dst_width, dst_transform)
    to_wgs84 = Transformer.from_crs(dst_crs, "EPSG:4326", always_xy=True)
    west, south = to_wgs84.transform(left, bottom)
    east, north = to_wgs84.transform(right, top)

    base_legend, base_missing_pct, base_valid_px = _compute_canon_legend(baseline_grid, inside_poly)
    if sim_grid is not None:
        future_legend, future_missing_pct, future_valid_px = _compute_canon_legend(sim_grid, inside_poly)
    else:
        future_legend, future_missing_pct, future_valid_px = base_legend, base_missing_pct, base_valid_px

    res_m = float(lc_meta.get("resolution_m") or 10.0)
    pixel_area_m2 = round((10.0 / scale_factor) ** 2, 1) if scale_factor < 1.0 else 100.0

    return {
        "aoi_id": aoi["aoi_id"],
        "width": int(dst_width),
        "height": int(dst_height),
        "native_utm_shape": [int(h), int(w)],
        "scale_factor": round(scale_factor, 4),
        "native_resolution_m": res_m,
        "display_pixel_area_m2": pixel_area_m2,
        "merc_bounds": [float(left), float(bottom), float(right), float(top)],
        "leaflet_bounds": [[float(south), float(west)], [float(north), float(east)]],
        "baseline_year": meta["baseline_year"],
        "baseline_source": meta["baseline_source"],
        "target_year": meta["target_year"],
        "has_simulation": meta["has_simulation"],
        "baseline_missing_pct": base_missing_pct,
        "future_missing_pct": future_missing_pct,
        "valid_area_km2": round(base_valid_px * PIXEL_AREA_KM2, 4),
        "categories": CANON_CATS,
        "baseline_legend": base_legend,
        "future_legend": future_legend,
        "encoding": "gzip+base64+uint8",
        "baseline_codes_b64": base64.b64encode(gzip.compress(dst_base.tobytes(), compresslevel=6)).decode("ascii"),
        "future_codes_b64": (
            base64.b64encode(gzip.compress(dst_sim.tobytes(), compresslevel=6)).decode("ascii")
            if dst_sim is not None
            else None
        ),
        "confidence_b64": conf_b64,
    }
