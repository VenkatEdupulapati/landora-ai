"""GIS weighted suitability scoring, distance transforms, and exclusion masking."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import rasterio
from rasterio.features import rasterize
from rasterio.warp import Resampling
from scipy.ndimage import distance_transform_edt

from db import DATA_DIR, DB_PATH, get_dataset
from services.landuse_service import GRID_RESOLUTION_M, PIXEL_AREA_KM2
from services.overlay_utils import export_utm_array_as_leaflet_png

# Base developability weights (0.0 - 1.0) by ESA WorldCover class.
LANDCOVER_DEVELOPABILITY: dict[int, float] = {
    10: 0.08,  # Tree cover / Forest (strong ecological conservation priority)
    20: 0.42,  # Shrubland
    30: 0.55,  # Grassland
    40: 0.28,  # Cropland / Agriculture (penalize food-security farmland loss)
    60: 0.90,  # Bare / sparse vegetation
    100: 0.20, # Moss / lichen
}

EXCLUDED_LANDCOVER_CODES = (0, 50, 70, 80, 90, 95)
WATER_PROTECTED_CODES = (70, 80, 90, 95)


def _rasterize_layer_utm(
    aoi_id: str,
    layer: str,
    utm_epsg: int,
    shape: tuple[int, int],
    utm_transform: rasterio.Affine,
    db_path: Path = DB_PATH,
) -> np.ndarray:
    """Rasterize cached EPSG:4326 GeoJSON vectors onto the aligned 10m UTM grid with disk mask caching."""
    height, width = shape
    out = np.zeros((height, width), dtype=np.uint8)
    rec = get_dataset(aoi_id, layer, db_path=db_path)
    if not rec or rec.get("status") != "ready":
        return out
    path = Path(rec["file_path"])
    if not path.is_file():
        return out

    vec_cache = DATA_DIR / "outputs" / f"{aoi_id}_vec_{layer}_utm.tif"
    try:
        if vec_cache.is_file() and vec_cache.stat().st_mtime >= path.stat().st_mtime:
            with rasterio.open(vec_cache) as vsrc:
                if vsrc.shape == (height, width) and str(vsrc.crs) == f"EPSG:{utm_epsg}":
                    return vsrc.read(1)
    except Exception:
        pass

    gdf = gpd.read_file(path)
    if gdf.empty:
        return out

    gdf_utm = gdf.to_crs(epsg=utm_epsg)
    shapes = [(geom, 1) for geom in gdf_utm.geometry if geom is not None and not geom.is_empty]
    if not shapes:
        return out

    arr = rasterize(
        shapes=shapes,
        out_shape=(height, width),
        transform=utm_transform,
        fill=0,
        dtype=np.uint8,
        all_touched=True,
    )
    try:
        vec_cache.parent.mkdir(parents=True, exist_ok=True)
        with rasterio.open(
            vec_cache,
            "w",
            driver="GTiff",
            height=height,
            width=width,
            count=1,
            dtype="uint8",
            crs=f"EPSG:{utm_epsg}",
            transform=utm_transform,
            compress="LZW",
        ) as vdst:
            vdst.write(arr, 1)
    except Exception:
        pass
    return arr


def _suitability_rgba(arr: np.ndarray) -> np.ndarray:
    """Map continuous suitability scores (0.0-1.0) to a transparent heatmap RGBA array."""
    rgba = np.zeros((arr.shape[0], arr.shape[1], 4), dtype=np.uint8)
    valid = np.isfinite(arr) & (arr > 0.001)
    if not np.any(valid):
        return rgba

    vals = np.clip(arr[valid], 0.0, 1.0)
    # Piecewise 4-stop color ramp: Blue (#3288bd) -> Yellow (#fee08b) -> Orange (#f46d43) -> Red (#d53e4f)
    stops = np.array([0.0, 0.35, 0.65, 1.0])
    r_stops = np.array([50, 254, 244, 213], dtype=np.float32)
    g_stops = np.array([136, 224, 109, 30], dtype=np.float32)
    b_stops = np.array([189, 139, 67, 45], dtype=np.float32)

    r = np.interp(vals, stops, r_stops).astype(np.uint8)
    g = np.interp(vals, stops, g_stops).astype(np.uint8)
    b = np.interp(vals, stops, b_stops).astype(np.uint8)
    a = np.interp(vals, [0.0, 0.3, 1.0], [115, 175, 225]).astype(np.uint8)

    rgba[valid, 0] = r
    rgba[valid, 1] = g
    rgba[valid, 2] = b
    rgba[valid, 3] = a
    return rgba


def _normalize_weights(weights: dict[str, float], dem_available: bool) -> dict[str, float]:
    """Normalize active suitability weights to sum cleanly to 1.0."""
    active = {
        "road_proximity": max(0.0, float(weights.get("road_proximity", 0.35))),
        "urban_proximity": max(0.0, float(weights.get("urban_proximity", 0.30))),
        "landcover_suitability": max(0.0, float(weights.get("landcover_suitability", 0.20))),
        "terrain_slope": max(0.0, float(weights.get("terrain_slope", 0.15))) if dem_available else 0.0,
    }
    total = sum(active.values())
    if total <= 0.0:
        active = {
            "road_proximity": 0.40,
            "urban_proximity": 0.35,
            "landcover_suitability": 0.25,
            "terrain_slope": 0.0,
        }
        total = 1.0
    return {k: round(v / total, 4) for k, v in active.items()}


def compute_suitability(
    aoi: dict[str, Any],
    weights_cfg: dict[str, Any] | None = None,
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    """Compute weighted GIS suitability score raster, exclusion stats, and PNG overlay."""
    aoi_id = aoi["aoi_id"]
    cfg = weights_cfg or {}
    water_buffer_m = float(cfg.get("water_buffer_m", 50.0))
    max_slope_deg = float(cfg.get("max_slope_deg", 25.0))

    lc_utm_path = DATA_DIR / "outputs" / f"{aoi_id}_landcover_utm.tif"
    if not lc_utm_path.is_file():
        raise FileNotFoundError(
            "Baseline land-use grid is missing. Run baseline land-use analysis first."
        )

    with rasterio.open(lc_utm_path) as src:
        lc_utm = src.read(1)
        utm_transform = src.transform
        height, width = lc_utm.shape
        dst_crs = src.crs

    poly_mask_path = DATA_DIR / "outputs" / f"{aoi_id}_poly_mask_utm.tif"
    if poly_mask_path.is_file():
        with rasterio.open(poly_mask_path) as p_src:
            inside_poly = p_src.read(1) == 1
    else:
        inside_poly = np.ones((height, width), dtype=bool)

    utm_epsg = aoi["utm_epsg"]
    with ThreadPoolExecutor(max_workers=4) as vpool:
        f_roads = vpool.submit(_rasterize_layer_utm, aoi_id, "roads", utm_epsg, (height, width), utm_transform, db_path)
        f_water = vpool.submit(_rasterize_layer_utm, aoi_id, "water", utm_epsg, (height, width), utm_transform, db_path)
        f_bldg = vpool.submit(_rasterize_layer_utm, aoi_id, "buildings", utm_epsg, (height, width), utm_transform, db_path)
        f_prot = vpool.submit(_rasterize_layer_utm, aoi_id, "protected", utm_epsg, (height, width), utm_transform, db_path)
        roads_mask = f_roads.result()
        osm_water_mask = f_water.result()
        buildings_mask = f_bldg.result()
        protected_osm_mask = f_prot.result()
    protected_osm_mask = _rasterize_layer_utm(
        aoi_id, "protected", utm_epsg, (height, width), utm_transform, db_path
    )

    slope_path = DATA_DIR / "outputs" / f"{aoi_id}_slope_utm.tif"
    dem_used = slope_path.is_file()
    slope_deg = None
    if dem_used:
        with rasterio.open(slope_path) as s_src:
            slope_deg = s_src.read(1).astype(np.float32)

    # 1. Build hard exclusions (strictly restricted to confirmed polygon).
    nodata_mask = (lc_utm == 0) & inside_poly
    existing_urban_mask = ((lc_utm == 50) | (buildings_mask == 1)) & inside_poly
    water_raw_mask = (np.isin(lc_utm, WATER_PROTECTED_CODES) | (osm_water_mask == 1)) & inside_poly

    if water_buffer_m > 0 and np.any(water_raw_mask):
        dist_to_water_m = distance_transform_edt(~water_raw_mask) * GRID_RESOLUTION_M
        water_buffered_mask = (dist_to_water_m <= water_buffer_m) & inside_poly
    else:
        water_buffered_mask = water_raw_mask

    steep_mask = (
        ((slope_deg > max_slope_deg) & inside_poly)
        if (slope_deg is not None)
        else np.zeros_like(lc_utm, dtype=bool)
    )
    protected_area_mask = (protected_osm_mask == 1) & inside_poly

    excluded_mask = (
        (~inside_poly)
        | nodata_mask
        | existing_urban_mask
        | water_buffered_mask
        | steep_mask
        | protected_area_mask
    )
    developable_mask = ~excluded_mask

    # 2. Compute normalized suitability factor grids [0, 1].
    if np.any(roads_mask == 1):
        dist_road_m = distance_transform_edt(roads_mask == 0) * GRID_RESOLUTION_M
        f_road = np.exp(-dist_road_m / 400.0).astype(np.float32)
    else:
        f_road = np.full((height, width), 0.15, dtype=np.float32)

    if np.any(existing_urban_mask):
        dist_urban_m = distance_transform_edt(~existing_urban_mask) * GRID_RESOLUTION_M
        f_urban = np.exp(-dist_urban_m / 600.0).astype(np.float32)
    else:
        f_urban = np.full((height, width), 0.10, dtype=np.float32)

    f_lc = np.zeros((height, width), dtype=np.float32)
    for code, score in LANDCOVER_DEVELOPABILITY.items():
        f_lc[lc_utm == code] = score

    if slope_deg is not None:
        f_slope = np.clip(1.0 - (slope_deg / max_slope_deg), 0.0, 1.0).astype(np.float32)
    else:
        f_slope = np.zeros((height, width), dtype=np.float32)

    norm_w = _normalize_weights(cfg, dem_available=dem_used)
    raw_score = (
        norm_w["road_proximity"] * f_road
        + norm_w["urban_proximity"] * f_urban
        + norm_w["landcover_suitability"] * f_lc
        + norm_w["terrain_slope"] * f_slope
    ).astype(np.float32)

    suitability = np.where(developable_mask, raw_score, 0.0).astype(np.float32)

    # 3. Persist GeoTIFF outputs for Stage 5 simulation and downloads.
    suit_tif = DATA_DIR / "outputs" / f"{aoi_id}_suitability_utm.tif"
    dev_tif = DATA_DIR / "outputs" / f"{aoi_id}_developable_utm.tif"
    urban_tif = DATA_DIR / "outputs" / f"{aoi_id}_existing_urban_utm.tif"

    float_profile = {
        "driver": "GTiff",
        "height": height,
        "width": width,
        "count": 1,
        "dtype": "float32",
        "crs": dst_crs,
        "transform": utm_transform,
        "compress": "LZW",
        "nodata": -1.0,
    }
    mask_profile = {**float_profile, "dtype": "uint8", "nodata": None}

    with rasterio.open(suit_tif, "w", **float_profile) as dst:
        dst.write(np.where(developable_mask, suitability, -1.0).astype(np.float32), 1)
    with rasterio.open(dev_tif, "w", **mask_profile) as dst:
        dst.write(developable_mask.astype(np.uint8), 1)
    with rasterio.open(urban_tif, "w", **mask_profile) as dst:
        dst.write(existing_urban_mask.astype(np.uint8), 1)

    # 4. Generate Leaflet PNG overlay (transparent outside developable land).
    overlay_meta = export_utm_array_as_leaflet_png(
        np.where(developable_mask, suitability, np.nan).astype(np.float32),
        utm_transform,
        utm_epsg,
        _suitability_rgba,
        DATA_DIR / "outputs" / f"{aoi_id}_suitability.png",
        resampling=Resampling.bilinear,
        src_nodata=np.nan,
    )

    # 5. Summary metrics & histogram (strictly inside confirmed polygon).
    total_area_km2 = round(int(np.count_nonzero(inside_poly)) * PIXEL_AREA_KM2, 4)
    developable_area_km2 = round(int(np.count_nonzero(developable_mask)) * PIXEL_AREA_KM2, 4)

    # Non-overlapping attribution order for excluded breakdown:
    ex_nodata = nodata_mask & inside_poly
    ex_urban = existing_urban_mask & ~ex_nodata & inside_poly
    ex_water = water_buffered_mask & ~ex_nodata & ~ex_urban & inside_poly
    ex_prot = protected_area_mask & ~ex_nodata & ~ex_urban & ~ex_water & inside_poly
    ex_steep = steep_mask & ~ex_nodata & ~ex_urban & ~ex_water & ~ex_prot & inside_poly

    excluded_breakdown = {
        "existing_urban": round(int(np.count_nonzero(ex_urban)) * PIXEL_AREA_KM2, 4),
        "water_and_buffer": round(int(np.count_nonzero(ex_water)) * PIXEL_AREA_KM2, 4),
        "protected_areas": round(int(np.count_nonzero(ex_prot)) * PIXEL_AREA_KM2, 4),
        "steep_terrain": round(int(np.count_nonzero(ex_steep)) * PIXEL_AREA_KM2, 4),
        "nodata_open_sea": round(int(np.count_nonzero(ex_nodata)) * PIXEL_AREA_KM2, 4),
    }

    dev_scores = suitability[developable_mask]
    if dev_scores.size > 0:
        high_px = int(np.count_nonzero(dev_scores >= 0.65))
        mod_px = int(np.count_nonzero((dev_scores >= 0.40) & (dev_scores < 0.65)))
        low_px = int(np.count_nonzero(dev_scores < 0.40))
        mean_suit = round(float(np.mean(dev_scores)), 4)
        hist_counts, bin_edges = np.histogram(dev_scores, bins=10, range=(0.0, 1.0))
        hist_labels = [f"{bin_edges[i]:.1f}–{bin_edges[i+1]:.1f}" for i in range(10)]
        hist_km2 = [round(int(c) * PIXEL_AREA_KM2, 4) for c in hist_counts]
    else:
        high_px = mod_px = low_px = 0
        mean_suit = 0.0
        hist_labels = [f"{i/10:.1f}–{(i+1)/10:.1f}" for i in range(10)]
        hist_km2 = [0.0] * 10

    return {
        "aoi_id": aoi_id,
        "normalized_weights": norm_w,
        "total_area_km2": total_area_km2,
        "developable_area_km2": developable_area_km2,
        "excluded_breakdown_km2": excluded_breakdown,
        "suitability_bands_km2": {
            "high_suitability": round(high_px * PIXEL_AREA_KM2, 4),
            "moderate_suitability": round(mod_px * PIXEL_AREA_KM2, 4),
            "low_suitability": round(low_px * PIXEL_AREA_KM2, 4),
        },
        "mean_suitability": mean_suit,
        "histogram": {"bins": hist_labels, "area_km2": hist_km2},
        "dem_used": dem_used,
        "overlay": {
            "url": f"/api/aoi/{aoi_id}/overlays/{overlay_meta['filename']}",
            "bounds": overlay_meta["leaflet_bounds"],
        },
    }
